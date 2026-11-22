"""Shared helpers for registry source adapters (GST and company registry).

Every adapter returns the same shape from gstin() / cin():

    {
      "exists": True | False | None,     # found / registry says no such record / cannot tell
      "reason": "record retrieved" | why not,
      "resp":   caller.Resp or None,     # None when nothing was called (source not configured)
      "fields": {claim: (value, json_path)},
    }

json_path must resolve inside the saved raw response (data/raw/...), because
evidence cites it. Claims used by the pipeline:
    GST: legal_name, trade_name, status, registration_date, constitution, last_updated
    CIN: name, status, pan, directors
"""


def extract(record, prefix, spec):
    """Pick the first non-empty key for each claim.

    spec = {claim: (candidate_key, ...)}; returns {claim: (value, prefix + key)}.
    """
    out = {}
    if not isinstance(record, dict):
        return out
    for claim, keys in spec.items():
        for k in keys:
            if record.get(k) not in (None, "", []):
                out[claim] = (record[k], prefix + k)
                break
    return out


def result(exists, reason, resp, fields=None):
    return {"exists": exists, "reason": reason, "resp": resp, "fields": fields or {}}


def not_configured(kind):
    """Result when no live source is configured for this registry. Nothing is called or billed."""
    return result(None, f"no live {kind} source configured (config: sources.kyb.{kind}_provider = \"none\")", None)
