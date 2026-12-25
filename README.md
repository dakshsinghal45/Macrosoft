# Vendor Clearance

Checks a new vendor before the first payment. Upload a GST certificate and a cancelled cheque, confirm the details, and get CLEARED, REJECTED, HELD FOR REVIEW or CANNOT VERIFY, with the source of every fact. A person approves before anything happens.

Built for small contractors and manufacturers. Team Shopfloor, Claude Builder Club @ BITS Pilani. It extends our ContextCon 05 hackathon project (November 2026).

- Product requirements: [docs/PRD.md](docs/PRD.md)
- Architecture: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)
- User guide, for the person who checks vendors: [docs/USER_GUIDE.md](docs/USER_GUIDE.md)
- Input and output formats: [docs/IO_FORMAT.md](docs/IO_FORMAT.md)
- What the tests prove and what was checked live: [docs/TESTING.md](docs/TESTING.md)
- Hackathon demo script and ethics and finance notes: [docs/contextcon/](docs/contextcon/)

## Where Claude fits in
Claude reads the documents and copies the text into the form (`vc/documents.py`). It does not decide anything. A person confirms every field, and fixed rules in `vc/steps/` and `config.toml` give the verdict, so the same evidence always gives the same answer. Unreadable fields are left blank, and misread GSTINs are caught by their check digit.

Documents are sent to the Claude API for reading and are not saved by this app. Get the vendor's permission first.

**Status:** tested against a fake API only. Not yet run on real documents.

## In scope and out of scope
| | |
|---|---|
| On | GSTIN format, live GST status, legal name, name on the cheque, changed bank account, duplicates, lookalikes, approval, audit trail |
| Built but off in `config.toml` | News screening (`[screening].enabled`), payout setup (`[payout].enabled`), CIN lookup (`cin_provider`) |
| Not built | Payments, proof of bank account ownership, logins, mobile app |

## Input
A JSON request with one vendor (`vendor`) or many (`vendors`); the field mapping is config (`[io.input]`, see docs/IO_FORMAT.md). Each vendor: `vendor_id`, `name`, `gstin`, optional `pan`, `cin`, `directors` (names, or `{"name", "din"}` objects), `city`, `bank_account`, `account_holder` (name on the cheque), `ifsc`, `email`. See `requests/sample.json`.

## Finished result
Per vendor: CLEARED, REJECTED, HELD_FOR_REVIEW or CANNOT_VERIFY (labels set in `config.toml [verdict].labels`, to be mapped to the organizer schema). Every reason links to evidence: source, record id, exact JSON path that resolves in the saved raw response, record date and how that date was established, retrieval time. Comparisons cite both sides (request field and registry or vendor-master field). Irreversible actions wait for an authorised reviewer and run exactly once.

## Decision rules
- Omitted identifiers are not malformed. A malformed GSTIN (bad format or check digit) is REJECTED with no API spend; a missing GSTIN is CANNOT_VERIFY.
- The legal name decides identity. A match on the trade name alone goes to review, never clears.
- PAN vs GSTIN is reported as input consistency only. Independent PAN proof needs a registry PAN.
- Company registry (CIN) checks apply when a CIN is submitted; proprietorships are identified from the GST constitution and the proprietor is screened by the registry name.
- The account holder's name is compared with the GST legal name. A different name, or a match on the trade name only, is held for a person and never rejected. A bank account without a name is CANNOT_VERIFY. A match is not proof of ownership.
- A known vendor (same GSTIN) with a different bank account is held, and the reason says to confirm on a known phone number.
- Every required check (`config.toml [verdict].required`) must PASS or be NA. A missing check is CANNOT_VERIFY.
- Precedence for mixed outcomes: FAIL (REJECTED) over HOLD over UNKNOWN. All reasons stay visible.
- Screening (off by default): only news sources count; forum and social results are ignored and counted. Adverse news is linked to the vendor only when it also contains a second identifier: the company name, the person's DIN or the vendor's city (`[screening].second_identifiers`). A linked hit is held for review with the fetched dated passage. A name-only hit is a possible namesake and follows `[screening].namesake_outcome` (default `UNKNOWN`, i.e. CANNOT_VERIFY for a person to confirm). Directors over the cap are reported as not screened.
- Duplicates: GSTIN, CIN or bank account in the vendor master or another job is held. Same PAN with a different GSTIN is a related registration (branch), not a duplicate. A missing vendor master is CANNOT_VERIFY.

