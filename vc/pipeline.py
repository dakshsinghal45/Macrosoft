"""One vendor job, step by step. The step logic lives in vc/steps/; this file
only runs the steps in order and makes them safe to kill and restart.

Kill-safety rules:
- run_step() records each step before and after it runs. A step already DONE
  in the store returns its saved result and calls nothing again.
- API responses are cached per job (vc/caller.py), so even a step that was
  RUNNING when the process died does not re-bill a lookup when it reruns.
- Actions are never executed here, only proposed (vc/steps/propose.py).

If config.toml changed since a job started (its hash is the policy version),
the decision steps re-run under the new rules, reusing cached responses.
"""
import json
import time

from .caller import BudgetExceeded
from .evidence import EvidenceWriter
from .findings import F, UNKNOWN
from .steps import checks, duplicate, input_check, lookalike, propose, registry, screening, verdict as verdict_step
from .steps.propose import action_key  # noqa: F401  (re-exported for callers that import it from here)

DATA_STEPS = ("gst", "cin")                      # return a registry record, not findings
DECISION_STEPS = ("intake", "duplicate", "checks", "lookalike", "screening", "verdict", "propose")


class Pipeline:
    def __init__(self, store, cfg, kyb, crust, log=print):
        self.s, self.cfg, self.kyb, self.crust, self.log = store, cfg, kyb, crust, log
        self.ev = EvidenceWriter(store, cfg)

    # ---------- step runner ----------

    def run_step(self, job_id, name, fn):
        """Run one step at most once per job. A DONE step is replayed from the store."""
        row = self.s.step(job_id, name)
        if row and row["status"] == "DONE":
            self.log(f"[{job_id}] {name}: already done, skipped")
            return json.loads(row["result"])

        self.s.start_step(job_id, name)
        t0 = time.time()
        try:
            result = fn()
        except BudgetExceeded as e:
            # Over the time or cost limit: this step cannot verify anything more.
            if name in DATA_STEPS:
                result = {"exists": None, "reason": f"stopped: {e}", "fields": {}}
            else:
                result = [F(name, UNKNOWN, f"stopped before completion: {e}")]
        self.s.finish_step(job_id, name, result)
        self.log(f"[{job_id}] {name}: done in {time.time() - t0:.1f}s, cost so far Rs {self.s.job_cost(job_id):.2f}")
        return result

    # ---------- the job ----------

    def run_job(self, job_id):
        job = self.s.job(job_id)

        # Already decided: return the saved verdict.
        if job["status"] in ("CLOSED", "AWAITING_APPROVAL", "NEEDS_REVIEW"):
            saved = self.s.step(job_id, "verdict")
            return json.loads(saved["result"]) if saved else None

        if job["policy_version"] != self.cfg["_policy_version"]:
            self.log(f"[{job_id}] policy changed since this job started; re-running decision steps")
            self.s.reset_steps(job_id, DECISION_STEPS, reason="policy changed")
            self.s.set_job(job_id, policy_version=self.cfg["_policy_version"])

        # Time limit counts active work only: time already spent in DONE steps carries over a restart.
        active_before = sum((r["ended_at"] or 0) - (r["started_at"] or 0)
                            for r in self.s.steps(job_id) if r["status"] == "DONE")
        self.s.set_job(job_id, status="RUNNING", started_at=job["started_at"] or time.time(),
                       run_started_at=time.time(), active_before=active_before)

        req = json.loads(job["request"])
        v = req["vendor"]
        findings, ctx = [], {}

        findings += self.run_step(job_id, "intake", lambda: self.intake(job_id, v, req["input_problems"]))
        findings += self.run_step(job_id, "duplicate", lambda: self.duplicate(job_id, req))
        ctx["gst"] = self.run_step(job_id, "gst", lambda: self.gst(job_id, v))
        ctx["cin"] = self.run_step(job_id, "cin", lambda: self.cin(job_id, v))
        findings += self.run_step(job_id, "checks", lambda: self.checks(job_id, v, ctx))
        findings += self.run_step(job_id, "lookalike", lambda: self.lookalike(job_id, v, ctx))
        findings += self.run_step(job_id, "screening", lambda: self.screening(job_id, v, ctx))
        result = self.run_step(job_id, "verdict", lambda: self.verdict(findings))
        proposal = self.run_step(job_id, "propose", lambda: self.propose(job_id, v, result))

        if proposal.get("proposed"):
            status = "AWAITING_APPROVAL"                 # actions wait for a reviewer
        elif result["verdict"] in ("HOLD", "CANNOT_VERIFY"):
            status = "NEEDS_REVIEW"                      # a person must look
        else:
            status = "CLOSED"
        self.s.set_job(job_id, verdict=result["verdict"], status=status,
                       closed_at=time.time() if status == "CLOSED" else None)
        return result

    def recheck(self, job_id):
        """Re-decide a HELD / CANNOT_VERIFY job after missing data became available (for example the
        vendor master was loaded, or a registry came back). Decision steps re-run on this job's cached
        responses, so an answer we already hold is never billed again. A registry lookup that gave no
        answer (outage, bad key) is queried again, and billed if it succeeds.
        Jobs with proposed actions are not re-opened."""
        job = self.s.job(job_id)
        if not job:
            raise ValueError(f"no job {job_id}")
        if job["status"] != "NEEDS_REVIEW":
            raise ValueError(f"job {job_id} is {job['status']}; only NEEDS_REVIEW jobs (held or cannot verify) are re-checked")
        before = job["verdict"]
        self.log(f"[{job_id}] re-check requested (was {before}); re-running decision steps from cached responses")
        self.s.reset_steps(job_id, DECISION_STEPS, reason=f"re-check (was {before})")
        for name in DATA_STEPS:
            row = self.s.step(job_id, name)
            saved = json.loads(row["result"]) if row and row["result"] else {}
            if saved.get("exists") is None and not saved.get("skipped"):
                self.s.reset_steps(job_id, (name,), reason="registry gave no answer; asking again")
                self.s.supersede_responses(job_id, "kyb.gstin" if name == "gst" else "kyb.cin")
        self.s.set_job(job_id, status="RUNNING", verdict=None)
        return before, self.run_job(job_id)

    # ---------- steps (thin wrappers over vc/steps/, kept as methods so tests can replace them) ----------

    def intake(self, job_id, v, problems):
        return input_check.run(self, job_id, v, problems)

    def duplicate(self, job_id, req):
        return duplicate.run(self, job_id, req)

    def gst(self, job_id, v):
        return registry.gst(self, job_id, v)

    def cin(self, job_id, v):
        return registry.cin(self, job_id, v)

    def checks(self, job_id, v, ctx):
        return checks.run(self, job_id, v, ctx)

    def lookalike(self, job_id, v, ctx):
        return lookalike.run(self, job_id, v, ctx)

    def screening(self, job_id, v, ctx):
        return screening.run(self, job_id, v, ctx)

    def verdict(self, findings):
        return verdict_step.run(self, findings)

    def propose(self, job_id, v, verdict):
        return propose.run(self, job_id, v, verdict)
