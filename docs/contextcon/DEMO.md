# Finals demo script

> Written for the ContextCon 05 hackathon (November 2026) and kept for reference. The current scope is in [../PRD.md](../PRD.md): Claude now reads documents, and news screening and payouts are off unless turned on in `config.toml`.

Slot: 12 minutes = **3 min demo (includes the kill)** + 5 min live fix + 2 min questions + 2 min changeover.
Driver: C runs the demo and the questions. A types the commands. B watches the output and points at sources.

Every command below was rehearsed end to end offline with a fake API layer (22 Nov, 16:13). The output
lines quoted here are what the real CLI prints. The live run itself still needs the real keys.

---

## 0. Before the slot (10 minutes earlier)

All commands run from the repository root. `.env` must hold GST_API_KEY and CRUSTDATA_API_KEY:

```
source .venv/bin/activate
python3 -m pytest -q tests          # every test must pass
```

**Reset to a clean state.** This deletes only data from earlier runs, and keeps the code and `.env`:

```
rm -rf data/clearance.db* data/raw data/reports data/outbox data/logs
mkdir -p data
cp requests/vendor_master.sample.json data/vendor_master.json
```

**Prepare `requests/demo.json`** from `requests/demo.template.json`. B fills in 3 real GSTINs taken
from public sources (invoices, company websites, annual reports); never type one from memory:

| Row | What it shows | Hard case |
|---|---|---|
| V-201 | Real company, correct name, bank details → **CLEARED**, 3 actions queued | Happy path, payout |
| V-202 | "Delhivery Ltd" submitted with **another company's** GSTIN → **REJECTED**, citing the GST legal-name field and its date | Brief hard case 1 |
| V-203 | GSTIN already in `data/vendor_master.json` → **HELD_FOR_REVIEW** as a duplicate | Brief hard case 2 |
| V-204 | GSTIN with a wrong check digit → **REJECTED at Rs 0**, no API call | Cost discipline |

Add GSTIN C to `data/vendor_master.json` (copy the sample row and change `gstin` and `name`).

**Rehearse once with the real keys** and read V-201's screening result. If a real director has
adverse news, V-201 may come out HELD or CANNOT_VERIFY. Then either swap in another company, or
present that result as the namesake rule working. Each rehearsal costs 3 GST calls (out of 50) plus a
few Crustdata credits.

Have two terminals open, both in the folder. Use a large font. The second terminal runs
`tail -f data/logs/run.log`.

---

## 1. The demo (3:00)

**Console option.** Everything below also works in the browser: `python3 main.py serve`, then open
http://127.0.0.1:8765/console. Use **+ New request** to start the run: fill in the form, or paste `requests/demo.json` in the JSON tab, **Runs and traces → Kill process** for the kill
(a real SIGKILL), **Resume open jobs**, then **Approvals** (type the hash) and **Execute approved** twice. The
report page's **Trace** tab draws the kill and the skipped steps. Keep a terminal open as a fallback.

### 0:00–0:25 · The job (C speaks, nothing typed)
> "A mid-size 3PL onboards carriers every week. Before any money moves, someone must prove each vendor
> is real and active, that the details match the registry, that it is not a duplicate or a lookalike,
> and that its directors are clean. Today that is a compliance analyst, or a KYB firm paid Rs 500 to
> 5,000 per vendor. Our agent does the whole job, and every fact it states links to a live record."

### 0:25–1:05 · Run the batch, then kill it (A types)
```
python3 main.py run requests/demo.json
```
B points at, as they appear:
- `batch B-…: 4 vendor(s)`: "the whole batch is saved before any work starts."
- `[J-…] gst: done in 1.9s, cost so far Rs 9.00`: "a live GST lookup, with its cost logged."
- Live timing (measured 22 Nov): GST about 2 s, each director's news search 5–20 s. A 4-vendor batch takes about 1–2 minutes, which leaves plenty of time to press Ctrl+C.
- V-201's report: `VERDICT: CLEARED`, then a `source:` line. Read it aloud: *field `legal-name` = '…' | record date … (live registry lookup) | retrieved …*. "Every fact names the field, the date and the raw response it came from."

**As soon as V-202's `gst:` line appears, A presses Ctrl+C.**
Expected: `[J-…] interrupted; run 'python3 main.py resume' to finish without repeating work`

### 1:05–1:35 · Restart: nothing repeats, nothing is billed twice
```
python3 main.py jobs
python3 main.py resume
```
- `jobs`: V-201 is `AWAITING_APPROVAL`, V-202 is `RUNNING`, and the others are `NEW`. "Nothing was lost."
- `resume`: point at `[J-…] gst: already done, skipped`. "The GST call was not repeated, and its cost was not counted twice."
- V-202: `VERDICT: REJECTED`, reason *submitted name 'Delhivery Ltd' does not match registry legal name '…'*. "A trade name or a lookalike cannot override the legal name."
- V-203: `HELD_FOR_REVIEW`, reason *vendor master V-… has the same gstin*.
- V-204: `REJECTED`, reason *check digit is wrong*, `Cost: Rs 0.00`. "We never pay to look up a number that cannot exist."

### 1:35–2:30 · Irreversible actions wait for a person, and run once
```
python3 main.py pending
```
"Activation, adding payout bank details and the onboarding email all wait. Bank details are masked even here."

