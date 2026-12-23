"""Reviewer console: a local web server over the same store the CLI uses.

    python3 main.py serve            # http://127.0.0.1:8765  (landing page)  and  /console

Nothing here decides anything. Every number and verdict comes from the SQLite store,
the cost ledger and the run log, through the same code the CLI uses:
    report.build()       sourced report per job (personal identifiers masked)
    actions.decide()     approval: authorised reviewer + payload hash, exactly as `approve`
    actions.Executor     exactly-once execution, exactly as `execute`
    review.close_job()   close a reviewed job (redacts personal data)
New runs and resumes start `main.py run` / `main.py resume` as real subprocesses, so a
kill from the console is a real kill and recovery is the real `resume`.

Binds to 127.0.0.1 only: there is no login. Reviewer identity is a name checked against
config.toml [actions].reviewers, the same as the CLI.
"""
import base64
import binascii
import json
import mimetypes
import os
import re
import shutil
import subprocess
import sys
import time
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlparse

from . import costs, documents, intake, io_formats, report, review
from .actions import Executor, decide
from .privacy import mask_obj
from .runlog import make_logger
from .store import Store

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WEB_DIR = os.path.join(ROOT, "web")
STEP_ORDER = ["intake", "duplicate", "gst", "cin", "checks", "lookalike", "screening", "verdict", "propose"]
LOG_LINE = re.compile(r"^(\S+) pid=(\d+) (.*)$")
GAP_SECONDS = 1.5          # a pause longer than this between spans is downtime (a kill), drawn compressed


# ---------- reading the run log ----------

def read_log(cfg, tail=None):
    """[(unix_ts, pid, text)] from data/logs/run.log."""
    path = cfg["paths"].get("log_file", "data/logs/run.log")
    if not os.path.exists(path):
        return []
    with open(path, encoding="utf-8", errors="replace") as f:
        lines = f.read().splitlines()
    out = []
    for line in lines[-tail:] if tail else lines:
        m = LOG_LINE.match(line)
        if not m:
            continue
        try:
            ts = datetime.strptime(m.group(1), "%Y-%m-%dT%H:%M:%S%z").timestamp()
        except ValueError:
            continue
        out.append((ts, int(m.group(2)), m.group(3)))
    return out


def job_events(log, job_id):
    """Kill and resume events for one job, from the run log."""
    tag = f"[{job_id}]"
    events = []
    skipped = {}
    rechecks = set()
    for ts, pid, text in log:
        if tag not in text:
            continue
        if "interrupted" in text:
            events.append({"type": "killed", "at": ts, "pid": pid})
        elif "re-check requested" in text:
            rechecks.add(pid)
            skipped.setdefault(pid, {"type": "rechecked", "at": ts, "pid": pid, "skipped": 0})
        elif "already done, skipped" in text:
            skipped.setdefault(pid, {"type": "rechecked" if pid in rechecks else "resumed", "at": ts, "pid": pid,
                                     "skipped": 0})["skipped"] += 1
    return sorted(events + list(skipped.values()), key=lambda e: e["at"])


# ---------- shaping store data for the UI ----------

def verdict_code(job):
    return job["verdict"] or ("OPEN" if job["status"] in ("NEW", "RUNNING") else None)


def deciding_reason(rep):
    v = rep.get("verdict") or {}
    for key in ("reasons", "review", "missing"):
        if v.get(key):
            return v[key][0]
    if v.get("verdict") == "CLEARED":
        screened = [f for f in rep["findings"] if f["check"] == "screening" and f["outcome"] == "PASS"]
        return "All required checks passed" + (f"; {len(screened)} people screened in news sources." if screened else ".")
    return "Not decided yet." if not v else ""


def job_row(rep, job):
    v = rep["vendor"]
    return {
        "job_id": rep["job_id"], "batch_id": rep["batch_id"], "row_index": rep["row_index"],
        "vendor_id": v.get("vendor_id"), "name": v.get("name"), "gstin": v.get("gstin"), "cin": v.get("cin"),
        "verdict": verdict_code(job), "label": (rep.get("verdict") or {}).get("label") or verdict_code(job),
        "status": rep["status"], "reason": deciding_reason(rep),
        "checks": [{"check": f["check"], "outcome": f["outcome"]} for f in rep["findings"]],
        "cost": rep["cost_inr"],
    }


