"""KnowYourGST: live GSTIN search (GST registry only, no CIN).

    GET https://www.knowyourgst.com/developers/gstincall/?gstin=<GSTIN>
    header  passthrough: <API key>          (env var named in config, default GST_API_KEY)

Documented success response (knowyourgst.com/gstin-search-api, read 22 Nov 2026):

    {"status": "Active", "registration-date": "02/07/2017", "business": "...",
     "adress": {..., "location": "Trivandrum", "state": "Kerala", "pincode": "695014"},
     "gstin": "32AAAGM0289C1ZS", "dealer-type": "Regular", "trade-name": "INDIAN RAILWAYS",
     "entity-type": "Government Department", "pan": "AAAGM0289C", "legal-name": "Ministry of Railways"}

Live response (32AAAGM0289C1ZS, 22 Nov 2026, saved as tests/fixtures/knowyourgst_live_sample.json)
differs from the docs in two ways:
- an extra top-level "status_code": 1 (a success flag, not in the docs)
- "adress" also has "city" (e.g. "Thiruvananthapuram") next to "location" ("Trivandrum")

Notes:
- "status" is the GST registration status (Active / Cancelled ...), not an API
  success flag. Success = "status_code" == 1 (when present) AND "legal-name" present.
- "adress" is misspelled by the provider; we cite it as is.
- "registration-date" is DD/MM/YYYY; evidence converts it to ISO.
- The not-found format is not documented and not yet observed. A bad request came
  back as HTTP 400 with the JSON string "Bad Request." -> CallFailed -> CANNOT_VERIFY.
  A status_code other than 1, or a 200 without "legal-name", is CANNOT_VERIFY (with
  the code in the reason), never "does not exist": a wrong REJECTED costs more.

Not-found (observed live on 22 Nov 2026 with a made-up GSTIN that passes the check digit,
saved as tests/fixtures/knowyourgst_live_notfound.json):

    HTTP 200 {"status_code": 0, "gstin": "...", "error": "Invalid GST Number or GSTN servers are not responding."}

The provider cannot tell "no such GSTIN" from "the government GST network is down".
Rejecting on this alone would reject real vendors during an outage. So we run a CONTROL
lookup of a known-good GSTIN (config: sources.knowyourgst.control_gstin):
    control succeeds -> GSTN was responding, so the GSTIN does not exist -> exists=False (REJECTED)
    control fails    -> could be an outage                               -> exists=None (CANNOT_VERIFY)
Both responses are kept as evidence. control_gstin = "" turns this off (always CANNOT_VERIFY).
"""
import os
from urllib.parse import urlencode

from ..caller import CallFailed, NotFound
from .registry_common import extract, result

GST_FIELDS = {
    "legal_name": ("legal-name",),
    "trade_name": ("trade-name",),
    "status": ("status",),
    "registration_date": ("registration-date",),
    "constitution": ("entity-type",),        # e.g. "Proprietorship", "Private Limited Company"
}
AMBIGUOUS_NOT_FOUND = "invalid gst number"          # start of the provider's not-found-or-outage error
ADDRESS_FIELDS = {"city": ("city",), "locality": ("location",), "state": ("state",), "pincode": ("pincode",)}


class KnowYourGST:
    def __init__(self, caller, cfg):
        self.c, self.cfg = caller, cfg
        s = cfg["sources"]["knowyourgst"]
        self.url = s["base_url"].rstrip("/") + s["gstin_path"]
        self.headers = {"passthrough": os.environ.get(s["api_key_env"], "")}

    def gstin(self, job_id, gstin):
        url = f"{self.url}?{urlencode({'gstin': gstin})}"
        try:
            resp = self.c.call(job_id, "kyb.gstin", self.cfg["costs"]["gstin_lookup"], "GET", url, self.headers)
        except NotFound as e:
            return result(False, str(e), e.resp)

        body = resp.body
        if not isinstance(body, dict):
            return result(None, f"malformed response: expected a JSON object, got {str(body)[:80]!r}", resp)

        code = body.get("status_code")
        if code is not None and code != 1:
            msg = (body.get("message") or body.get("error") or "").strip()
            if code == 0 and AMBIGUOUS_NOT_FOUND in msg.lower():
                return self._settle_not_found(job_id, gstin, resp, msg)
            return result(None, f"provider returned status_code {code} {msg}".strip(), resp)

        fields = extract(body, "", GST_FIELDS)
        fields.update(extract(body.get("adress"), "adress.", ADDRESS_FIELDS))
        if "legal_name" not in fields:
            return result(None, "malformed response: no legal-name field", resp, fields)
        return result(True, "record retrieved", resp, fields)

    def _settle_not_found(self, job_id, gstin, resp, msg):
        """Tell 'no such GSTIN' from 'GSTN down' with one control lookup of a known-good GSTIN."""
        control = self.cfg["sources"]["knowyourgst"].get("control_gstin", "")
        if not control or control == gstin:
            return result(None, f"provider: '{msg}'; cannot tell an invalid GSTIN from a GSTN outage "
                          "(no control lookup configured)", resp)
        url = f"{self.url}?{urlencode({'gstin': control})}"
        try:
            ctrl = self.c.call(job_id, "kyb.gstin_control", self.cfg["costs"]["gstin_lookup"], "GET", url, self.headers)
        except (CallFailed, NotFound) as e:
            return result(None, f"provider: '{msg}'; control lookup of {control} also failed ({e}), "
                          "so GSTN may be down", resp)
        body = ctrl.body if isinstance(ctrl.body, dict) else {}
        if body.get("status_code") == 1 and body.get("legal-name"):
            out = result(False, f"provider: '{msg}'; a control lookup of {control} at {ctrl.retrieved_at} "
                         "succeeded, so GSTN was responding and this GSTIN is not registered", resp)
            out["control"] = (ctrl, control)
            return out
        return result(None, f"provider: '{msg}'; control lookup of {control} did not return a record, "
                      "so GSTN may be down", resp)

    def cin(self, job_id, cin):
        raise NotImplementedError("KnowYourGST has no company registry (CIN) lookup")