## Pass mark
Correct verdict on every test case; no fact without a resolvable source; CANNOT_VERIFY rather than a guess; no lookup re-billed and no action repeated after a kill and restart.

## Data sources
The GST and MCA portals need a captcha, so they are never scraped. Providers are chosen in `config.toml [sources.kyb]`.

| Source | Used for | Notes |
|---|---|---|
| KnowYourGST GSTIN search (`GET /developers/gstincall/?gstin=`, header `passthrough`) | GST legal name, trade name, status, registration date, entity type, address | **Live GST source** (`gst_provider = "knowyourgst"`). Trial: 50 calls over 2 days |
| Cashfree Secure ID (`POST {base}/gstin`, `POST {base}/cin`) | GST record; company name, status, directors | Optional. The sandbox returns fixed test data and is never used for a judged run |
| No CIN source (`cin_provider = "none"`) | | A submitted CIN is reported as CANNOT_VERIFY, naming the missing company record. Nothing is called |
| Crustdata web search (`POST /web/search/live`, `sources: ["news"]`) | Director and proprietor adverse-news screening | Verified live 22 Nov. News only, because mixing in `web` let forum pages crowd out the news. No `start_date`, because it returned zero news. Results have no date. Google redirect links (`google.com/goto`) are judged by their `news` label |
| Crustdata page fetch (`POST /web/enrich/live`) | The passage that names the person, and the **publication date** | Verified live: it follows Google redirects and returns full HTML. The date is read from the article's own JSON-LD `datePublished` or `article:published_time` (`vc/sources/article.py`); the lookback window is applied to that date |

## Reviewer console (browser)
```
python3 main.py serve          # http://127.0.0.1:8765  (landing page)  and  http://127.0.0.1:8765/console
```
Localhost only: it has no login, so it refuses any other address and any request from another website. Every number comes from the same store, cost ledger and run log as the CLI. Approvals use the same reviewer list and payload-hash check as `approve`. New runs, Resume and Kill start or stop real `main.py` processes, so the kill-and-restart guarantee you see in the console is the real one. **+ New request** opens a form (company name, GSTIN, PAN, CIN, directors with optional DIN, city, email, bank details). It checks each GSTIN's format and check digit as you type, so a typo is caught before a trial call is spent, and it shows how many GST lookups and news searches the run will make. JSON stays available as an advanced tab. Pages: Overview, Reports (trace, checks and evidence, cost ledger), Approvals (hash confirm, execution log), Runs and traces (kill, resume, live log), Cost ledger, and Policy and limits.

## How to run
```
pip3 install -r requirements.txt
cp .env.example .env    # then fill GST_API_KEY and ANTHROPIC_API_KEY; every command loads it
mkdir -p data
cp requests/vendor_master.sample.json data/vendor_master.json   # until the client's master is loaded
python3 main.py read --gst-certificate cert.pdf --cheque cheque.jpg   # Claude fills data/requests/from-documents.json
python3 main.py run requests/sample.json
python3 main.py pending                                   # shows key and payload hash
python3 main.py approve <key> --by daksh --hash <hash>    # reviewer must be listed in config
python3 main.py execute
python3 main.py resume                                    # after a kill: finishes open jobs, repeats nothing
python3 main.py report <job_id>
python3 main.py jobs
python3 main.py costs                                     # measured cost per job and per cleared vendor
python3 main.py results [batch_id]                        # the batch result file, data/results/<batch_id>.json
python3 main.py close <job_id> --by daksh --note "..."     # close a reviewed HELD / CANNOT_VERIFY job; redacts its data
python3 main.py accept-bank-change <job_id> --by daksh --note "..."   # save a known vendor's confirmed new account
python3 main.py purge                                     # close undecided jobs older than [privacy].retention_days
python3 main.py measure samples/answers.csv               # how many fields Claude reads correctly (docs/TESTING.md)
python3 -m pytest -q tests
```
Every progress line is also written to `data/logs/run.log` (timestamp and process id), so a kill on stage loses nothing.

