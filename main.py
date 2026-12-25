"""Vendor Clearance Agent CLI.

  python3 main.py run requests/sample.json      persist the batch, then clear every vendor in it
  python3 main.py read --gst-certificate F --cheque F   Claude fills a request file for you to check
  python3 main.py resume                         finish every job left open by a crash or kill
  python3 main.py pending                        list actions waiting for approval (with payload hash)
  python3 main.py approve <key> --by NAME --hash HASH
  python3 main.py reject  <key> --by NAME --hash HASH
  python3 main.py execute                        run approved actions, exactly once
  python3 main.py report <job_id>                print and save the sourced report for a job
  python3 main.py jobs                           list jobs and their status
  python3 main.py costs                          measured cost per job and per cleared vendor
  python3 main.py close <job_id> --by NAME --note TEXT   close a reviewed HELD / CANNOT_VERIFY job (redacts data)
  python3 main.py accept-bank-change <job_id> --by NAME --note TEXT   save a known vendor's confirmed new account
  python3 main.py purge                          close undecided jobs older than the retention limit
  python3 main.py measure samples/answers.csv    compare Claude's reading with typed answers
  python3 main.py results [batch_id]             write and print the batch result file (config [io.output])
  python3 main.py recheck <job_id>              re-decide a held / cannot-verify job from cached responses
  python3 main.py serve                          reviewer console at http://127.0.0.1:8765 (loads .env)

Every progress line is also appended to data/logs/run.log (see vc/runlog.py).
"""
import argparse
import hashlib
import json
import os
import sys

try:
    import tomllib
except ModuleNotFoundError:  # Python 3.10
    import tomli as tomllib

from vc import costs, documents, intake, io_formats, measure, report, review
from vc.actions import Executor, decide, pending_view
from vc.caller import Caller
from vc.pipeline import Pipeline
from vc.runlog import make_logger
from vc.sources.crustdata import Crustdata
from vc.sources.kyb import KYB
from vc.store import Store


# ---------- wiring ----------

def load_cfg(path="config.toml"):
    """Load config.toml. Its sha256 is the policy version stored on every job."""
    raw = open(path, "rb").read()
    cfg = tomllib.loads(raw.decode())
    cfg["_policy_version"] = hashlib.sha256(raw).hexdigest()
    os.makedirs(os.path.dirname(cfg["paths"]["db"]) or ".", exist_ok=True)
    return cfg


def build(cfg, session=None, log=print):
    """Create the store and the pipeline. `session` replaces the HTTP layer in tests."""
    store = Store(cfg["paths"]["db"])
    caller = Caller(store, cfg, session)
    return store, Pipeline(store, cfg, KYB(caller, cfg), Crustdata(caller, cfg), log=log)


# ---------- helpers ----------

def finish(store, cfg, job_id, quiet=False, log=print):
    """Build and save the sourced report for a job; print it unless quiet."""
    rep = report.build(store, cfg, job_id)
    path = report.save(cfg, rep)
    io_formats.write_results(store, cfg, rep["batch_id"])   # the batch result file, in the configured output format
    if not quiet:
        print(report.to_text(rep))
        log(f"[{job_id}] verdict {rep['verdict']['label'] if rep['verdict'] else 'not reached'}, "
            f"cost Rs {rep['cost_inr']:.2f}, report saved {path}")
        print()
    return rep


def process(store, pipe, cfg, jobs, log=print):
    """Run each job. One failing row never aborts the batch; it stays open for `resume`."""
    for j in jobs:
        try:
            pipe.run_job(j["job_id"])
        except KeyboardInterrupt:
            log(f"[{j['job_id']}] interrupted; run 'python3 main.py resume' to finish without repeating work")
            raise
        except Exception as e:
            log(f"[{j['job_id']}] failed with {type(e).__name__}: {e}; left open for resume")
            continue
        finish(store, cfg, j["job_id"], log=log)


