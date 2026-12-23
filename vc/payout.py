"""Adding a cleared vendor's bank account for payouts. An irreversible action, so it
runs only after a reviewer approves it, and only once (vc/actions.py).

Providers (config.toml [payout].provider):
    "outbox"     No money system is touched. Writes the setup request (bank details
                 masked) to data/outbox/ for a teammate. Default until test keys exist.
    "razorpayx"  RazorpayX TEST MODE: creates a Contact and a bank Fund Account.
                     POST {base}/contacts       {name, email, type: "vendor", reference_id}
                     POST {base}/fund_accounts  {contact_id, account_type: "bank_account",
                                                 bank_account: {name, ifsc, account_number}}
                 HTTP basic auth with key id / secret from env. A key id that does not
                 start with "rzp_test_" is refused: live mode is never used.
                 (Endpoints per RazorpayX docs; confirm with one test-mode call.)

Exactly once, even if the process dies mid-call (an "uncertain outcome"):
    Every attempt first LOOKS UP what may already exist, then creates only what is missing.
        contact       found by reference_id = the action key (unique per vendor and bank account)
        fund account  found by contact_id + IFSC + account number
    A timeout or 5xx is uncertain: the next attempt's lookup settles it, so a retry
    can never create a second contact or a second fund account.
"""
import json
import os

import requests

from .privacy import mask_obj


class PayoutError(Exception):
    pass


class _Uncertain(Exception):
    """The provider may or may not have acted (timeout, 5xx). Reconcile, then retry."""


# ---------- outbox (no money system) ----------

def add_via_outbox(cfg, key, payload):
    path = os.path.join(cfg["actions"]["outbox_dir"], f"{key}.json")
    if os.path.exists(path):                                      # already done before a kill
        return {"status": "already_requested", "provider": "outbox", "outbox": path}
    os.makedirs(os.path.dirname(path), exist_ok=True)
    msg = {"type": "payout_account_setup", **mask_obj(payload, cfg["privacy"]["mask_fields"])}
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(msg, f, indent=2)
    os.replace(tmp, path)                                         # atomic
    return {"status": "requested", "provider": "outbox", "outbox": path}


# ---------- RazorpayX test mode ----------

class RazorpayX:
    def __init__(self, cfg, http=None):
        s = cfg["sources"]["razorpayx"]
        self.base = s["base_url"].rstrip("/")
        self.key_id = os.environ.get(s["key_id_env"], "")
        self.secret = os.environ.get(s["key_secret_env"], "")
        self.timeout = s.get("timeout_seconds", 15)
        self.attempts = s.get("max_attempts", 3)
        self.http = http or requests.Session()
        if not self.key_id.startswith("rzp_test_"):
            raise PayoutError("RazorpayX key id is missing or is not a test key (rzp_test_...); live mode is never used")

    def _req(self, method, path, params=None, body=None):
        try:
            r = self.http.request(method, self.base + path, auth=(self.key_id, self.secret),
                                  params=params, json=body, timeout=self.timeout)
        except requests.RequestException as e:                   # timeout or connection drop: may have acted
            raise _Uncertain(f"{method} {path}: {type(e).__name__}") from e
        if r.status_code >= 500 or r.status_code == 429:
            raise _Uncertain(f"{method} {path}: HTTP {r.status_code}")
        try:
            data = r.json()
        except ValueError:
            raise _Uncertain(f"{method} {path}: non-JSON body (HTTP {r.status_code})")
        if r.status_code >= 400:                                 # a definite refusal: nothing was created
            msg = (data.get("error") or {}).get("description") if isinstance(data, dict) else data
            raise PayoutError(f"{method} {path}: HTTP {r.status_code}: {msg}")
        return data

    # lookups (reconcile)
    def _find_contact(self, reference_id):
        items = self._req("GET", "/contacts", params={"reference_id": reference_id}).get("items", [])
        return next((c for c in items if c.get("reference_id") == reference_id), None)

    def _find_fund_account(self, contact_id, ifsc, account_number):
        items = self._req("GET", "/fund_accounts", params={"contact_id": contact_id}).get("items", [])
        for fa in items:
            ba = fa.get("bank_account") or {}
            found = str(ba.get("account_number", ""))
            # Compare the whole number. Fall back to the last four digits only if the provider masks it.
            same = found == account_number if found.isalnum() and "X" not in found.upper() \
                else found[-4:] == account_number[-4:]
            if ba.get("ifsc") == ifsc and same:
                return fa
        return None

    def add(self, key, p):
        """Create (or find) the contact and bank fund account. Returns ids, never the account number."""
        last = None
        for _ in range(self.attempts):
            try:
                contact = self._find_contact(key) or self._req("POST", "/contacts", body={
                    "name": p["name"], "email": p.get("email"), "type": "vendor", "reference_id": key,
                    "notes": {"vendor_id": str(p.get("vendor_id")), "gstin": str(p.get("gstin"))}})
                fa = self._find_fund_account(contact["id"], p["ifsc"], p["bank_account"]) or self._req(
                    "POST", "/fund_accounts", body={
                        "contact_id": contact["id"], "account_type": "bank_account",
                        "bank_account": {"name": p["name"], "ifsc": p["ifsc"], "account_number": p["bank_account"]}})
                return {"status": "added", "provider": "razorpayx", "mode": "test",
                        "contact_id": contact["id"], "fund_account_id": fa["id"]}
            except _Uncertain as e:
                last = e                                         # next loop iteration reconciles first
        raise PayoutError(f"outcome still uncertain after {self.attempts} attempts ({last}); "
                          "nothing is retried blindly: check the RazorpayX test dashboard for reference_id " + key)


def add_payout_account(cfg, key, payload, http=None):
    """Entry point used by the executor. Raises PayoutError on a definite failure."""
    provider = cfg.get("payout", {}).get("provider", "outbox")
    if provider == "outbox":
        return add_via_outbox(cfg, key, payload)
    if provider == "razorpayx":
        return RazorpayX(cfg, http).add(key, payload)
    raise PayoutError(f"unknown payout provider '{provider}'")
