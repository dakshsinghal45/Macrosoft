# Ethics and financial feasibility

> Written for the ContextCon 05 hackathon (November 2026) and kept for reference. The current scope is in [../PRD.md](../PRD.md): Claude now reads documents, and news screening and payouts are off unless turned on in `config.toml`.

Finals: Ethics 25 points, Financial feasibility 25 points. Presenter: C.
Every claim below points to the code that enforces it, so a judge can check it.
The "Known gaps" are stated on purpose: say them before a judge finds them.

---

# Part A: Ethics (25)

## 30-second version
> "Our agent decides about real businesses and real people, so we built five rules into the code, not
> into a policy document. One: nothing irreversible happens without a named reviewer approving the
> exact payload they saw, and that includes rejections. Two: nobody is judged by name alone; news is
> linked to a vendor only with a second identifier. Three: every fact cites its record, field and date,
> and when we cannot prove something we say CANNOT VERIFY. Four: personal identifiers are masked
> everywhere they are shown and redacted when a job closes. Five: the agent never contacts a real
> person, and payouts run in test mode only."

## 1. Approvals: people decide anything that cannot be undone
| Rule | Where in code |
|---|---|
| Activation, adding payout bank details, the onboarding email **and the rejection email** all wait for approval. A rejection affects a real business, so a person sees it first | `vc/steps/propose.py` |
| Only reviewers listed in `config.toml [actions].reviewers` can decide | `vc/actions.py: decide()` |
| The reviewer must quote the **payload hash** they saw. If the payload changes after approval, execution is refused | `decide()`, `Executor.run_pending()` |
| The email and payout depend on activation: if activation is rejected, both are BLOCKED | `run_pending()` dependency check |
| Each action runs exactly once, even after a kill (unique key, lease, target check) | `vc/actions.py`, `vc/payout.py` |

## 2. Namesakes: never judge a person by name alone
- Adverse news is linked to the vendor only if it also contains a **second identifier**: the company name, the person's **DIN** or the vendor's **city**. See `vc/steps/screening.py` and `config.toml [screening].second_identifiers`.
- Even when news is linked, the vendor is **HELD for a person**, never rejected automatically.
- A name-only hit is a possible namesake: it becomes **CANNOT VERIFY** for a person to confirm (`namesake_outcome = "UNKNOWN"`), and it does not count against the vendor.
- Only **news** counts as evidence. Forums and social media are opinion and are ignored, but counted and reported. We added this after a real search returned forum rants about a listed company's founder (test: `test_forum_rant_is_not_evidence`).
- Directors over the screening cap are reported as **NOT screened**, never silently skipped.

## 3. Explanations: every verdict can be checked in one step
- Each reason lists its evidence: **source, record id, the exact JSON field, the value, the record date and how that date was established, the retrieval time, and the raw response file**. See `vc/evidence.py`.
- Comparisons cite **both sides**: the submitted value and the registry value.
- **No facts from model memory.** The agent uses no language model at runtime: every fact comes from a live record, the request or the client's vendor master.
- When no source settles a question, the verdict is **CANNOT VERIFY** and names what is missing, for example *"Missing: GST registry record"*. A source outage, bad credentials or an unclear response is never turned into "not found".

## 4. Personal data: collect little, mask everywhere, delete on close
- **Masked** in reports, evidence rows, reason text, the pending list and the outbox: PAN, bank account, IFSC, phone and Aadhaar (`config.toml [privacy].mask_fields`, `vc/privacy.py`).
- **When a job closes**, the stored request and action payloads are redacted and the raw registry responses are deleted, on disk and in the database (`purge_raw_after_close = true`; `refresh_job_status()` in `vc/actions.py`).
- **Jobs that need a person also close:** a reviewer closes a HELD or CANNOT VERIFY job with `main.py close <job> --by NAME --note ...`, which records who and why. `main.py purge` closes any such job left open longer than `retention_days` (30). Both trigger the same redaction (`vc/review.py`).
- **The vendor master holds no usable bank account number:** activated vendors are stored with a keyed hash (HMAC-SHA256) plus the last 4 digits, so the duplicate check still works. IFSC and PAN are not stored (`vc/vendor_master.py`).
- The payout action stores **only provider ids**, never the account number (`vc/payout.py`).
- Collected only what the checks need: name, GSTIN, optional PAN, CIN, directors and DIN, city, and bank details (only for the payout step).

## 5. Fairness to small vendors
- A small proprietor with **no web presence is not penalised**: no news is a PASS, and the reason states the coverage actually searched.
- They are screened by their **registry name** (the GST legal name), not a guessed name.
- If their GSTIN cannot be fetched, they get **CANNOT VERIFY, naming the missing record**, not a rejection (Brief hard case 4).

## 6. No real contact, no scraping, test mode only
- Emails are written to `data/outbox/` for a teammate to read. The agent never sends real mail.
- The GST and MCA portals need a captcha, so **we do not scrape them**: we use a KYB API whose response is logged as the record.
- Payout uses RazorpayX **test mode only**: a key that is not `rzp_test_` is refused in code before any call.