Show that approval is bound to what the reviewer saw. Use the real key and a wrong hash:
```
python3 main.py approve <ACTIVATE key> --by daksh --hash deadbeef
```
→ `payload hash does not match what was shown; run 'pending' again and quote the current hash`

Then approve properly. Use the key and hash exactly as `pending` prints them:
```
python3 main.py approve <ACTIVATE key> --by daksh --hash <hash>
python3 main.py approve <PAYOUT key>   --by daksh --hash <hash>
python3 main.py approve <EMAIL key>    --by daksh --hash <hash>
python3 main.py execute
python3 main.py execute
```
- First `execute`: `ACTIVATE_VENDOR … DONE`, `ADD_PAYOUT_ACCOUNT … DONE`, `SEND_ONBOARDING_EMAIL … DONE`.
- Second `execute`: `nothing to execute: no approved actions waiting (3 action(s) already DONE, none repeated)`.
- "Payout runs in test mode only: a live key is refused in code. Emails go to an outbox a teammate reads. The agent never contacts a real person."

### 2:30–3:00 · Cost and close (C speaks)
```
python3 main.py costs
```
Read out **Cost per cleared vendor** and **gross margin**, which are measured from the ledger, not estimated.
> "Rs 400 per cleared vendor, below full-service verification firms. Our measured cost is on the screen.
> Every verdict is audit-ready, and when we cannot prove something, we say CANNOT VERIFY and name the
> missing record."

---

## 2. Live fix (5 min): where things live

Most requests are a config edit. After any change:
`python3 -m pytest -q tests`, then re-run. If `config.toml` changed, existing jobs re-decide under the
new policy **without re-billing** (the log says `policy changed since this job started`). Say this out loud.

| They ask | Change | File |
|---|---|---|
| Stricter or looser name matching | `name_match_clear`, `name_match_reject`, `lookalike_threshold` | `config.toml [matching]` |
| Name-only adverse news should hold / clear | `namesake_outcome = "HOLD"` or `"PASS"` | `config.toml [screening]` |
| Add an adverse keyword, or change the lookback | `adverse_terms`, `news_lookback_days` | `config.toml [screening]` |
| Only company, or also city, as the second identifier | `second_identifiers` | `config.toml [screening]` |
| Different time or cost limit | `max_seconds_per_job`, `max_cost_inr_per_job` | `config.toml [limits]` |
| New reviewer | `reviewers` | `config.toml [actions]` |
| Rename verdicts for their schema | `labels` | `config.toml [verdict]` |
| Make PAN mandatory | add a FAIL/UNKNOWN when `vendor.get("pan")` is missing | `vc/steps/input_check.py` |
| A new required check | write it in the right `vc/steps/` module, add its name to `required` | step module + `config.toml [verdict]` |
| Switch GST provider | `gst_provider` | `config.toml [sources.kyb]`; adapters in `vc/sources/` |
| Turn payout off | `enabled = false` | `config.toml [payout]` |

Who answers what: A owns `caller.py`, `store.py`, `actions.py`, `payout.py`. B owns `vc/steps/`,
`match.py`, `vc/sources/`. C owns `report.py`, `main.py`, `costs.py`.

---

## 3. Questions (2 min): short answers

- **"What if it's killed during an action?"** Each action is claimed with a lease. On restart it is re-claimed only after the lease expires, and the executor checks its target first: the outbox file, the vendor master row, or the RazorpayX contact found by `reference_id`. So it is never done twice.
- **"100x volume?"** The per-vendor jobs are independent and run step by step from SQLite. Run several workers: actions are already claimed with owner and lease. Cost scales linearly at the measured per-vendor cost.
- **"A second client?"** Rules, limits, labels, reviewers and providers all live in `config.toml`. A second client gets its own config file and data folder: `python3 main.py --config client2.toml …`.
- **"Where does a fact come from?"** Run `python3 main.py report <job_id>`. Each line shows the source, the exact JSON field, the record date with its basis, the retrieval time and the raw response file.
- **"Why not reject on a director's name?"** Namesakes. We link news to the vendor only with a second identifier (company, DIN or city). A name alone becomes CANNOT VERIFY for a person to decide.
- **"Personal data?"** PAN, bank account, IFSC, phone and Aadhaar are masked in reports, evidence and the pending list. Closing a job (by its actions, by `close`, or by the 30-day `purge`) redacts the request and deletes raw responses. The vendor master stores only a keyed hash of bank accounts.

---

## 4. If something breaks on stage

| Symptom | Say / do |
|---|---|
| GST provider down or out of calls | The vendor shows `CANNOT_VERIFY … source unavailable`. "That is the correct answer when the record cannot be fetched." Continue. |
| Crustdata error | Screening is `UNKNOWN`, so the vendor is CANNOT_VERIFY, never cleared. Same line as above. |
| Ctrl+C pressed too late (batch finished) | Run `python3 main.py run requests/demo.json` again: it prints only the batch line and makes no new calls (the same batch is already decided), and `costs` is unchanged. Then show the kill on a fresh 2-row request with a new `request_id`. |
| `resume` says `resuming 0 open job(s)` | The kill came after all jobs finished. Use the same fallback. |
| Wrong folder / old version | Run from the repository root on the latest commit; all tests must pass. |
