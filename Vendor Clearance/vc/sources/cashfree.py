"""Cashfree Secure ID: GSTIN and CIN verification.

    POST {base_url}{gstin_path}   body {"gstin": ...}
    POST {base_url}{cin_path}     body {"cin": ...}
    headers X-Client-Id / X-Client-Secret

Warning: the sandbox base URL returns fixed test data. That counts as mock
data and cannot be used in a judged run; use the production URL with real
credentials, or another provider.

Parsing is strict: a response counts only if the provider does not signal
failure and the record carries its identity field (legal name / company name).
Anything else is "malformed", never an empty record.
"""
import os

from ..caller import NotFound
from .registry_common import extract, result

GST_FIELDS = {
    "legal_name": ("legal_name", "legalName", "legal_name_of_business", "lgnm"),
    "trade_name": ("trade_name", "tradeName", "trade_name_of_business", "tradeNam"),
    "status": ("gst_in_status", "gstin_status", "registration_status", "status", "sts"),
    "registration_date": ("registration_date", "date_of_registration", "rgdt"),
    "constitution": ("constitution_of_business", "business_type", "ctb"),
    "last_updated": ("last_update_date", "lstupdt", "last_updated"),
}
CIN_FIELDS = {
    "name": ("company_name", "companyName", "name"),
    "status": ("company_status", "companyStatus", "status"),
    "pan": ("pan", "company_pan"),
    "directors": ("directors", "director_details", "signatories"),
}


def locate(body):
    """Return (record, json_path_prefix). Cashfree nests some responses under 'data'."""
    if isinstance(body, dict) and isinstance(body.get("data"), dict):
        return body["data"], "data."
    if isinstance(body, dict) and isinstance(body.get("taxpayerInfo"), dict):
        return body["taxpayerInfo"], "taxpayerInfo."
    return body, ""


def provider_ok(body):
    """True / False from an explicit success signal, or None when the response has none."""
    if not isinstance(body, dict):
        return False
    for k in ("success", "valid", "flag"):
        if isinstance(body.get(k), bool):
            return body[k]
    st = body.get("status")
    if isinstance(st, str) and st.upper() in ("SUCCESS", "FAILED", "FAILURE", "ERROR"):
        return st.upper() == "SUCCESS"
    return None


class CashfreeRegistry:
    def __init__(self, caller, cfg):
        self.c, self.cfg = caller, cfg
        s = cfg["sources"]["cashfree"]
        self.base = s["base_url"].rstrip("/")
        self.gst_path, self.cin_path = s["gstin_path"], s["cin_path"]
        self.headers = {"X-Client-Id": os.environ.get(s["client_id_env"], ""),
                        "X-Client-Secret": os.environ.get(s["client_secret_env"], ""),
                        "Content-Type": "application/json"}

    def _lookup(self, job_id, call_name, cost, path, body, spec, must_have):
        try:
            resp = self.c.call(job_id, call_name, cost, "POST", self.base + path, self.headers, body)
        except NotFound as e:
            return result(False, str(e), e.resp)
        ok = provider_ok(resp.body)
        record, prefix = locate(resp.body)
        fields = extract(record, prefix, spec)
        if ok is False:
            msg = resp.body.get("message") if isinstance(resp.body, dict) else None
            return result(False, f"provider reported failure: {msg}", resp)
        if must_have not in fields:
            return result(None, f"malformed response: no {must_have} field", resp, fields)
        return result(True, "record retrieved", resp, fields)

    def gstin(self, job_id, gstin):
        return self._lookup(job_id, "kyb.gstin", self.cfg["costs"]["gstin_lookup"], self.gst_path,
                            {"gstin": gstin}, GST_FIELDS, "legal_name")

    def cin(self, job_id, cin):
        return self._lookup(job_id, "kyb.cin", self.cfg["costs"]["cin_lookup"], self.cin_path,
                            {"cin": cin}, CIN_FIELDS, "name")
