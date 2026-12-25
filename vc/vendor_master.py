"""The client's vendor master: the list of vendors already onboarded.

It is read fresh on every check (never cached), so a vendor activated by an
earlier job is seen by the next duplicate and lookalike check.

Bank accounts are never written in plain text. A row we add stores
    bank_account_hash   HMAC-SHA256 of the account number with a secret key
    bank_account_last4  for a person to recognise it
so the duplicate check still works while the file holds no usable account number.
The key is keyed (HMAC), not a bare hash, because account numbers are short
enough to brute-force from a plain hash. IFSC is not stored, and PAN is not
stored because it is inside the GSTIN.

Rows supplied by the client may still carry a plain `bank_account`; both forms
are compared.
"""
import hashlib
import hmac
import json
import os
import secrets
from datetime import datetime, timezone

from .match import clean_id

KEY_ENV = "VENDOR_MASTER_HASH_KEY"


def load_master(cfg):
    """Return (rows, meta) or (None, reason_text).

    meta = {"path": ..., "mtime": ISO timestamp}; the mtime dates the snapshot in evidence.
    """
    path = cfg["actions"]["vendor_master_path"]
    if not os.path.exists(path):
        return None, f"vendor master file not found at {path}"
    try:
        with open(path) as f:
            rows = json.load(f)
    except ValueError as e:
        return None, f"vendor master is not valid JSON: {e}"
    if not isinstance(rows, list):
        return None, "vendor master is not a list"
    mtime = datetime.fromtimestamp(os.path.getmtime(path), timezone.utc).isoformat(timespec="seconds")
    # Rows copied from requests/vendor_master.sample.json carry "_sample": true. Checks that use them say so,
    # so a run on the sample master is never presented as a check against the client's real vendors.
    sample = any(isinstance(r, dict) and r.get("_sample") for r in rows)
    return rows, {"path": path, "mtime": mtime, "sample": sample}


def sample_note(meta):
    """Text appended to duplicate and lookalike reasons when the master is the sample file."""
    return " [SAMPLE vendor master, not the client's records: load the client's master before a judged run]" \
        if meta.get("sample") else ""


# ---------- bank account hashing ----------

def hash_key(cfg):
    """The HMAC key: env VENDOR_MASTER_HASH_KEY, else a key file created once next to the database.

    The key must stay the same for the life of the vendor master, or old hashes stop matching.
    Never commit it (data/ is git-ignored).
    """
    env = os.environ.get(KEY_ENV)
    if env:
        return env.encode()
    path = os.path.join(os.path.dirname(cfg["paths"]["db"]) or ".", "master_hash.key")
    if not os.path.exists(path):
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)   # owner-only, never overwritten
        with os.fdopen(fd, "w") as f:
            f.write(secrets.token_hex(32))
    with open(path) as f:
        return f.read().strip().encode()


def bank_hash(cfg, account):
    """Keyed hash of a normalised account number, or None."""
    acc = clean_id(account)
    if not acc:
        return None
    return "hmac-sha256:" + hmac.new(hash_key(cfg), acc.encode(), hashlib.sha256).hexdigest()


def bank_matches(cfg, row, account):
    """Which field of a master row holds the same bank account: 'bank_account', 'bank_account_hash' or None."""
    acc = clean_id(account)
    if not acc or not isinstance(row, dict):
        return None
    if clean_id(row.get("bank_account")) == acc:
        return "bank_account"
    if row.get("bank_account_hash") and hmac.compare_digest(row["bank_account_hash"], bank_hash(cfg, acc)):
        return "bank_account_hash"
    return None


def same_id_field(cfg, row, vendor, field):
    """Name of the master field matching the vendor's `field` (gstin, cin, bank_account), or None."""
    if not vendor.get(field):
        return None
    if field == "bank_account":
        return bank_matches(cfg, row, vendor[field])
    return field if clean_id(row.get(field)) == vendor[field] else None


def replace_bank(cfg, gstin, account, by, note, at):
    """Record a changed bank account on the one row with this GSTIN. Returns (vendor_id, None) or (None, why not).

    The old account's last four digits are kept, so the change can be traced. No account number is stored.
    """
    path = cfg["actions"]["vendor_master_path"]
    rows, meta = load_master(cfg)
    if rows is None:
        return None, meta
    found = [r for r in rows if isinstance(r, dict) and clean_id(r.get("gstin")) == gstin]
    if len(found) != 1:
        return None, f"expected one vendor with this GSTIN in the vendor master, found {len(found)}"
    row = found[0]
    if bank_matches(cfg, row, account):
        return None, f"vendor {row.get('vendor_id')} already has this bank account"
    old = row.get("bank_account_last4") or (clean_id(row.pop("bank_account", None)) or "")[-4:]
    row.pop("bank_account", None)
    row.setdefault("bank_changes", []).append({"previous_last4": old, "by": by, "note": note, "at": at})
    row["bank_account_hash"], row["bank_account_last4"] = bank_hash(cfg, account), account[-4:]
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(rows, f, indent=2, ensure_ascii=False)
    os.replace(tmp, path)
    return row.get("vendor_id"), None


def new_row(cfg, vendor, action_key):
    """The row written at activation: identifiers needed for later checks, no plain bank details."""
    row = {k: vendor.get(k) for k in ("vendor_id", "name", "gstin", "cin")}
    if vendor.get("bank_account"):
        row["bank_account_hash"] = bank_hash(cfg, vendor["bank_account"])
        row["bank_account_last4"] = vendor["bank_account"][-4:]
    row["activated_by_action"] = action_key
    return row