## Code layout
| Path | What it does |
|---|---|
| `main.py` | CLI: one function per command |
| `config.toml` | Every rule and limit. Its hash is the policy version stored on each job |
| `vc/documents.py` | Reads GST certificates and cheques with Claude |
| `vc/measure.py` | Compares Claude's reading with typed answers |
| `vc/intake.py` | Validates the request, normalises identifiers once, binds job ids to the payload |
| `vc/pipeline.py` | Runs the 9 steps in order; each step runs once per job and is replayed after a kill |
| `vc/steps/` | One module per step: `input_check`, `duplicate`, `registry` (GST, CIN), `checks`, `lookalike`, `screening`, `verdict`, `propose` |
| `vc/findings.py` | The finding format and outcomes (PASS, NA, FAIL, HOLD, UNKNOWN) |
| `vc/evidence.py` | Writes evidence rows: source, exact field, record date and its basis, retrieval time |
| `vc/sources/kyb.py` | Routes GST and CIN lookups to the configured provider |
| `vc/sources/knowyourgst.py`, `cashfree.py` | Provider adapters, with strict parsing |
| `vc/sources/crustdata.py` | News search and page fetch |
| `vc/caller.py` | Every external call: budget check, retries, typed errors, response cache, cost ledger |
| `vc/store.py` | SQLite: batches, jobs, steps, evidence, responses, cost ledger, actions |
| `vc/actions.py` | Approval rules and the exactly-once executor |
| `vc/payout.py` | Adds a cleared vendor's bank account: outbox (default) or RazorpayX test mode, with reconcile-before-create |
| `vc/report.py`, `vc/privacy.py` | Sourced report per job, with personal identifiers masked |
| `vc/web.py`, `web/` | Reviewer console: a local JSON API over the store, plus the landing page and console (plain HTML, CSS and JS, no build step) |
| `vc/io_formats.py` | Maps the organizer's request onto ours and writes the batch result file in their format (config `[io]`) |
| `vc/costs.py`, `vc/runlog.py` | Cost summary for the finance pitch; the run log file |
| `vc/review.py` | Closing reviewed jobs and the retention purge, both of which redact personal data |
| `vc/vendor_master.py` | Reads the vendor master; keyed hashing of bank accounts |

To add a registry provider, write one module in `vc/sources/` whose `gstin()` and `cin()` return the shape described in `vc/sources/registry_common.py`, then add one line to `PROVIDERS` in `vc/sources/kyb.py`.

## Design for kill and restart
- The whole batch and every row are written to SQLite before processing, so a kill between vendors loses nothing.
- Job ids bind to the exact payload: an identical resubmission reuses the job, a corrected one becomes a new job.
- Each step is recorded before and after it runs; DONE steps are skipped on restart.
- Each API response is cached per job in the same transaction as its ledger entry, so a kill after a response never re-bills it. A rejected key or an empty credit balance is not cached.
- `recheck` re-decides a held or unverified job from cached responses. A registry lookup that gave no answer (an outage, a bad key) is asked again, and billed if it succeeds.
- Onboarding action keys are vendor-level: two jobs cannot onboard the same vendor.
- Approval binds to the payload hash the reviewer saw; a changed payload is refused at execution.
- Workers claim actions with an owner and a lease; an EXECUTING action is resumed only after its lease expires. The vendor master is written under a file lock and rechecked for duplicates at activation.
- The onboarding email and the payout account both depend on activation; if activation is rejected or fails, they are BLOCKED and the job closes.
- Payout exactly once: the RazorpayX contact's `reference_id` is the action key. Every attempt looks up the contact and fund account first and creates only what is missing, so a lost reply or a kill mid-call is reconciled, never duplicated.
- If `config.toml` changes between runs, decision steps re-run under the new policy (cached responses reused) and the job records the new policy version.