def rebilled(store, job_id):
    """Billed lookups beyond one per distinct call: should always be 0 after a kill."""
    billed = store.conn.execute("SELECT COUNT(*) FROM cost_ledger WHERE job_id=? AND status='OK' AND cost_inr>0",
                                (job_id,)).fetchone()[0]
    # one cached response per distinct call; a call is billed when its HTTP status is below 400 (vc/caller.py)
    distinct = store.conn.execute("SELECT COUNT(*) FROM responses WHERE job_id=? AND http_status<400", (job_id,)).fetchone()[0]
    return max(0, billed - distinct)


def build_trace(store, cfg, job_id, log):
    """Spans for each step on an active-time axis: downtime between runs is compressed to a marker."""
    steps = {r["step"]: dict(r) for r in store.steps(job_id)}
    ledger = [dict(r) for r in store.ledger(job_id)]
    raw = []
    for name in STEP_ORDER + [s for s in steps if s not in STEP_ORDER]:
        r = steps.get(name)
        if not r or not r["started_at"]:
            continue
        start, end = r["started_at"], r["ended_at"] or r["started_at"]
        raw.append({"kind": "span", "step": name, "start": start, "end": end, "status": r["status"],
                    "attempts": r["attempts"], "ledger": [], "result": _summarise_result(r["result"])})
    # Earlier runs of steps that a re-check or policy change re-ran: shown as superseded, never dropped.
    for h in store.step_history(job_id):
        if not h["started_at"]:
            continue
        raw.append({"kind": "span", "step": h["step"], "start": h["started_at"], "end": h["ended_at"] or h["started_at"],
                    "status": h["status"], "attempts": h["attempts"], "ledger": [], "superseded": h["reason"] or "re-run",
                    "result": _summarise_result(h["result"])})
    # Each ledger row belongs to exactly one step: the earliest-starting step whose window holds it
    # (back-to-back steps share a boundary instant, so a looser rule would count a call twice).
    spans = sorted([s for s in raw if s["kind"] == "span"], key=lambda s: s["start"])
    orphans = []
    for row in ledger:
        owner = next((s for s in spans if s["start"] - 0.01 <= row["at"] <= s["end"] + 0.01), None)
        (owner["ledger"] if owner is not None else orphans).append(row)
    for s in spans:
        s["cost"] = round(sum(x["cost_inr"] for x in s["ledger"]), 2)
    if orphans:
        # Calls whose step rows were not kept (runs before step history existed). Never hide money.
        start = min(r["at"] - (r["latency_ms"] or 0) / 1000 for r in orphans)
        raw.append({"kind": "span", "step": "earlier calls", "start": start, "end": max(r["at"] for r in orphans),
                    "status": "DONE", "attempts": 1, "ledger": orphans, "superseded": "steps not recorded",
                    "cost": round(sum(r["cost_inr"] for r in orphans), 2), "result": None})
    for e in job_events(log, job_id):
        raw.append({"kind": e["type"], "start": e["at"], "end": e["at"], "skipped": e.get("skipped", 0), "pid": e["pid"]})
    raw.sort(key=lambda x: (x["start"], 0 if x["kind"] == "killed" else 1))

    # Compress gaps (downtime after a kill) so the axis is active time.
    t0 = raw[0]["start"] if raw else 0
    offset, last_end = 0.0, t0
    for item in raw:
        gap = item["start"] - last_end
        if gap > GAP_SECONDS:
            offset += gap - 0.15
        item["x0"] = round(item["start"] - t0 - offset, 3)
        item["x1"] = round(max(item["end"] - t0 - offset, item["x0"]), 3)
        last_end = max(last_end, item["end"])
    active = max((i["x1"] for i in raw), default=0)
    return {"items": raw, "active_seconds": round(active, 2), "started": t0,
            "ended": max((i["end"] for i in raw), default=t0),
            "time_limit": cfg["limits"]["max_seconds_per_job"]}


def _summarise_result(result):
    if not result:
        return None
    try:
        r = json.loads(result)
    except ValueError:
        return None
    if isinstance(r, list):
        return {"findings": [{"check": f.get("check"), "outcome": f.get("outcome")} for f in r if isinstance(f, dict)]}
    if isinstance(r, dict):
        keep = {k: r[k] for k in ("exists", "reason", "verdict", "label", "proposed", "notes", "skipped") if k in r}
        if "fields" in r and isinstance(r["fields"], dict):
            keep["fields"] = {k: v.get("value") for k, v in r["fields"].items() if isinstance(v, dict)}
        return keep
    return None