def parse_args(argv):
    ap = argparse.ArgumentParser(description="Vendor Clearance Agent")
    ap.add_argument("--config", default="config.toml")
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("request_file")
    r.add_argument("--native", action="store_true", help="the request is already in our own format: skip the [io.input] mapping")
    r.add_argument("--delete-request", action="store_true",
                   help="delete the request file once it is saved in the store (used by the console: it holds bank details)")
    rd = sub.add_parser("read", help="read a GST certificate and a cancelled cheque into a request file, using Claude")
    rd.add_argument("--gst-certificate", metavar="FILE", help="PDF, JPG, PNG or WEBP")
    rd.add_argument("--cheque", metavar="FILE", help="PDF, JPG, PNG or WEBP")
    rd.add_argument("--vendor-id", default="V-001")
    rd.add_argument("--out", default="data/requests/from-documents.json")
    for name in ("resume", "pending", "execute", "jobs", "costs"):
        sub.add_parser(name)
    for name in ("approve", "reject"):
        p = sub.add_parser(name)
        p.add_argument("key")
        p.add_argument("--by", required=True, help="reviewer name, must be listed in config.toml [actions].reviewers")
        p.add_argument("--hash", required=True, help="payload hash (prefix) shown by 'pending'")
    sub.add_parser("report").add_argument("job_id")
    c = sub.add_parser("close", help="close a reviewed HELD or CANNOT_VERIFY job; redacts its personal data")
    c.add_argument("job_id")
    c.add_argument("--by", required=True, help="reviewer name, must be listed in config.toml [actions].reviewers")
    c.add_argument("--note", required=True, help="what was reviewed and decided")
    ab = sub.add_parser("accept-bank-change", help="save a known vendor's new bank account after confirming it, and close the job")
    ab.add_argument("job_id")
    ab.add_argument("--by", required=True, help="reviewer name, must be listed in config.toml [actions].reviewers")
    ab.add_argument("--note", required=True, help="how the change was confirmed with the vendor")
    sub.add_parser("measure", help="measure how many fields Claude reads correctly").add_argument("answers_csv")
    sub.add_parser("purge", help="close undecided jobs older than [privacy].retention_days")
    sub.add_parser("results", help="write and print the batch result file").add_argument("batch_id", nargs="?")
    sub.add_parser("recheck", help="re-decide a HELD / CANNOT_VERIFY job from cached responses (no re-billing)").add_argument("job_id")
    sv = sub.add_parser("serve", help="reviewer console in the browser (localhost only)")
    sv.add_argument("--host", default="127.0.0.1")
    sv.add_argument("--port", type=int, default=8765)
    return ap.parse_args(argv)


# ---------- commands ----------

def cmd_run(store, pipe, cfg, a, log):
    try:
        raw = json.load(open(a.request_file))
        req = raw if a.native else io_formats.to_native(raw, cfg)   # their request format -> ours (config [io.input])
        batch_id, jobs = intake.plan(req, cfg["_policy_version"])
    except (ValueError, OSError) as e:
        log(f"request rejected: {e}")
        sys.exit(1)
    store.create_batch(batch_id, req, jobs)              # every row is persisted before processing starts
    if a.delete_request:
        os.remove(a.request_file)
    for j in jobs:                                       # a resubmitted row whose job is closed stays redacted
        if store.job(j["job_id"])["status"] == "CLOSED":
            store.redact_job(j["job_id"], cfg["privacy"]["mask_fields"])
    log(f"batch {batch_id}: {len(jobs)} vendor(s)")
    process(store, pipe, cfg, store.jobs(("NEW", "RUNNING"), batch_id), log)
    for j in jobs:                                       # rows already decided in an earlier run
        if store.job(j["job_id"])["status"] not in ("NEW", "RUNNING"):
            finish(store, cfg, j["job_id"], quiet=True)
    log(f"results for batch {batch_id}: {io_formats.write_results(store, cfg, batch_id)}")


def cmd_read(store, pipe, cfg, a, log):
    """Write a request file from documents. It is not run: a person checks the fields first."""
    vendor = {"vendor_id": a.vendor_id}
    chosen = [(k, f) for k, f in (("gst_certificate", a.gst_certificate), ("cheque", a.cheque)) if f]
    if not chosen:
        print("give --gst-certificate, --cheque or both")
        sys.exit(1)
    for kind, path in chosen:
        try:
            r = documents.read_file(cfg, kind, path)
        except documents.ReadError as e:
            print(f"{path}: {e}")
            sys.exit(1)
        vendor.update({k: v for k, v in r["fields"].items() if v})
        for w in r["warnings"]:
            print(f"check {w}")
    os.makedirs(os.path.dirname(a.out) or ".", exist_ok=True)
    with open(a.out, "w", encoding="utf-8") as f:
        json.dump({"request_id": f"DOC-{a.vendor_id}", "vendors": [vendor]}, f, indent=2, ensure_ascii=False)
    print(f"Saved {a.out}. Check every field against the documents, then run:\n"
          f"  python3 main.py run {a.out} --native --delete-request")


def cmd_resume(store, pipe, cfg, a, log):
    open_jobs = store.jobs(("NEW", "RUNNING"))
    log(f"resuming {len(open_jobs)} open job(s)")
    process(store, pipe, cfg, open_jobs, log)
    for k in Executor(store, cfg, log=log).run_pending():   # actions interrupted mid-way
        finish(store, cfg, store.action(k)["job_id"], quiet=True)


def cmd_pending(store, pipe, cfg, a, log):
    rows = pending_view(store, cfg)
    print("\n".join(rows) if rows else "no actions pending")


