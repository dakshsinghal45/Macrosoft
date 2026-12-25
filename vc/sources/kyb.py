"""Registry facts (GST and company registry) through KYB APIs.

The GST and MCA portals sit behind captchas, so we never scrape them. A KYB
provider relays the registry record as JSON; we keep the raw response and cite
exact JSON paths into it.

Which provider answers which registry is chosen in config.toml:

    [sources.kyb]
    gst_provider = "knowyourgst"   # "knowyourgst" | "gstinapi" | "cashfree" | "none"
    cin_provider = "none"          # "cashfree" | "none"

"none" means no live source: nothing is called or billed, and the check
reports CANNOT_VERIFY naming the missing record. Adding a provider = one module
in vc/sources/ with gstin()/cin() returning the shape in registry_common.py,
plus one line in PROVIDERS below.
"""
from .cashfree import CashfreeRegistry
from .gstinapi import GstinApi
from .knowyourgst import KnowYourGST
from .registry_common import not_configured

PROVIDERS = {
    "cashfree": CashfreeRegistry,
    "gstinapi": GstinApi,
    "knowyourgst": KnowYourGST,
}


class KYB:
    """Routes GST lookups and CIN lookups to the providers named in config."""

    def __init__(self, caller, cfg):
        self.c, self.cfg = caller, cfg
        s = cfg["sources"]["kyb"]
        self.gst_name = s.get("gst_provider", "none")
        self.cin_name = s.get("cin_provider", "none")
        self._gst = self._make(self.gst_name)
        self._cin = self._gst if self.cin_name == self.gst_name else self._make(self.cin_name)

    def _make(self, name):
        if name == "none":
            return None
        if name not in PROVIDERS:
            raise ValueError(f"unknown registry provider '{name}'; choose one of {sorted(PROVIDERS)} or 'none'")
        return PROVIDERS[name](self.c, self.cfg)

    def gstin(self, job_id, gstin):
        return self._gst.gstin(job_id, gstin) if self._gst else not_configured("gst")

    def cin(self, job_id, cin):
        return self._cin.cin(job_id, cin) if self._cin else not_configured("cin")