# ---------- the console ----------

class Console:
    def __init__(self, cfg, config_path):
        self.cfg, self.config_path = cfg, os.path.abspath(config_path)
        self.procs = {}                       # pid -> {"popen", "cmd", "started"}

    def store(self):
        return Store(self.cfg["paths"]["db"])

    def log(self):
        return make_logger(self.cfg, echo=lambda *_: None)

    # --- reads ---

    def batches(self, store, limit=None):
        q = "SELECT batch_id, created_at, request FROM batches ORDER BY created_at DESC" + (f" LIMIT {int(limit)}" if limit else "")
        out = []
        for b in store.conn.execute(q):
            jobs = store.jobs(batch_id=b["batch_id"])
            counts = {}
            for j in jobs:
                counts[verdict_code(j) or "OPEN"] = counts.get(verdict_code(j) or "OPEN", 0) + 1
            req = json.loads(b["request"])
            out.append({"batch_id": b["batch_id"], "created_at": b["created_at"], "request_id": req.get("request_id"),
                        "vendors": len(jobs), "counts": counts,
                        "finished_at": max((j["closed_at"] or 0 for j in jobs), default=None)})
        return out

    def overview(self, batch_id=None):
        store, log = self.store(), read_log(self.cfg)
        recent = self.batches(store, 6)
        if not recent:
            return {"empty": True, "batches": [], "policy": self.policy_brief()}
        batch_id = batch_id or recent[0]["batch_id"]
        jobs = store.jobs(batch_id=batch_id)
        rows = [job_row(report.build(store, self.cfg, j["job_id"]), j) for j in jobs]
        n = len(rows)
        kills = sum(1 for j in jobs for e in job_events(log, j["job_id"]) if e["type"] == "killed")
        skipped = sum(e.get("skipped", 0) for j in jobs for e in job_events(log, j["job_id"]))
        resumes = sum(1 for j in jobs for e in job_events(log, j["job_id"]) if e["type"] == "resumed")
        why = {}
        for b in recent:
            for j in store.jobs(batch_id=b["batch_id"]):
                if j["verdict"] in (None, "CLEARED"):
                    continue
                rep = report.build(store, self.cfg, j["job_id"])
                for f in rep["findings"]:
                    if f["outcome"] in ("FAIL", "HOLD", "UNKNOWN"):
                        why[f["check"]] = why.get(f["check"], 0) + 1
        per_batch_cost = []
        for b in reversed(recent):
            bj = store.jobs(batch_id=b["batch_id"])
            per_batch_cost.append(round(sum(store.job_cost(j["job_id"]) for j in bj) / max(1, len(bj)), 2))
        batch = next((b for b in recent if b["batch_id"] == batch_id), None)
        if batch is None:                                  # an older batch picked explicitly
            batch = next((b for b in self.batches(store) if b["batch_id"] == batch_id), None)
        pending = len(store.actions("PENDING"))
        return {
            "batch": batch, "batches": list(reversed(recent)), "rows": rows, "pending": pending,
            "kpis": {
                "cleared": sum(1 for r in rows if r["verdict"] == "CLEARED"), "total": n,
                "held": sum(1 for r in rows if r["verdict"] == "HOLD"),
                "rejected": sum(1 for r in rows if r["verdict"] == "REJECTED"),
                "cannot_verify": sum(1 for r in rows if r["verdict"] == "CANNOT_VERIFY"),
                "open": sum(1 for r in rows if r["verdict"] == "OPEN"),
                "cost_per_vendor": round(sum(r["cost"] for r in rows) / n, 2) if n else 0,
                "rebilled": sum(rebilled(store, j["job_id"]) for j in jobs),
                "kills": kills, "resumes": resumes, "skipped": skipped,
                "series_cost": per_batch_cost,
            },
            "why": sorted(why.items(), key=lambda kv: -kv[1]),
            "policy": self.policy_brief(),
        }

    def job(self, job_id):
        store = self.store()
        j = store.job(job_id)
        if not j:
            return None
        rep = report.build(store, self.cfg, job_id)
        return {"report": rep, "row": job_row(rep, j), "trace": build_trace(store, self.cfg, job_id, read_log(self.cfg)),
                "evidence_count": sum(len(f["sources"]) for f in rep["findings"]),
                "pending": [a for a in rep["actions"] if a["status"] == "PENDING"]}

    def approvals(self):
        store = self.store()
        names = {}
        out = []
        for a in store.conn.execute("SELECT * FROM actions ORDER BY rowid"):
            job = store.job(a["job_id"])
            if a["job_id"] not in names:
                names[a["job_id"]] = json.loads(job["request"])["vendor"].get("name") if job else None
            dep = store.action(a["depends_on"]) if a["depends_on"] else None
            out.append({"key": a["action_key"], "type": a["action_type"], "status": a["status"], "job_id": a["job_id"],
                        "vendor": names[a["job_id"]], "hash": a["payload_hash"][:8],
                        "payload": mask_obj(json.loads(a["payload"]), self.cfg["privacy"]["mask_fields"]),
                        "depends_on": a["depends_on"], "depends_type": dep["action_type"] if dep else None,
                        "depends_status": dep["status"] if dep else None, "decided_by": a["decided_by"],
                        "result": json.loads(a["result"]) if a["result"] else None})
        lines = [{"at": ts, "text": text} for ts, pid, text in read_log(self.cfg, tail=400)
                 if text.startswith(("action ", "command: approve", "command: reject", "command: execute", "nothing to execute"))
                 or " APPROVED by " in text or " REJECTED by " in text]
        return {"actions": out, "log": lines[-60:], "reviewers": self.cfg["actions"]["reviewers"]}

    def ledger(self):
        store = self.store()
        rows = [dict(r) for r in store.conn.execute(
            "SELECT l.*, j.batch_id FROM cost_ledger l LEFT JOIN jobs j ON j.job_id=l.job_id ORDER BY entry_id DESC LIMIT 500")]
        return {"rows": rows, "summary": costs.summary(store, self.cfg),
                "limits": self.cfg["limits"], "prices": self.cfg["costs"]}

    def runs(self):
        store = self.store()
        jobs = []
        for j in store.conn.execute("SELECT * FROM jobs ORDER BY COALESCE(started_at, 0) DESC LIMIT 100"):
            steps = store.steps(j["job_id"])
            jobs.append({"job_id": j["job_id"], "batch_id": j["batch_id"], "status": j["status"], "verdict": j["verdict"],
                         "name": json.loads(j["request"])["vendor"].get("name"),
                         "started_at": j["started_at"], "closed_at": j["closed_at"],
                         "steps_done": sum(1 for s in steps if s["status"] == "DONE"),
                         "reruns": sum(max(0, (s["attempts"] or 1) - 1) for s in steps),
                         "cost": round(store.job_cost(j["job_id"]), 2)})
        return {"jobs": jobs, "processes": self.processes(),
                "log": [{"at": ts, "pid": pid, "text": t} for ts, pid, t in read_log(self.cfg, tail=200)]}

    def policy_brief(self):
        c = self.cfg
        return {"policy_version": c["_policy_version"][:8], "max_cost": c["limits"]["max_cost_inr_per_job"],
                "max_seconds": c["limits"]["max_seconds_per_job"], "reviewers": c["actions"]["reviewers"]}

    def policy(self):
        c = self.cfg
        return {"policy_version": c["_policy_version"][:12], "config_path": self.config_path,
                "limits": c["limits"], "costs": c["costs"], "matching": c["matching"],
                "screening": {k: c["screening"][k] for k in c["screening"]},
                "verdict": c["verdict"], "sources": {"gst_provider": c["sources"]["kyb"]["gst_provider"],
                                                    "cin_provider": c["sources"]["kyb"]["cin_provider"],
                                                    "payout_provider": c.get("payout", {}).get("provider")},
                "reviewers": c["actions"]["reviewers"], "privacy": c["privacy"]}

    def search(self, q):
        q = (q or "").strip().lower()
        if not q:
            return []
        store, out = self.store(), []
        for j in store.conn.execute("SELECT * FROM jobs ORDER BY COALESCE(started_at,0) DESC"):
            v = json.loads(j["request"])["vendor"]
            hay = " ".join(str(x) for x in (j["job_id"], j["batch_id"], v.get("name"), v.get("gstin"), v.get("vendor_id"))).lower()
            if q in hay:
                out.append({"job_id": j["job_id"], "batch_id": j["batch_id"], "name": v.get("name"), "gstin": v.get("gstin"),
                            "vendor_id": v.get("vendor_id"), "verdict": verdict_code(j)})
            if len(out) >= 20:
                break
        return out

    def meta(self):
        """Live numbers for the landing page."""
        store = self.store()
        tests = self.test_count()
        s = costs.summary(store, self.cfg)
        sample = store.conn.execute("SELECT job_id FROM jobs WHERE verdict='CLEARED' ORDER BY COALESCE(started_at,0) DESC LIMIT 1").fetchone()
        return {"tests": tests, "costs": s, "price": self.cfg.get("finance", {}).get("price_inr_per_cleared_vendor"),
                "sample": self.job(sample[0]) if sample else None}

    def test_count(self):
        """The number pytest itself reports (parametrized cases included), collected once and cached."""
        if getattr(self, "_tests", None) is None:
            try:
                out = subprocess.run([sys.executable, "-m", "pytest", "--collect-only", "-q", os.path.join(ROOT, "tests")],
                                     cwd=ROOT, capture_output=True, text=True, timeout=60).stdout
                m = re.search(r"(\d+) tests? collected", out)
                self._tests = int(m.group(1)) if m else None
            except (OSError, subprocess.TimeoutExpired):
                self._tests = None
        return self._tests

    # --- actions ---

    def refresh_outputs(self, store, job_id):
        rep = report.build(store, self.cfg, job_id)
        report.save(self.cfg, rep)
        io_formats.write_results(store, self.cfg, rep["batch_id"])

    def decide(self, key, body):
        store, log = self.store(), self.log()
        approve = body.get("decision") == "approve"
        log(f"command: {'approve' if approve else 'reject'} {key} --by {body.get('by')} (console)")
        msg = decide(store, self.cfg, key, approve, str(body.get("by") or ""), str(body.get("hash") or ""))
        log(msg)
        if store.action(key):
            self.refresh_outputs(store, store.action(key)["job_id"])
        ok = msg.endswith(f"by {body.get('by')}")
        return {"ok": ok, "message": msg}

    def execute(self):
        store, lines = self.store(), []
        log = make_logger(self.cfg, echo=lambda line: lines.append(line))
        log("command: execute (console)")
        ran = Executor(store, self.cfg, log=log).run_pending()
        for k in ran:
            self.refresh_outputs(store, store.action(k)["job_id"])
        if not ran:
            log(f"nothing to execute: no approved actions waiting ({len(store.actions('DONE'))} action(s) already DONE, none repeated)")
        return {"ran": ran, "log": lines}

    def close(self, job_id, body):
        store, log = self.store(), self.log()
        msg = review.close_job(store, self.cfg, job_id, str(body.get("by") or ""), str(body.get("note") or ""))
        log(msg)
        if store.job(job_id):
            self.refresh_outputs(store, job_id)
        return {"ok": "CLOSED by" in msg, "message": msg}

    def _spawn(self, args):
        os.makedirs(os.path.join(os.path.dirname(self.cfg["paths"]["db"]) or ".", "console"), exist_ok=True)
        out_path = os.path.join(os.path.dirname(self.cfg["paths"]["db"]) or ".", "console", f"{int(time.time()*1000)}.out")
        out = open(out_path, "w")
        p = subprocess.Popen([sys.executable, os.path.join(ROOT, "main.py"), "--config", self.config_path] + args,
                             cwd=os.getcwd(), stdout=out, stderr=subprocess.STDOUT, env=os.environ.copy())
        self.procs[p.pid] = {"popen": p, "cmd": " ".join(args), "started": time.time(), "out": out_path}
        return p.pid

    def run_request(self, body, native_format=False):
        """native_format=True: the console form sends our own fields, so the [io.input] mapping is skipped."""
        try:
            native = body if native_format else io_formats.to_native(body, self.cfg)
            _, jobs = intake.plan(native, self.cfg["_policy_version"])
        except ValueError as e:
            return {"ok": False, "message": f"request rejected: {e}"}
        d = os.path.join(os.path.dirname(self.cfg["paths"]["db"]) or ".", "requests")
        os.makedirs(d, exist_ok=True)
        path = os.path.join(d, f"console-{time.time_ns()}.json")
        with open(path, "w") as f:
            json.dump(body, f, indent=2)
        pid = self._spawn(["run", path, "--delete-request"] + (["--native"] if native_format else []))
        return {"ok": True, "pid": pid, "vendors": len(jobs), "file": path}

    def read_document(self, body):
        """Claude reads one uploaded document into form fields. Nothing is saved and no job is created."""
        try:
            data = base64.b64decode(str(body.get("data") or ""), validate=True)
            return {"ok": True, **documents.read(self.cfg, body.get("kind"), data, body.get("media_type"))}
        except binascii.Error:
            return {"ok": False, "message": "the upload was damaged; try again"}
        except documents.ReadError as e:
            return {"ok": False, "message": str(e)}

    def recheck(self, job_id):
        job = self.store().job(job_id)
        if not job or job["status"] != "NEEDS_REVIEW":
            return {"ok": False, "message": "only held or cannot-verify jobs can be re-checked"}
        return {"ok": True, "pid": self._spawn(["recheck", job_id])}

    def resume(self):
        return {"ok": True, "pid": self._spawn(["resume"])}

    def processes(self):
        out = []
        for pid, p in sorted(self.procs.items(), key=lambda kv: -kv[1]["started"]):
            code = p["popen"].poll()
            out.append({"pid": pid, "cmd": p["cmd"], "started": p["started"], "running": code is None,
                        "exit_code": code, "killed": code is not None and code < 0})
        return out[:10]

    def kill(self, pid):
        p = self.procs.get(pid)
        if not p or p["popen"].poll() is not None:
            return {"ok": False, "message": f"process {pid} is not running"}
        p["popen"].kill()                       # a real, unclean kill (SIGKILL): no cleanup code runs
        self.log()(f"process {pid} ({p['cmd']}) killed from the console")
        return {"ok": True, "message": f"process {pid} killed"}

    def reset(self, body):
        """Archive (never delete) this workspace's run data so a demo can start clean."""
        if body.get("confirm") != "RESET":
            return {"ok": False, "message": "type RESET to confirm"}
        if any(p["running"] for p in self.processes()):
            return {"ok": False, "message": "a run is in progress; wait for it or kill it first"}
        c = self.cfg
        dest = os.path.join(os.path.dirname(c["paths"]["db"]) or ".", "archive", time.strftime("%Y%m%d-%H%M%S"))
        os.makedirs(dest, exist_ok=True)
        moved = []
        targets = [c["paths"]["db"], c["paths"]["db"] + "-wal", c["paths"]["db"] + "-shm", c["paths"]["raw_dir"],
                   c["paths"]["reports_dir"], c["actions"]["outbox_dir"], c.get("io", {}).get("output", {}).get("dir", "data/results"),
                   c["paths"].get("log_file", "data/logs/run.log")]
        for t in targets:
            if os.path.exists(t):
                shutil.move(t, os.path.join(dest, os.path.basename(t)))
                moved.append(os.path.basename(t))
        return {"ok": True, "message": f"archived {len(moved)} item(s) to {dest}; the vendor master was not touched",
                "archived_to": dest}


