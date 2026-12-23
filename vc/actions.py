"""Irreversible actions: approval queue and executor.

Exactly-once rests on four rules:
1. Action keys are unique in the store. Onboarding keys are vendor-level, so
   two jobs for the same vendor cannot both activate it.
2. A reviewer approves a specific payload hash. If the payload changes after
   approval, execution is refused.
3. Work is claimed atomically with an owner and a lease. An EXECUTING action is
   resumed only after its lease expires, so two workers never run it together.
4. Each executor checks its own target before acting (outbox file exists,
   vendor already active), so an action killed mid-way is safe to resume.

Dependencies: the onboarding email waits until activation is DONE; if
activation is rejected or fails, the email is BLOCKED.

Agents never contact real people: emails go to an outbox folder a teammate reads.
"""
import json
import os
import socket
import time
from contextlib import contextmanager

try:
    import fcntl
except ImportError:                 # Windows
    fcntl = None
    import msvcrt

from . import payout, vendor_master
from .privacy import mask_obj
from .store import hash_obj

TERMINAL = ("DONE", "REJECTED", "FAILED", "BLOCKED")
MIN_HASH_CHARS = 4                  # the console asks for four; fewer could be guessed


def refresh_job_status(store, cfg, job_id):
    acts = store.actions(job_id=job_id)
    job = store.job(job_id)
    if acts and all(a["status"] in TERMINAL for a in acts) and job["status"] != "CLOSED":
        store.set_job(job_id, status="CLOSED", closed_at=time.time())
        purge = bool(cfg["privacy"].get("purge_raw_after_close"))
        store.redact_job(job_id, cfg["privacy"]["mask_fields"], drop_responses=purge)
        if purge:
            purge_raw(cfg, job_id)


def block_dependents(store, key, why):
    """Anything still waiting on an action that can no longer succeed will never run."""
    for d in store.conn.execute("""SELECT action_key FROM actions WHERE depends_on=?
                                   AND status IN ('PENDING', 'APPROVED')""", (key,)).fetchall():
        store.finish_action(d["action_key"], "BLOCKED", {"reason": f"depends on {why} action {key}"})


def purge_raw(cfg, job_id):
    d = cfg["paths"]["raw_dir"]
    n = 0
    for f in os.listdir(d) if os.path.isdir(d) else []:
        if f.startswith(job_id + "-"):
            os.remove(os.path.join(d, f)); n += 1
    return n


def decide(store, cfg, key, approve, reviewer, hash_prefix):
    """Approve or reject one action. The reviewer must be listed and must quote the payload hash they saw."""
    a = store.action(key)
    if not a:
        return f"no action {key}"
    if reviewer.lower() not in [r.lower() for r in cfg["actions"]["reviewers"]]:
        return f"'{reviewer}' is not an authorised reviewer"
    if len(hash_prefix or "") < MIN_HASH_CHARS or not a["payload_hash"].startswith(hash_prefix):
        return "payload hash does not match what was shown; run 'pending' again and quote the current hash"
    if not store.decide_action(key, approve, reviewer, a["payload_hash"]):
        return f"action is {a['status']}, not PENDING"
    if not approve:
        block_dependents(store, key, "rejected")
    refresh_job_status(store, cfg, a["job_id"])
    return f"{key}: {'APPROVED' if approve else 'REJECTED'} by {reviewer}"


@contextmanager
def file_lock(path):
    with open(path + ".lock", "w") as lf:
        if fcntl:
            fcntl.flock(lf, fcntl.LOCK_EX)
        else:
            msvcrt.locking(lf.fileno(), msvcrt.LK_LOCK, 1)
        try:
            yield
        finally:
            if fcntl:
                fcntl.flock(lf, fcntl.LOCK_UN)
            else:
                lf.seek(0)
                msvcrt.locking(lf.fileno(), msvcrt.LK_UNLCK, 1)


