"""Closing jobs that a person has reviewed, and a retention limit for ones nobody closes.

Why: personal data is redacted when a job closes (vc/actions.py refresh_job_status).
A CLEARED or REJECTED job closes when its actions finish, but a HELD_FOR_REVIEW or
CANNOT_VERIFY job proposes no action, so without this it would keep the unmasked
request and the raw registry responses forever.

    python3 main.py close <job_id> --by NAME --note "checked with the vendor; not onboarding"
    python3 main.py purge          # close review jobs older than [privacy].retention_days

Closing never changes the verdict. It records who closed it, when and why (a
"review" step shown in the report), then redacts the request and deletes the
raw responses.
"""
import time

from .actions import purge_raw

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


def purge_stale(store, cfg, now=None):
    """Close review jobs older than [privacy].retention_days. Returns the messages."""
    days = cfg["privacy"].get("retention_days", 30)
    cutoff = (now or time.time()) - days * 86400
    out = []
    for j in store.jobs(REVIEWABLE):
        if (j["started_at"] or 0) < cutoff:
            out.append(close_job(store, cfg, j["job_id"], RETENTION_ACTOR,
                                 f"not closed by a reviewer within {days} days; personal data removed under the retention policy",
                                 by_policy=True))
    return out