# ---------- HTTP ----------

MAX_BODY = 16 * 1024 * 1024
LOOPBACK = ("127.0.0.1", "localhost", "::1")


def _hostname(value):
    """The host part of a Host header or an Origin, without the port."""
    try:
        return urlparse(value if "://" in value else f"//{value}").hostname
    except ValueError:
        return None


def make_handler(console):
    class Handler(BaseHTTPRequestHandler):
        server_version = "VendorClearanceConsole/1"

        def log_message(self, fmt, *args):      # keep the terminal quiet
            pass

        def _json(self, obj, code=200, headers=None):
            body = json.dumps(obj, default=str, ensure_ascii=False).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            for k, v in (headers or {}).items():
                self.send_header(k, v)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _refused(self):
            """There is no login, so other websites open in the same browser must be kept out.

            Host must be a loopback name (stops DNS rebinding), a sent Origin must match Host (stops
            cross-site requests), and a POST must be JSON (a plain HTML form cannot send that).
            Returns True after answering when the request is refused.
            """
            host, origin = self.headers.get("Host") or "", self.headers.get("Origin")
            if _hostname(host) not in LOOPBACK or (origin and urlparse(origin).netloc != host):
                self._json({"ok": False, "error": "refused", "message": "refused: not from this console"}, 403)
                return True
            if int(self.headers.get("Content-Length") or 0) > MAX_BODY:
                self.close_connection = True
                self._json({"ok": False, "message": "refused: the request is too large"}, 413)
                return True
            if self.command == "POST" and self.headers.get_content_type() != "application/json":
                self._json({"ok": False, "message": "refused: Content-Type must be application/json"}, 415)
                return True
            return False

        def _body(self):
            n = int(self.headers.get("Content-Length") or 0)
            if not n:
                return {}
            try:
                return json.loads(self.rfile.read(n).decode())
            except ValueError:
                return None

        def _static(self, path):
            name = {"/": "index.html", "/console": "console.html"}.get(path, path.lstrip("/"))
            full = os.path.realpath(os.path.join(WEB_DIR, unquote(name)))
            if not full.startswith(os.path.realpath(WEB_DIR) + os.sep) or not os.path.isfile(full):
                return self._json({"error": "not found"}, 404)
            data = open(full, "rb").read()
            self.send_response(200)
            self.send_header("Content-Type", (mimetypes.guess_type(full)[0] or "application/octet-stream")
                             + ("; charset=utf-8" if full.endswith((".html", ".js", ".css")) else ""))
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-cache")       # always revalidate: an edited page shows up on reload
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            if self._refused():
                return
            u = urlparse(self.path)
            q = {k: v[0] for k, v in parse_qs(u.query).items()}
            p = u.path.rstrip("/") or "/"
            try:
                if not p.startswith("/api/"):
                    return self._static(p)
                if p == "/api/overview":
                    return self._json(console.overview(q.get("batch")))
                if p == "/api/batches":
                    return self._json(console.batches(console.store()))
                if p.startswith("/api/jobs/") and p.endswith("/report.json"):
                    job_id = p.split("/")[3]
                    data = console.job(job_id)
                    if not data:
                        return self._json({"error": "no such job"}, 404)
                    return self._json(data["report"], headers={"Content-Disposition": f'attachment; filename="{job_id}.json"'})
                if p.startswith("/api/jobs/"):
                    data = console.job(p.split("/")[3])
                    return self._json(data) if data else self._json({"error": "no such job"}, 404)
                if p == "/api/approvals":
                    return self._json(console.approvals())
                if p == "/api/ledger":
                    return self._json(console.ledger())
                if p == "/api/runs":
                    return self._json(console.runs())
                if p == "/api/policy":
                    return self._json(console.policy())
                if p == "/api/search":
                    return self._json(console.search(q.get("q")))
                if p == "/api/meta":
                    return self._json(console.meta())
                if p == "/api/sample-request":
                    return self._json(json.load(open(os.path.join(ROOT, "requests", "sample.json"))))
                return self._json({"error": "not found"}, 404)
            except Exception as e:                    # never take the console down; show the error
                return self._json({"error": f"{type(e).__name__}: {e}"}, 500)

        def do_POST(self):
            if self._refused():
                return
            p = urlparse(self.path).path.rstrip("/")
            body = self._body()
            if body is None:
                return self._json({"ok": False, "message": "body is not valid JSON"}, 400)
            try:
                if p.startswith("/api/approvals/"):
                    return self._json(console.decide(p.split("/")[3], body))
                if p == "/api/execute":
                    return self._json(console.execute())
                if p == "/api/run":
                    return self._json(console.run_request(body))
                if p == "/api/run-form":
                    return self._json(console.run_request(body, native_format=True))
                if p == "/api/read-document":
                    return self._json(console.read_document(body))
                if p == "/api/resume":
                    return self._json(console.resume())
                if p.startswith("/api/processes/") and p.endswith("/kill"):
                    return self._json(console.kill(int(p.split("/")[3])))
                if p.startswith("/api/jobs/") and p.endswith("/recheck"):
                    return self._json(console.recheck(p.split("/")[3]))
                if p.startswith("/api/jobs/") and p.endswith("/close"):
                    return self._json(console.close(p.split("/")[3], body))
                if p == "/api/reset":
                    return self._json(console.reset(body))
                return self._json({"error": "not found"}, 404)
            except Exception as e:
                return self._json({"ok": False, "message": f"{type(e).__name__}: {e}"}, 500)
    return Handler


def serve(cfg, config_path, host="127.0.0.1", port=8765):
    if host not in LOOPBACK:
        raise SystemExit(f"refusing to serve on {host}: the console has no login, so it runs on this computer only")
    console = Console(cfg, config_path)
    httpd = ThreadingHTTPServer((host, port), make_handler(console))
    print(f"Reviewer console: http://{host}:{port}/  (console at /console). Ctrl+C to stop.")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
