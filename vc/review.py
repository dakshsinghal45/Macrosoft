"""Closing jobs that a person has reviewed, and a retention limit for ones nobody closes.

Why: personal data is redacted when a job closes (vc/actions.py refresh_job_status).
A CLEARED or REJECTED job closes when its actions finish, but a HELD_FOR_REVIEW or
CANNOT_VERIFY job proposes no action, so without this it would keep the unmasked
request and the raw registry responses forever.

    python3 main.py close <job_id> --by NAME --note "checked with the vendor; not onboarding"
    python3 main.py accept-bank-change <job_id> --by NAME --note "confirmed on the phone number we already had"
    python3 main.py purge          # close jobs nobody decided within [privacy].retention_days

Closing never changes the verdict. It records who closed it, when and why (a
"review" step shown in the report), then redacts the request and deletes the
raw responses.
"""
import json
import time
from datetime import datetime, timezone

from . import vendor_master
from .actions import block_dependents, file_lock, purge_raw, refresh_job_status

REVIEWABLE = ("NEEDS_REVIEW",)          # decided, nothing to execute, waiting for a person
RETENTION_ACTOR = "retention-policy"


def close_job(store, cfg, job_id, closed_by, note, by_policy=False):
    """Close one reviewed job. Returns a message; changes nothing if refused."""
    job = store.job(job_id)
    if not job:
        return f"no job {job_id}"
    if not by_policy and closed_by.lower() not in [r.lower() for r in cfg["actions"]["reviewers"]]:
        return f"'{closed_by}' is not an authorised reviewer"
    if job["status"] not in REVIEWABLE:
        return (f"job {job_id} is {job['status']}; only {', '.join(REVIEWABLE)} jobs are closed by review "
                "(jobs with actions close when their actions finish)")
    if not note or not note.strip():
        return "a note is required: say what was reviewed and decided"

    store.start_step(job_id, "review")
    store.finish_step(job_id, "review", {"closed_by": closed_by, "note": note.strip(),
                                         "verdict": job["verdict"], "at": time.time()})
    store.set_job(job_id, status="CLOSED", closed_at=time.time())
    purge = bool(cfg["privacy"].get("purge_raw_after_close"))
    store.redact_job(job_id, cfg["privacy"]["mask_fields"], drop_responses=purge)
    purged = purge_raw(cfg, job_id) if purge else 0
    return f"{job_id}: CLOSED by {closed_by} (verdict {job['verdict']} unchanged); request redacted, {purged} raw file(s) deleted"


def accept_bank_change(store, cfg, job_id, by, note):
    """Save a known vendor's new bank account in the vendor master, then close the job. Returns (ok, message).

    Only for a job held because the account changed. The note must say how the change was confirmed. If the
    name on the cheque did not match either, that is written into the closing note, so nobody can miss it later.
    """
    job = store.job(job_id)
    if not job:
        return False, f"no job {job_id}"
    if by.lower() not in [r.lower() for r in cfg["actions"]["reviewers"]]:
        return False, f"'{by}' is not an authorised reviewer"
    if not note or not note.strip():
        return False, "a note is required: say how the change was confirmed"
    if job["status"] not in REVIEWABLE:
        return False, f"job {job_id} is {job['status']}, not waiting for review"
    step = store.step(job_id, "duplicate")
    findings = json.loads(step["result"]) if step and step["result"] else []
    if not any(f["check"] == "bank_change" for f in findings):
        return False, f"job {job_id} was not held for a changed bank account"
    v = json.loads(job["request"])["vendor"]
    checks = store.step(job_id, "checks")
    name = next((f for f in json.loads(checks["result"] if checks and checks["result"] else "[]")
                 if f["check"] == "bank_name" and f["outcome"] != "PASS"), None)
    warning = f" WARNING, accepted although {name['reason']}." if name else ""
    with file_lock(cfg["actions"]["vendor_master_path"]):
        vendor_id, why = vendor_master.replace_bank(cfg, v["gstin"], v["bank_account"], by, note.strip(),
                                                    datetime.now(timezone.utc).isoformat(timespec="seconds"))
    if not vendor_id:
        return False, why
    msg = close_job(store, cfg, job_id, by, f"new bank account accepted for {vendor_id}: {note.strip()}{warning}")
    return True, f"{vendor_id}: bank account updated, now ending {v['bank_account'][-4:]}.{warning} {msg}"


def purge_stale(store, cfg, now=None):
    """Close jobs nobody decided within [privacy].retention_days. Returns the messages.

    A job waiting for approval is closed by rejecting its actions. One with an approved or running action is
    left alone: someone did decide, and the action still has to finish.
    """
    days = cfg["privacy"].get("retention_days", 30)
    cutoff = (now or time.time()) - days * 86400
    out = []
    for j in store.jobs(REVIEWABLE):
        if (j["started_at"] or 0) < cutoff:
            out.append(close_job(store, cfg, j["job_id"], RETENTION_ACTOR,
                                 f"not closed by a reviewer within {days} days; personal data removed under the retention policy",
                                 by_policy=True))
    for j in store.jobs(("AWAITING_APPROVAL",)):
        acts = store.actions(job_id=j["job_id"])
        if (j["started_at"] or 0) >= cutoff or any(a["status"] in ("APPROVED", "EXECUTING") for a in acts):
            continue
        for a in acts:
            if a["status"] == "PENDING" and store.decide_action(a["action_key"], False, RETENTION_ACTOR, a["payload_hash"]):
                block_dependents(store, a["action_key"], "rejected")
        refresh_job_status(store, cfg, j["job_id"])
        out.append(f"{j['job_id']}: CLOSED by {RETENTION_ACTOR}; not approved within {days} days, nothing was activated "
                   "after that, request redacted")
    return out
