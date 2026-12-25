"""gstinapi.com: pay-per-call GSTIN lookup (GST registry only, no CIN).

    GET https://gstinapi.com/api/get-taxpayer-info/<GSTIN>
    header  x-api-key: <API key>            (env var named in config, default GSTINAPI_KEY)

Built from the provider's docs and OpenAPI file (read 25 Dec 2026). NOT yet called live:
capture one real response as a fixture before relying on it (docs/TESTING.md).

    200 {"taxpayer_data": {"status_code": 1, "gstin", "name", "tradename", "status",
                           "registrationDate", "constitution", "pradr", ...}, ...}      found
    200 {"taxpayer_data": {"status_code": 0, "error": {"error_cd", "message"}}}         no registration, or bad check digit
    401 / 402                                                                            key or credits
    502                                                                                  GST network down, not charged

Freshness: the docs say some answers come from a cache, and this endpoint does not say which.
So its evidence is never dated or described as a live record (Resp.live = False).
"""
import os

from ..caller import NotFound
from .registry_common import extract, result

GST_FIELDS = {
    "legal_name": ("name",),
    "trade_name": ("tradename",),
    "status": ("status",),
    "registration_date": ("registrationDate",),
    "constitution": ("constitution",),
}
# The docs give outages their own code (502). If a not-found message still mentions one, do not reject on it.
OUTAGE_WORDS = ("server", "respond", "timeout", "timed out", "unavailable", "try again", "later")


class GstinApi:
    def __init__(self, caller, cfg):
        self.c = caller
        s = cfg["sources"]["gstinapi"]
        self.url = s["base_url"].rstrip("/") + "/api/get-taxpayer-info/"
        self.cost = s["cost_inr"]
        self.headers = {"x-api-key": os.environ.get(s["api_key_env"], "")}

    def gstin(self, job_id, gstin):
        try:
            resp = self.c.call(job_id, "kyb.gstin", self.cost, "GET", self.url + gstin, self.headers)
        except NotFound as e:                       # HTTP 404 is not documented here, so it proves nothing
            return result(None, f"undocumented answer: {e}", e.resp)
        resp.live = False
        rec = resp.body.get("taxpayer_data") if isinstance(resp.body, dict) else None
        if not isinstance(rec, dict):
            return result(None, "malformed response: no taxpayer_data object", resp)

        if rec.get("status_code") == 0:
            err = rec.get("error")
            msg = str((err or {}).get("message") or "") if isinstance(err, dict) else ""
            if not msg or any(w in msg.lower() for w in OUTAGE_WORDS):
                return result(None, f"provider: '{msg or 'no message'}'; cannot tell an invalid GSTIN from an outage", resp)
            return result(False, f"provider reports no registration: '{msg}'", resp)
        if rec.get("status_code") != 1:
            return result(None, f"provider returned status_code {rec.get('status_code')}", resp)
        if str(rec.get("gstin") or gstin).upper() != gstin:
            return result(None, "provider returned a different GSTIN", resp)

        fields = extract(rec, "taxpayer_data.", GST_FIELDS)
        if "legal_name" not in fields:
            return result(None, "malformed response: no legal name", resp, fields)
        return result(True, "record retrieved", resp, fields)

    def cin(self, job_id, cin):
        raise NotImplementedError("gstinapi has no company registry (CIN) lookup")