class Executor:
    """Runs APPROVED actions. Each action type has a method named after it, in lower case."""

    def __init__(self, store, cfg, log=print, owner=None, http=None):
        self.s, self.cfg, self.log = store, cfg, log
        self.owner = owner or f"{socket.gethostname()}-{os.getpid()}"
        self.http = http                      # payout HTTP session; tests pass a fake
        os.makedirs(cfg["actions"]["outbox_dir"], exist_ok=True)

    def add_payout_account(self, key, p):
        """Add the vendor's bank account for payouts (test mode only). See vc/payout.py."""
        try:
            return "DONE", payout.add_payout_account(self.cfg, key, p, self.http)
        except payout.PayoutError as e:
            return "FAILED", {"reason": str(e)}

    def run_pending(self):
        done = []
        lease = self.cfg["actions"]["lease_seconds"]
        for a in self.s.actions("APPROVED") + self.s.actions("EXECUTING"):
            key = a["action_key"]
            if a["depends_on"]:
                dep = self.s.action(a["depends_on"])
                if dep and dep["status"] in ("REJECTED", "FAILED", "BLOCKED"):
                    self.s.finish_action(key, "BLOCKED", {"reason": f"dependency {dep['action_type']} is {dep['status']}"})
                    refresh_job_status(self.s, self.cfg, a["job_id"]); continue
                if not dep or dep["status"] != "DONE":
                    continue                                    # wait for the dependency
            if not self.s.claim_action(key, self.owner, lease):
                continue                                        # someone else holds a live lease
            a = self.s.action(key)
            if a["approved_hash"] != hash_obj(json.loads(a["payload"])):
                self.s.finish_action(key, "FAILED", {"reason": "payload changed after approval; re-approval needed"})
                block_dependents(self.s, key, "failed")
                refresh_job_status(self.s, self.cfg, a["job_id"]); continue
            try:
                status, result = getattr(self, a["action_type"].lower())(key, json.loads(a["payload"]))
            except Exception as e:                              # never leave an action half-reported
                status, result = "FAILED", {"reason": f"{type(e).__name__}: {e}"}
            self.s.finish_action(key, status, result)
            if status == "FAILED":
                block_dependents(self.s, key, "failed")
            self.log(f"action {a['action_type']} {key}: {status} {result}")
            done.append(key)
            refresh_job_status(self.s, self.cfg, a["job_id"])
        return done

    def _write_outbox(self, key, msg):
        path = os.path.join(self.cfg["actions"]["outbox_dir"], f"{key}.json")
        if os.path.exists(path):
            return "DONE", {"status": "already_sent", "outbox": path}
        tmp = path + ".tmp"
        with open(tmp, "w") as f:
            json.dump(msg, f, indent=2)
        os.replace(tmp, path)                                    # atomic
        return "DONE", {"status": "sent_to_outbox", "outbox": path}

    def send_onboarding_email(self, key, p):
        return self._write_outbox(key, {"type": "onboarding", **p})

    def send_rejection_email(self, key, p):
        return self._write_outbox(key, {"type": "rejection", **p})

    def activate_vendor(self, key, p):
        path = self.cfg["actions"]["vendor_master_path"]
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        with file_lock(path):                                    # one writer at a time
            master = json.load(open(path)) if os.path.exists(path) else []
            v = p["vendor"]
            if any(m.get("activated_by_action") == key for m in master):
                return "DONE", {"status": "already_active"}
            for m in master:                                     # recheck: another job may have activated it meanwhile
                for f in ("gstin", "cin", "bank_account"):
                    if vendor_master.same_id_field(self.cfg, m, v, f):
                        return "FAILED", {"reason": f"duplicate found at activation: {m.get('vendor_id')} has the same {f}"}
            master.append(vendor_master.new_row(self.cfg, v, key))   # no plain bank account, IFSC or PAN
            tmp = path + ".tmp"
            with open(tmp, "w") as f:
                json.dump(master, f, indent=2)
            os.replace(tmp, path)
        return "DONE", {"status": "activated"}


def pending_view(store, cfg):
    rows = []
    for a in store.actions("PENDING"):
        p = mask_obj(json.loads(a["payload"]), cfg["privacy"]["mask_fields"])
        rows.append(f"{a['action_key']}  hash {a['payload_hash'][:8]}  {a['action_type']:22}  job {a['job_id']}"
                    + (f"  after {a['depends_on'][:8]}" if a["depends_on"] else "") + f"\n    {json.dumps(p)[:300]}")
    return rows
