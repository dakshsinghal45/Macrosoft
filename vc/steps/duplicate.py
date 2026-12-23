"""Step 2: has this vendor already been onboarded or submitted?

A duplicate is the same GSTIN, CIN or bank account as:
  - a row in the vendor master, or
  - another job (a different submission) in the store.
Any hit is HOLD: a person decides, the agent never onboards twice.

A known vendor (same GSTIN) sent with a different bank account also gets its own
"bank_change" HOLD, because changed bank details are a common payment fraud.

Not a duplicate:
  - the same PAN with a different GSTIN: that is a branch (another state
    registration of the same business). It is reported as a note.
  - an earlier version of the same submission (same request_id and vendor_id):
    the new version supersedes it.

A missing vendor master is UNKNOWN (config: actions.require_vendor_master),
never a clean "no duplicates".
"""
import json

from .. import match
from ..caller import now_iso
from ..findings import F, HOLD, NA, PASS, UNKNOWN
from ..vendor_master import load_master, same_id_field, sample_note

MASTER_ID_FIELDS = ("gstin", "cin", "bank_account")     # compared against the vendor master
JOB_ID_FIELDS = ("gstin", "bank_account")                # compared against other jobs


def vendor_pan(v):
    """The vendor's PAN: submitted, or else the PAN embedded in a 15-character GSTIN."""
    if v.get("pan"):
        return v["pan"]
    if v.get("gstin") and len(v["gstin"]) == 15:
        return match.pan_from_gstin(v["gstin"])
    return None


def run(p, job_id, req):
    v = req["vendor"]
    master, meta = load_master(p.cfg)
    if master is None:
        if p.cfg["actions"].get("require_vendor_master", True):
            return [F("duplicate", UNKNOWN, f"duplicate check not possible: {meta}")]
        master, meta = [], {"path": "none", "mtime": now_iso()}

    hits = []    # (reason, [evidence ids])
    notes = []   # informational, never change the verdict
    changed = []  # known vendors whose bank account differs from the one on record

    # --- against the vendor master ---
    vpan = vendor_pan(v)
    for i, m in enumerate(master):
        if not isinstance(m, dict):
            continue
        mid = m.get("vendor_id")
        for field in MASTER_ID_FIELDS:
            # bank accounts may be stored as a keyed hash; same_id_field says which master field matched
            master_field = same_id_field(p.cfg, m, v, field)
            if master_field:
                hits.append((f"vendor master {mid} has the same {field}",
                             [p.ev.from_request(job_id, f"request.{field}", v[field], field),
                              p.ev.from_master(job_id, f"master.{master_field}", m.get(master_field),
                                               meta, i, master_field, mid)]))
        if v.get("bank_account") and same_id_field(p.cfg, m, v, "gstin") and not same_id_field(p.cfg, m, v, "bank_account"):
            known = next((k for k in ("bank_account_last4", "bank_account") if m.get(k)), None)
            if known:
                last4 = str(m[known]).strip()[-4:]
                changed.append(F("bank_change", HOLD, f"vendor master {mid} has a different bank account on record (ending "
                                 f"{last4}); confirm the change with the vendor on a known phone number before paying"
                                 + sample_note(meta),
                                 [p.ev.from_request(job_id, "request.bank_account", v["bank_account"], "bank_account"),
                                  p.ev.from_master(job_id, "master.bank_account_last4", last4, meta, i, known, mid)]))
        # Same PAN, different GSTIN -> related registration (branch), not a duplicate.
        m_gstin, m_pan = match.clean_id(m.get("gstin")), match.clean_id(m.get("pan"))
        m_gstin_pan = match.pan_from_gstin(m_gstin) if m_gstin and len(m_gstin) == 15 else None
        if vpan and (m_pan == vpan or m_gstin_pan == vpan) and m_gstin != v.get("gstin"):
            notes.append(f"vendor master {mid} is a related registration of the same PAN (different GSTIN)")

    # --- against other jobs in the store ---
    for row in p.s.conn.execute("SELECT job_id, request FROM jobs WHERE job_id!=?", (job_id,)):
        other = json.loads(row["request"])
        ov = other["vendor"]
        # Only a shared request_id AND vendor_id mark a new version. Two rows that both lack them are not the same.
        same_submission = (bool(req.get("request_id")) and bool(v.get("vendor_id"))
                           and other.get("request_id") == req["request_id"] and ov.get("vendor_id") == v["vendor_id"])
        if same_submission:
            notes.append(f"supersedes earlier version {row['job_id']} of this submission")
            continue
        for field in JOB_ID_FIELDS:
            if v.get(field) and ov.get(field) == v[field]:
                hits.append((f"job {row['job_id']} also submitted the same {field}",
                             [p.ev.from_request(job_id, f"request.{field}", v[field], field)]))

    out = []
    if hits:
        out.append(F("duplicate", HOLD, "; ".join(h[0] for h in hits) + sample_note(meta), [e for h in hits for e in h[1]]))
    else:
        out.append(F("duplicate", PASS, f"no duplicate GSTIN, CIN or bank account in vendor master "
                     f"({len(master)} rows, snapshot {meta['mtime']}) or other jobs" + sample_note(meta)))
    out += changed
    if notes:
        out.append(F("duplicate_note", NA, "; ".join(notes)))
    return out