## Known gaps (say these yourself)
| Gap | Why it matters | Status or fix |
|---|---|---|
| Until a reviewer closes it (or 30 days pass), a HELD or CANNOT VERIFY job keeps its unmasked request and raw responses | The reviewer needs them to decide | Partly fixed: `close` and `purge` (`vc/review.py`). Retention is a config value |
| `purge` covers only HELD and CANNOT VERIFY jobs. A job waiting for approval keeps its data until someone decides | An ignored approval keeps bank details indefinitely | Extend `purge` to stale approvals |
| The hash key for bank accounts lives in `data/master_hash.key` (owner-only) or the `VENDOR_MASTER_HASH_KEY` env var | Anyone with the key and the file could test guesses | Production: a secrets manager |
| Reviewer identity is a **CLI name** checked against a list | Not real authentication | Bind approvals to logged-in users (SSO) in production |
| A **GSTIN contains the PAN** by design | We cannot mask the GSTIN without breaking the check | Stated in the README; the PAN field itself is masked |

---

# Part B: Financial feasibility (25)

## 30-second version
> "The buyer is the procurement or compliance head of a mid-size 3PL that onboards tens to hundreds of
> carriers a month. Today they use an analyst, or a verification firm charging Rs 500 to 5,000 per
> vendor. We charge Rs 400 per cleared vendor and deliver a finished, audit-ready verdict, not raw
> data. In our one measured live run, clearing a vendor cost Rs 11 in API calls at our configured prices."

**That is one vendor, not an average.** Before quoting a margin, do 5 to 10 live runs and read the line
*Cost per cleared vendor (all spend / vendors cleared)* from `python3 main.py costs`. Never quote an
estimate as measured.

## Buyer and why they pay
- **Who:** the procurement or compliance head at a mid-size Indian 3PL (Team Brief section 8).
- **Why:** one bad vendor (a fake GSTIN, a wrong bank account, a duplicate payee) costs far more than a check. Our verdict is audit-ready: every reason links to its record.
- **What they get that raw APIs don't give:** a decision, the duplicate and lookalike check against their own vendor master, director screening with namesake protection, an approval trail, and exactly-once onboarding.

## Market prices (from the Team Brief section 8 sources)
| Reference | Price |
|---|---|
| Single API checks (GSTIN, PAN) at volume | Rs 1 to 5 per check |
| Infyner list price | Rs 9 GSTIN, Rs 19 CIN, Rs 49 full risk profile |
| Full per-vendor business verification (AuthBridge style) | Rs 500 to 5,000 per vendor |
| KnowYourGST (our live GST source) | Trial of 50 calls; paid plans start at Rs 2,500 with unlimited calls (knowyourgst.com, read 22 Nov) |

## Our cost per vendor: how it is built
Every external call is logged with its cost in the ledger (`vc/caller.py`). The rupee price of each call
type is set in `config.toml [costs]`:

| Call | When | Configured cost |
|---|---|---|
| GST lookup | Once per vendor with a valid GSTIN | Rs 9 (`gstin_lookup`, Infyner list price, a conservative per-call figure) |
| CIN lookup | Only if a CIN source is enabled | Rs 19 (`cin_lookup`) |
| News search | Once per screened person | 1 Crustdata credit × Rs/credit |
| Article fetch | Only when there is an adverse hit, up to 2 per person | 1 credit each |
| A malformed GSTIN | Rejected before any call | **Rs 0** |
| Language-model tokens | None: the agent uses no model at runtime | **Rs 0** |

**Typical clean vendor with 2 directors:** Rs 9 + 2 credits. At Rs 1 per credit that is about
**Rs 11**. **Measured live on 22 Nov:** Delhivery Limited (`06AAPCS9575E1ZR`, 2 directors) cleared
for **Rs 11.00** in 19 seconds (ledger: GST Rs 9 + 2 news searches). Even if every person needed both article fetches it is Rs 9 + 6 credits, about Rs 15.

**Measured includes failures:** rejected and held vendors are also checked. So we quote
*all spend ÷ vendors cleared*, which is what `main.py costs` prints.

**Two numbers to confirm on the day:**
1. `crustdata_credit_inr` is a placeholder (Rs 1). Set it from the event's credit rate.
2. On KnowYourGST's flat plan, the real marginal cost per lookup is near zero above the plan fee. Rs 9 overstates it, which is the conservative direction.

## Unit economics (formula, then fill in)
```
price per cleared vendor   P   = Rs 400                              (config.toml [finance])
measured cost per cleared  C   = from `main.py costs`
gross margin per vendor        = P - C
monthly, at N cleared vendors  = N × (P - C) - fixed costs (KnowYourGST plan, hosting)
```
Worked example, labelled **illustrative** until C is measured: N = 100 cleared vendors a month and
C = Rs 15 gives 100 × 385 = Rs 38,500 gross per month. That covers a Rs 2,500 GST plan many times over.

## Pricing logic
- **Rs 400** sits below full-service verification (Rs 500–5,000) and far above raw API cost (Rs 1–49), because we sell a finished, evidenced decision, not data.
- **Charging per cleared vendor** means the client never pays for a rejection. Our cost of rejected and held vendors is already included in C.
- **Alternative if a judge pushes:** Rs 250 per vendor checked, whatever the verdict. That is simpler for procurement to budget, and the margin is still high.

## Likely questions
- **"What if volume grows 100x?"** Cost is linear per vendor and there is no model-token cost. Volume pricing on GST APIs (Rs 1–5 per check) lowers C further.
- **"What stops a competitor?"** The decision layer: duplicate and lookalike checks against the client's own master, namesake-safe screening, the approval trail and exactly-once onboarding. These are not in a raw KYB API.
- **"What is your biggest cost risk?"** Paid CIN lookups (Rs 19) if the client requires registry directors. That moves C to about Rs 30–35, still under 10% of the price.