def cmd_decide(store, pipe, cfg, a, log):
    log(decide(store, cfg, a.key, a.cmd == "approve", a.by, a.hash))
    if store.action(a.key):
        finish(store, cfg, store.action(a.key)["job_id"], quiet=True)


def cmd_execute(store, pipe, cfg, a, log):
    ran = Executor(store, cfg, log=log).run_pending()
    for k in ran:
        finish(store, cfg, store.action(k)["job_id"], quiet=True)
    if not ran:
        done = len(store.actions("DONE"))
        log(f"nothing to execute: no approved actions waiting ({done} action(s) already DONE, none repeated)")


def cmd_report(store, pipe, cfg, a, log):
    if not store.job(a.job_id):
        print(f"no job {a.job_id}; run 'python3 main.py jobs' to list them")
        sys.exit(1)
    finish(store, cfg, a.job_id, log=log)


def cmd_jobs(store, pipe, cfg, a, log):
    for j in store.jobs():
        print(f"{j['job_id']}  batch {j['batch_id']} row {j['row_index']}  {j['status']:18} {j['verdict'] or ''}")


def cmd_results(store, pipe, cfg, a, log):
    """Write and print the batch result file (default: the most recent batch)."""
    batch_id = a.batch_id or (store.conn.execute(
        "SELECT batch_id FROM batches ORDER BY created_at DESC LIMIT 1").fetchone() or [None])[0]
    if not batch_id:
        print("no batches yet")
        return
    if not store.jobs(batch_id=batch_id):
        print(f"no batch {batch_id}; run 'python3 main.py jobs' to list them")
        sys.exit(1)
    path = io_formats.write_results(store, cfg, batch_id)
    print(open(path).read())
    log(f"results for batch {batch_id}: {path}")


def load_dotenv(path=".env"):
    """Read KEY=VALUE lines from .env into the environment (existing variables win). Values are never printed."""
    if not os.path.exists(path):
        return 0
    n = 0
    for line in open(path):
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            v = v.strip().strip('"').strip("'")
            if v and k.strip() not in os.environ:
                os.environ[k.strip()] = v
                n += 1
    return n


def cmd_serve(store, pipe, cfg, a, log):
    from vc import web
    web.serve(cfg, a.config, a.host, a.port)


def cmd_recheck(store, pipe, cfg, a, log):
    try:
        before, result = pipe.recheck(a.job_id)
    except ValueError as e:
        log(f"re-check refused: {e}")
        sys.exit(1)
    finish(store, cfg, a.job_id, log=log)
    log(f"[{a.job_id}] re-check: {before} -> {result['verdict']}")


def cmd_costs(store, pipe, cfg, a, log):
    print(costs.to_text(costs.summary(store, cfg)))


def cmd_close(store, pipe, cfg, a, log):
    log(review.close_job(store, cfg, a.job_id, a.by, a.note))
    if store.job(a.job_id):
        finish(store, cfg, a.job_id, quiet=True)          # re-save the report with the review recorded


def cmd_accept_bank_change(store, pipe, cfg, a, log):
    ok, msg = review.accept_bank_change(store, cfg, a.job_id, a.by, a.note)
    log(msg)
    if not ok:
        sys.exit(1)
    finish(store, cfg, a.job_id, quiet=True)


def cmd_measure(store, pipe, cfg, a, log):
    try:
        print(measure.to_text(measure.run(cfg, a.answers_csv)))
    except (OSError, ValueError) as e:
        print(f"cannot measure: {e}")
        sys.exit(1)


def cmd_purge(store, pipe, cfg, a, log):
    msgs = review.purge_stale(store, cfg)
    for m in msgs:
        log(m)
    if not msgs:
        log(f"nothing to purge: no undecided job older than {cfg['privacy'].get('retention_days', 30)} days")


COMMANDS = {"read": cmd_read, "run": cmd_run, "resume": cmd_resume, "pending": cmd_pending, "approve": cmd_decide,
            "reject": cmd_decide, "execute": cmd_execute, "report": cmd_report, "jobs": cmd_jobs,
            "costs": cmd_costs, "close": cmd_close, "accept-bank-change": cmd_accept_bank_change, "measure": cmd_measure, "purge": cmd_purge, "results": cmd_results, "serve": cmd_serve,
            "recheck": cmd_recheck}


def main(argv=None):
    a = parse_args(argv)
    load_dotenv()
    cfg = load_cfg(a.config)
    log = make_logger(cfg)
    if a.cmd in ("run", "resume", "approve", "reject", "execute", "close", "accept-bank-change", "purge", "recheck"):   # commands that change state
        log(f"command: {' '.join(sys.argv[1:] if argv is None else argv)}")
    store, pipe = build(cfg, log=log)
    try:
        COMMANDS[a.cmd](store, pipe, cfg, a, log)
    except KeyboardInterrupt:
        sys.exit(130)


if __name__ == "__main__":
    main()