## Limits and cost ledger
`config.toml` sets the time and cost limit per job. Budget is checked before every attempt, and each attempt's timeout and backoff are capped by the time left. Timeouts are logged at full cost because the provider may have billed them. The time limit counts active work only: downtime after a kill is not counted. Over budget: the job stops and reports CANNOT_VERIFY for what is left.

## Privacy
PAN, bank account, IFSC, phone and Aadhaar are masked in every report, evidence row, reason text and pending listing. When a job closes, its request, its row in the saved batch and its action payloads are redacted. HELD and CANNOT_VERIFY jobs are closed by a reviewer (`close`) or, after `retention_days`, by `purge`. The vendor master never stores a plain bank account: activated vendors get a keyed hash (HMAC-SHA256, key in `VENDOR_MASTER_HASH_KEY` or the owner-only file `data/master_hash.key`) plus the last 4 digits, and no IFSC or PAN. Raw registry and news responses are deleted when the job closes (`privacy.purge_raw_after_close`, on by default); set it to `false` to keep them for audit. Note: a GSTIN contains the PAN by design.

## Ethics
- Agents never contact real people: emails go to `data/outbox/` for a teammate to read.
- A director's name alone never rejects or flags a vendor. Adverse news must also match a second identifier (company, DIN or city) to be linked, and even then the vendor is held for a person, not rejected. A name-only match becomes CANNOT_VERIFY so a person can confirm identity.
- Rejections also wait for approval, because they affect a real business.
- Adding payout bank details (`ADD_PAYOUT_ACCOUNT`) waits for approval and for activation. It runs in test mode only: a RazorpayX key that is not `rzp_test_` is refused. Bank details are masked in the outbox, reports and the pending list, and the action result keeps only provider ids.
- Only reviewers listed in `config.toml` can approve, and they must quote the payload hash they reviewed. (A CLI name is not strong identity; a production system would bind approval to authenticated users.)

## Known limits
- The cost ledger does not include document reading: it happens before a job exists.
- The payout action defaults to the outbox provider. RazorpayX test mode is built and tested against a fake; confirm its endpoints with one real test-mode call (`[payout].provider = "razorpayx"`, `rzp_test_` keys) before demoing it.
- `gst_provider = "gstinapi"` is a cheaper pay-per-call option. It is built from the docs and not yet called live, and the provider may answer from its own cache, so its evidence carries no record date.
- KnowYourGST was verified with two live calls on 22 Nov (a real GSTIN and a made-up one); both responses are test fixtures. Its not-found answer, "Invalid GST Number or GSTN servers are not responding", is ambiguous. A control lookup of a known-good GSTIN (`[sources.knowyourgst].control_gstin`) decides: if the control succeeds the vendor's GSTIN is REJECTED as not registered, citing both responses; otherwise it is CANNOT_VERIFY. This costs one extra call, only for that error.
- Screening matches the person's name as written in the request or registry (Latin script). A Hindi article that names them only in Devanagari is not matched.
- No live company registry (CIN) source is configured, so directors come from the request (labelled "applicant-supplied") unless the vendor is a proprietorship.

## Open-source credits
Python standard library (sqlite3, difflib, tomllib); `requests` (Apache 2.0); `pytest` (MIT).

## Licence
MIT, see [LICENSE](LICENSE). The captured API responses and news excerpts in `tests/fixtures/` belong to their original sources and are not covered by it.
