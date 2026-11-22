"""Steps 3 and 4: fetch the live GST and company (CIN) registry records.

These are data steps: they return a record, not findings. Step 5 (checks)
turns the record into findings.

Returned record:
    {
      "exists":   True (record found) | False (registry says it does not exist) | None (unknown),
      "reason":   human-readable status,
      "fields":   {claim: {"value": ..., "evidence": evidence_id}},
      "evidence": evidence id for a not-found answer (only when exists is False),
      "directors": [{"name": ..., "evidence": ..., "din": ...}]   (CIN only, when the source gives them;
                                                                   "din" only when the source has it),
      "skipped":  True when no valid identifier was submitted, so nothing was queried
    }

Source failures (outage, bad credentials, no credits) become exists=None, which
later shows up as CANNOT_VERIFY naming the missing record. They are never
treated as "not found".
"""
from .. import match
from ..caller import AuthError, CallFailed, CreditsError


def _fetch(p, job_id, kind, ident):
    """Call the configured source for `kind` ("gst" or "cin") and wrap every field in evidence."""
    try:
        r = p.kyb.gstin(job_id, ident) if kind == "gst" else p.kyb.cin(job_id, ident)
    except (AuthError, CreditsError, CallFailed) as e:
        return {"exists": None, "reason": f"source unavailable: {e}", "fields": {}}

    resp = r.get("resp")
    out = {"exists": r["exists"], "reason": r["reason"], "fields": {}}
    if resp is None:                         # source not configured: nothing was called, nothing to cite
        return out

    # A source-stated "last updated" date dates every field; the registration date dates itself.
    last_updated = r["fields"].get("last_updated")
    for claim, value_and_path in r["fields"].items():
        if claim == "directors":
            continue
        date_claim = value_and_path if claim == "registration_date" else last_updated
        out["fields"][claim] = {
            "value": value_and_path[0],
            "evidence": p.ev.from_api(job_id, f"{kind}.{claim}", resp, value_and_path, ident, date_claim),
        }

    if r["exists"] is False:
        out["evidence"] = p.ev.from_api(job_id, f"{kind}.not_found", resp, (r["reason"], "(whole response)"), ident)
        if r.get("control"):                     # the lookup that proved the registry was responding
            ctrl, ctrl_id = r["control"]
            out["control_evidence"] = p.ev.from_api(job_id, f"{kind}.control_lookup", ctrl,
                                                    (ctrl.body.get("legal-name"), "legal-name"), ctrl_id)

    # Directors: a list of names or of {"name": ...} objects, each cited by its index in the response.
    dirs = r["fields"].get("directors")
    if dirs:
        names, path = dirs
        out["directors"] = []
        for i, d in enumerate(names if isinstance(names, list) else []):
            name = d.get("name") if isinstance(d, dict) else d
            if not name:
                continue
            field = f"{path}[{i}]" + (".name" if isinstance(d, dict) else "")
            person = {"name": str(name), "evidence": p.ev.from_api(
                job_id, f"{kind}.director", resp, (name, field), ident, last_updated)}
            # Keep the DIN when the registry gives one: it is the strongest second identifier for screening.
            din = next((d[k] for k in ("din", "DIN", "director_din") if isinstance(d, dict) and d.get(k)), None)
            if din:
                person["din"] = str(din).strip()
            out["directors"].append(person)
    return out


def gst(p, job_id, v):
    """Step 3: GST registry record. Only queried for a GSTIN with a valid check digit."""
    if not v.get("gstin") or match.check_gstin(v["gstin"]) != "valid":
        return {"exists": None, "reason": "no valid GSTIN submitted, registry not queried", "fields": {}, "skipped": True}
    return _fetch(p, job_id, "gst", v["gstin"])


def cin(p, job_id, v):
    """Step 4: company registry record. Only queried when a well-formed CIN is submitted."""
    if not v.get("cin") or not match.CIN_RE.match(v["cin"]):
        return {"exists": None, "reason": "no valid CIN submitted", "fields": {}, "skipped": True}
    return _fetch(p, job_id, "cin", v["cin"])
