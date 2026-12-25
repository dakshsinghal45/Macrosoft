"""Every external call goes through Caller.call().

- Budget (time and cost) is checked before EVERY attempt, and each attempt's
  timeout and backoff are capped by the time left in the job.
- A response is cached per job together with its ledger entry in one
  transaction. A kill after a response arrives never re-bills the lookup.
- HTTP errors are typed, never handed to parsers as if they were data:
  401/403 -> AuthError, 402 -> CreditsError, 404 -> NotFound (a definitive
  answer), 429/5xx/timeouts -> retried, then CallFailed.
- Timeouts may have been billed by the provider; with costs.bill_timeouts the
  ledger records them at full cost so the cost limit is never understated.
- Write-ahead: each attempt is logged IN_FLIGHT at full cost before it is sent and
  settled afterwards, so a kill mid-call leaves a conservative row, never a gap.
"""
import hashlib
import json
import os
import time
from datetime import datetime, timezone

import requests


class BudgetExceeded(Exception):
    pass


class CallFailed(Exception):
    pass


class AuthError(CallFailed):
    pass


class CreditsError(CallFailed):
    pass


class NotFound(Exception):
    """The provider answered definitively that the record does not exist."""

    def __init__(self, msg, resp):
        super().__init__(msg)
        self.resp = resp


def now_iso():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Resp:
    def __init__(self, body, raw_ref, retrieved_at, source, http_status, cached=False):
        self.body, self.raw_ref, self.retrieved_at = body, raw_ref, retrieved_at
        self.source, self.http_status, self.cached = source, http_status, cached
        self.live = True              # an adapter sets False when the provider may have served its own stored copy


class Caller:
    def __init__(self, store, cfg, session=None, sleep=time.sleep, clock=time.time):
        self.store, self.cfg = store, cfg
        self.http = session or requests.Session()
        self.sleep, self.clock = sleep, clock
        os.makedirs(cfg["paths"]["raw_dir"], exist_ok=True)

    def remaining(self, job_id, next_cost):
        lim = self.cfg["limits"]
        job = self.store.job(job_id)
        # Time limit counts active work only: earlier runs plus this run. Downtime after a kill is excluded.
        elapsed = (job["active_before"] or 0) + (self.clock() - (job["run_started_at"] or self.clock()))
        left = lim["max_seconds_per_job"] - elapsed
        if left <= 0:
            raise BudgetExceeded(f"time limit {lim['max_seconds_per_job']}s reached")
        spent = self.store.job_cost(job_id)
        if spent + next_cost > lim["max_cost_inr_per_job"]:
            raise BudgetExceeded(f"cost limit Rs {lim['max_cost_inr_per_job']} would be exceeded "
                                 f"(spent Rs {spent:.2f}, next call Rs {next_cost:.2f})")
        return left

    def save_raw(self, job_id, call_name, body):
        blob = json.dumps(body, sort_keys=True, ensure_ascii=False).encode()
        ref = f"{job_id}-{call_name}-{hashlib.sha256(blob).hexdigest()[:12]}.json"
        path = os.path.join(self.cfg["paths"]["raw_dir"], ref)
        if not os.path.exists(path):
            tmp = path + ".tmp"
            with open(tmp, "wb") as f:
                f.write(blob)
            os.replace(tmp, path)
        return ref

    def call(self, job_id, call_name, cost_inr, method, url, headers=None, json_body=None, timeout=None):
        """timeout: this source's per-attempt limit in seconds (default limits.call_timeout_seconds)."""
        call_key = hashlib.sha256(f"{call_name}|{url}|{json.dumps(json_body, sort_keys=True)}".encode()).hexdigest()
        hit = self.store.cached_response(job_id, call_key)
        if hit:
            self.store.log_cost(job_id, call_name, "CACHED", 0.0, 0)
            return self._finish(Resp(json.loads(hit["body"]), hit["raw_ref"], hit["retrieved_at"], url,
                                     hit["http_status"], cached=True), call_name)
        lim = self.cfg["limits"]
        timeout_limit = timeout or lim["call_timeout_seconds"]
        last_err = None
        for attempt in range(lim["max_retries"] + 1):
            left = self.remaining(job_id, cost_inr)                 # checked before every attempt
            timeout = max(1.0, min(timeout_limit, left))
            t0 = self.clock()
            # Write-ahead: the attempt is in the ledger at full cost BEFORE it is sent. If the process is
            # killed while the call is in flight, the row stays IN_FLIGHT, so a call the provider may have
            # billed is never missing from the ledger. Every outcome below settles this same row.
            entry = self.store.log_cost(job_id, call_name, "IN_FLIGHT", cost_inr, 0)
            try:
                r = self.http.request(method, url, headers=headers, json=json_body, timeout=timeout)
                ms = int((self.clock() - t0) * 1000)
                try:
                    body = r.json()
                except ValueError:
                    body = None
                if r.status_code == 429 or r.status_code >= 500 or body is None:
                    raise CallFailed(f"{call_name}: HTTP {r.status_code}"
                                     + ("" if body is not None else " with a non-JSON body"))
                billed = cost_inr if r.status_code < 400 else 0.0
                ref = self.save_raw(job_id, call_name, body)
                at = now_iso()
                if r.status_code in (401, 402, 403):
                    # A bad key or no credits says nothing about the vendor. Caching it would replay the
                    # failure forever, even after the key is fixed.
                    self.store.settle_cost(entry, f"HTTP_{r.status_code}", 0.0, ms)
                    return self._finish(Resp(body, ref, at, url, r.status_code), call_name)
                self.store.record_response(job_id, call_key, call_name, body, r.status_code, ref, at, billed, ms,
                                           "OK" if r.status_code < 400 else f"HTTP_{r.status_code}", entry_id=entry)
                return self._finish(Resp(body, ref, at, url, r.status_code), call_name)
            except requests.Timeout as e:
                last_err = e
                cost = cost_inr if self.cfg["costs"].get("bill_timeouts") else 0.0
                self.store.settle_cost(entry, "ERROR_MAYBE_BILLED", cost, int((self.clock() - t0) * 1000))
            except (requests.RequestException, CallFailed) as e:
                last_err = e
                self.store.settle_cost(entry, "ERROR", 0.0, int((self.clock() - t0) * 1000))
            if attempt < lim["max_retries"]:
                left = self.remaining(job_id, cost_inr)
                self.sleep(min(lim["retry_backoff_seconds"] * (attempt + 1), max(0.0, left - 1)))
        raise CallFailed(f"{call_name} failed after {lim['max_retries'] + 1} attempts: "
                         f"{type(last_err).__name__}: {str(last_err)[:120]}")

    @staticmethod
    def _finish(resp, call_name):
        s = resp.http_status
        if s in (401, 403):
            raise AuthError(f"{call_name}: credentials rejected (HTTP {s})")
        if s == 402:
            raise CreditsError(f"{call_name}: out of credits (HTTP 402)")
        if s == 404:
            raise NotFound(f"{call_name}: record not found (HTTP 404)", resp)
        if s >= 400:
            raise CallFailed(f"{call_name}: HTTP {s}: {str(resp.body)[:120]}")
        return resp
