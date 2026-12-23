"""Step 1: is the request row usable?

Rules:
- A missing field is not a malformed field. Omitting a PAN is fine; sending a
  PAN in the wrong format is a FAIL.
- A malformed GSTIN (bad format or check digit) is a FAIL found before any API
  call, so it costs nothing.
- Problems found while parsing the row (vc/intake.py) make the input UNKNOWN.
"""
from .. import match
from ..findings import F, FAIL, PASS, UNKNOWN
from ..privacy import mask_value

# (request field, format regex or None for GSTIN, label for messages)
ID_FORMATS = (("gstin", None, "GSTIN"), ("pan", match.PAN_RE, "PAN"), ("cin", match.CIN_RE, "CIN"))


def run(p, job_id, vendor, problems):
    # A row that is not even an object has nothing else to check.
    if vendor.get("vendor_id") is None and "row is not an object" in " ".join(problems):
        return [F("input", UNKNOWN, "; ".join(problems))]

    out = [F("input", PASS if not problems else UNKNOWN,
             "request row is complete" if not problems else "; ".join(problems))]

    for field, regex, label in ID_FORMATS:
        value = vendor.get(field)
        if value is None:
            continue                                        # omitted is not malformed
        ev = p.ev.from_request(job_id, f"request.{field}", value, field)
        if field == "gstin":
            state = match.check_gstin(value)                # "valid" or "malformed: ..."
            if state != "valid":
                out.append(F("input", FAIL, f"submitted GSTIN {value} is {state}", [ev]))
        elif not regex.match(value):
            shown = mask_value(value) if field in p.cfg["privacy"]["mask_fields"] else value
            out.append(F("input", FAIL, f"submitted {label} {shown} is malformed", [ev]))
    return out
