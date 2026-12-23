# Input and output formats

The problem statement says the input and output formats arrive in the kickoff kit. Until then we use
our own format, defined below. **Swapping to the organizer's format is a config edit** in
`config.toml [io.input]` and `[io.output]` (code: `vc/io_formats.py`). Verdict names are mapped
separately, in `[verdict].labels`.

```
their request.json --[io.input]--> our request --> pipeline --> store --[io.output]--> data/results/<batch_id>.json
```

Paths are dot-separated keys into nested JSON: `"tax.gst_number"` means `{"tax": {"gst_number": ...}}`.

---

## Our input format (the default)

```json
{
  "request_id": "SAMPLE-1",
  "vendors": [
    {"vendor_id": "V-101", "name": "Delhivery Limited", "gstin": "06AAPCS9575E1ZR",
     "pan": "AAPCS9575E", "cin": "L63090DL2011PLC221234",
     "directors": ["Sahil Barua", {"name": "Kiran Testdirector", "din": "01234567"}],
     "city": "Gurugram", "bank_account": "123456789012", "account_holder": "Delhivery Limited", "ifsc": "HDFC0001234",
     "email": "teammate-a@outbox.test"}
  ]
}
```

| Field | Required | Notes |
|---|---|---|
| `request_id` | recommended | Binds job ids: the same request id and vendor resubmitted reuses the job |
| `vendors` (or a single `vendor`) | yes | One job per row; a bad row never aborts the batch |
| `name` | yes | Compared with the GST **legal** name |
| `gstin` | needed to clear | Missing → CANNOT_VERIFY; bad check digit → REJECTED at Rs 0 |
| `pan`, `cin` | optional | A CIN with no live company registry source → CANNOT_VERIFY |
| `directors` | optional | Names, or `{name, din}` objects; the DIN is a second identifier in screening |
| `city` | optional | A second identifier in screening (the GST address city is also used) |
| `bank_account` | optional | Compared with the vendor master. Needs `account_holder` |
| `account_holder` | with `bank_account` | Name on the cheque, compared with the GST legal name. Missing → CANNOT_VERIFY |
| `ifsc` | optional | Needed with the bank account only if payouts are turned on |
| `email` | optional | Where the onboarding or rejection email goes (outbox only) |

## Our output format (the default)

`data/results/<batch_id>.json`, rewritten after every state change (run, resume, approve, execute,
close). Print it with `python3 main.py results [batch_id]`.

```json
{
  "request_id": "LIVE-1", "batch_id": "B-14fa875f2c1c", "generated_at": "2026-11-22T16:47:49+0530",
  "total_cost_inr": 11.0,
  "vendors": [{
    "job_id": "J-3891089f7d50", "row_index": 0,
    "vendor": {"vendor_id": "V-DLV-1", "name": "Delhivery Limited", "gstin": "06AAPCS9575E1ZR", "bank_account": "********9012"},
    "verdict": {"code": "CLEARED", "label": "CLEARED"},
    "status": "AWAITING_APPROVAL",
    "reasons": [], "review": [], "missing": [], "closed_by": null,
    "checks": [{"check": "legal_name", "outcome": "PASS",
                "reason": "submitted name 'Delhivery Limited' matches registry legal name 'DELHIVERY LIMITED' (score 1.0)",
                "sources": [{"source": "https://www.knowyourgst.com/developers/gstincall/?gstin=06AAPCS9575E1ZR",
                             "record_ref": "06AAPCS9575E1ZR", "field": "legal-name", "value": "DELHIVERY LIMITED",
                             "record_date": "2026-11-22", "date_basis": "live registry lookup: record as it stood at retrieval",
                             "retrieved_at": "2026-11-22T11:17:49+00:00", "raw_ref": "J-3891089f7d50-kyb.gstin-8677ad458651.json"}]}],
    "actions": [{"type": "ACTIVATE_VENDOR", "key": "06bb3636fc0502b90e22c56b", "status": "PENDING"}],
    "cost_inr": 11.0, "policy_version": "95f00531c842"
  }]
}
```

**Paths you can map from** (into one vendor result): `job_id`, `row_index`, `vendor.<field>`,
`verdict.code`, `verdict.label`, `status`, `reasons`, `review`, `missing`, `closed_by`, `checks`,
`actions`, `cost_inr`, `policy_version`. Batch level: `request_id`, `batch_id`, `generated_at`,
`total_cost_inr`.

---

## When the kickoff kit arrives: swap in 4 steps

1. **Input.** In `[io.input]`, point `request_id` and `vendors` at their keys. In `[io.input.vendor]`,
   set each of our fields to the path where *their* row keeps it. If their directors are objects, set
   `director_name` and `director_din` to their key names. Delete lines for fields they don't send.
   ```toml
   [io.input]
   request_id = "meta.requestId"
   vendors = "payload.carriers"
   [io.input.vendor]
   vendor_id = "carrierCode"
   name = "legalName"
   gstin = "tax.gstNumber"
   directors = "promoters"
   director_name = "fullName"
   director_din = "dinNumber"
   ```
2. **Output.** Set `vendors` to the key that holds their result list. Add `[io.output.vendor]`
   (`their key = our path`) and, if needed, `[io.output.batch]`. Without these tables, our canonical
   format is written unchanged.
   ```toml
   [io.output]
   vendors = "results"
   [io.output.vendor]
   carrier_id = "vendor.vendor_id"
   decision = "verdict.label"
   reasons = "reasons"
   cannot_verify = "missing"
   evidence = "checks"
   ```
3. **Verdict words.** If they want, for example, `VERIFIED / NOT_VERIFIED / CANNOT_VERIFY`, edit
   `[verdict].labels`.
4. **Check.** Run `python3 -m pytest -q tests`, then run one of their sample requests and read
   `python3 main.py results`.

Changing `config.toml` changes the policy version: jobs that are already open re-decide under the new
config without re-billing any lookup.

`tests/test_io_formats.py` shows a full made-up "kit" format mapped by config alone.
