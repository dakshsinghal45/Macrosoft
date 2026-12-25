# What the tests prove, and what was checked live

The rules allow mock data only in tests. This page states exactly which test data is real, which is
built from documentation, and which is synthetic, so nobody mistakes a passing test for a live check.

## Live checks (real APIs, 22 Nov 2026)

| What | Result | Saved as |
|---|---|---|
| KnowYourGST lookup of a real GSTIN (32AAAGM0289C1ZS) | Record found. Two fields are not in the docs: `status_code`, `adress.city` | `tests/fixtures/knowyourgst_live_sample.json` |
| KnowYourGST lookup of a made-up GSTIN (valid check digit) | `status_code: 0`, "Invalid GST Number or GSTN servers are not responding" | `tests/fixtures/knowyourgst_live_notfound.json` |
| Crustdata news search | `start_date` returned 0 news; news-only works; results have no date; links are Google redirects | `tests/fixtures/crustdata_live_news_search.json` |
| Crustdata article fetch | Follows Google redirects; full HTML; JSON-LD `datePublished` present | `tests/fixtures/crustdata_live_fetch_trimmed.json` (trimmed, real text) |
| Crustdata search with forum rants about a real founder | Results are labelled `web`, so they are ignored as evidence | `tests/fixtures/search_forum_rant.json` |
| **Full pipeline, `main.py run`**: Delhivery Limited, 06AAPCS9575E1ZR, 2 directors | **CLEARED**, Rs 11.00, 19 s, all facts cited | `requests/sample.json` (V-101) |

## How the offline tests fake the APIs

| Source | Fake used in tests | Matches live? |
|---|---|---|
| GST (KnowYourGST, the shipped `gst_provider`) | `kyg_body()` in `tests/test_pipeline.py`, built in the exact shape of the live response. Not-found returns the real captured body | Yes: same keys, flags and not-found body as live |
| Company registry (CIN) | Cashfree-shaped responses | **Documentation only.** No live CIN source is configured (`cin_provider = "none"`), so live runs report CANNOT_VERIFY for a submitted CIN |
| News search | Results without a date, like live | Yes |
| Article fetch | HTML pages dated by JSON-LD, like live | Yes |
| Claude document reading | `FakeClaude` in `tests/test_documents_and_bank.py`, built from the API docs (read 23 Dec 2026) | **Documentation only.** Not called live yet, and not tried on real documents |
| gstinapi (optional GST source) | `FakeGstinApi` in `tests/test_week1_tools.py`, built from the docs and OpenAPI file (read 25 Dec 2026) | **Documentation only.** Not called live |
| RazorpayX | A stateful fake of contacts and fund accounts | **Documentation only.** Not called live; the default payout provider is the outbox |

News screening and payouts are off in the shipped config. The tests turn them on so the code stays checked.

## Measuring how well Claude reads documents

The PRD target is at least 95% of fields correct on 20 samples.

1. Collect documents, with each owner's permission. Put them in `samples/`, which git ignores. Never commit them.
2. Copy `docs/answers.template.csv` to `samples/answers.csv`. Type the right answers from the paper, not from Claude's output.
3. Run `python3 main.py measure samples/answers.csv`.

The result separates **blank** (the user types it, slower but safe) from **wrong** (dangerous, because the user may not
notice). Look at the wrong count first: 95% correct with 5% wrong account numbers is not good enough.
Delete the samples when the measurement is done.

## Not bypasses

These tests change state on purpose, to prove the real code survives failure:
- `KeyboardInterrupt` raised inside a step simulates a kill.
- `claimed_at = 0` simulates an expired lease after a worker dies.
- Editing a payload after approval simulates tampering.
- Lowering the cost limit, or changing the config hash, proves limits and policy changes take effect.

No test changes the verdict logic, the parsers or the caller. The shipped `config.toml` is loaded as it
is; tests only redirect file paths to a temporary folder and set fake keys.

## Data a live run must not rely on

- `requests/vendor_master.sample.json` is sample data. Every duplicate and lookalike reason based on it
  says "SAMPLE vendor master". Load the client's real master before a judged run.
- `crustdata_credit_inr` (Rs 1) and `gstin_lookup` (Rs 9) are configured prices, not invoices. The ledger
  measures how many calls a job makes; these prices turn that into rupees.
