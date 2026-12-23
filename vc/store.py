"""SQLite store: batches, jobs, steps, evidence, response cache, cost ledger, actions.

Every step and action is written here before and after it runs. On restart the
runner reads this file, skips DONE steps and never repeats an action whose key
is marked DONE. API responses are cached per job in the same transaction as
their ledger entry, so a kill after a response arrives never re-bills it.
"""
import hashlib
import json
import sqlite3
import time
from contextlib import contextmanager

SCHEMA = """
CREATE TABLE IF NOT EXISTS batches (
    batch_id    TEXT PRIMARY KEY,
    request     TEXT NOT NULL,
    created_at  REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS jobs (
    job_id         TEXT PRIMARY KEY,
    batch_id       TEXT,
    row_index      INTEGER,
    request        TEXT NOT NULL,        -- normalised request for this vendor
    payload_hash   TEXT NOT NULL,        -- binds the job to exact submitted details
    policy_version TEXT NOT NULL,        -- hash of config at the time decisions were made
    status         TEXT NOT NULL,        -- NEW, RUNNING, AWAITING_APPROVAL, CLOSED
    verdict        TEXT,
    started_at     REAL,
    run_started_at REAL,                 -- start of the current process run
    active_before  REAL DEFAULT 0,       -- seconds of work done in earlier runs (downtime is not counted)
    closed_at      REAL
);
CREATE TABLE IF NOT EXISTS steps (
    job_id      TEXT NOT NULL,
    step        TEXT NOT NULL,
    status      TEXT NOT NULL,          -- RUNNING, DONE
    attempts    INTEGER NOT NULL DEFAULT 0,
    result      TEXT,
    started_at  REAL,
    ended_at    REAL,
    PRIMARY KEY (job_id, step)
);
CREATE TABLE IF NOT EXISTS step_history (   -- earlier runs of steps, kept when a re-check or policy change resets them
    job_id      TEXT NOT NULL,
    step        TEXT NOT NULL,
    status      TEXT,
    attempts    INTEGER,
    result      TEXT,
    started_at  REAL,
    ended_at    REAL,
    archived_at REAL NOT NULL,
    reason      TEXT
);
CREATE TABLE IF NOT EXISTS evidence (
    evidence_id   INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id        TEXT NOT NULL,
    claim         TEXT NOT NULL,
    value         TEXT,
    source        TEXT NOT NULL,        -- API endpoint, URL, 'request' or 'vendor_master'
    record_ref    TEXT,                 -- record id within the source (GSTIN, vendor_id, URL)
    field         TEXT,                 -- exact JSON path that resolves in the raw response
    passage       TEXT,                 -- quoted text, for web sources
    record_date   TEXT,
    date_basis    TEXT,                 -- how record_date was established
    retrieved_at  TEXT NOT NULL,
    raw_ref       TEXT
);
CREATE TABLE IF NOT EXISTS responses (
    job_id      TEXT NOT NULL,
    call_key    TEXT NOT NULL,          -- hash(call name, request body)
    body        TEXT NOT NULL,
    http_status INTEGER NOT NULL,
    raw_ref     TEXT,
    retrieved_at TEXT NOT NULL,
    PRIMARY KEY (job_id, call_key)
);
CREATE TABLE IF NOT EXISTS cost_ledger (
    entry_id    INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id      TEXT NOT NULL,
    call        TEXT NOT NULL,
    status      TEXT NOT NULL,          -- IN_FLIGHT (written before the call), OK, CACHED, HTTP_xxx, ERROR, ERROR_MAYBE_BILLED
    cost_inr    REAL NOT NULL,
    latency_ms  INTEGER,
    at          REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS actions (
    action_key   TEXT PRIMARY KEY,      -- vendor-level for onboarding, so two jobs cannot onboard one vendor twice
    job_id       TEXT NOT NULL,
    action_type  TEXT NOT NULL,
    payload      TEXT NOT NULL,
    payload_hash TEXT NOT NULL,
    depends_on   TEXT,                  -- action_key that must be DONE first
    status       TEXT NOT NULL,         -- PENDING, APPROVED, REJECTED, EXECUTING, DONE, FAILED, BLOCKED
    decided_by   TEXT,
    approved_hash TEXT,                 -- payload hash the reviewer saw; execution refuses if it changed
    decided_at   REAL,
    owner        TEXT,
    claimed_at   REAL,
    done_at      REAL,
    result       TEXT
);
"""


def hash_obj(obj):
    return hashlib.sha256(json.dumps(obj, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


class Store:
    def __init__(self, path):
        self.conn = sqlite3.connect(path, isolation_level=None, timeout=30)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA secure_delete=ON")       # overwrite redacted values, do not just unlink them
        self.conn.executescript(SCHEMA)

    @contextmanager
    def tx(self):
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            yield self.conn
            self.conn.execute("COMMIT")
        except BaseException:
            self.conn.execute("ROLLBACK")
            raise

    # batches and jobs
    def create_batch(self, batch_id, request, jobs):
        """Persist the batch and every job before any processing, so a kill cannot lose later rows."""
        with self.tx() as c:
            c.execute("INSERT OR IGNORE INTO batches(batch_id, request, created_at) VALUES (?,?,?)",
                      (batch_id, json.dumps(request), time.time()))
            for j in jobs:
                c.execute("""INSERT OR IGNORE INTO jobs(job_id, batch_id, row_index, request, payload_hash,
                             policy_version, status) VALUES (?,?,?,?,?,?, 'NEW')""",
                          (j["job_id"], batch_id, j["row_index"], json.dumps(j["request"]),
                           j["payload_hash"], j["policy_version"]))

    def job(self, job_id):
        return self.conn.execute("SELECT * FROM jobs WHERE job_id=?", (job_id,)).fetchone()

    def jobs(self, statuses=None, batch_id=None):
        q, a = "SELECT * FROM jobs WHERE 1=1", []
        if statuses:
            q += f" AND status IN ({','.join('?' * len(statuses))})"; a += list(statuses)
        if batch_id:
            q += " AND batch_id=?"; a.append(batch_id)
        return self.conn.execute(q + " ORDER BY batch_id, row_index", a).fetchall()

    def set_job(self, job_id, **cols):
        sets = ", ".join(f"{k}=?" for k in cols)
        with self.tx() as c:
            c.execute(f"UPDATE jobs SET {sets} WHERE job_id=?", (*cols.values(), job_id))

    # steps
    def step(self, job_id, step):
        return self.conn.execute("SELECT * FROM steps WHERE job_id=? AND step=?", (job_id, step)).fetchone()

    def start_step(self, job_id, step):
        with self.tx() as c:
            c.execute("""INSERT INTO steps(job_id, step, status, attempts, started_at) VALUES (?,?,?,1,?)
                         ON CONFLICT(job_id, step) DO UPDATE SET status='RUNNING', attempts=attempts+1,
                         started_at=excluded.started_at""", (job_id, step, "RUNNING", time.time()))

    def finish_step(self, job_id, step, result):
        with self.tx() as c:
            c.execute("UPDATE steps SET status='DONE', result=?, ended_at=? WHERE job_id=? AND step=?",
                      (json.dumps(result), time.time(), job_id, step))

    def reset_steps(self, job_id, steps, reason=None):
        """Clear steps so they run again. The old rows are archived in step_history, never lost:
        the trace still shows what ran before (and what it cost)."""
        now = time.time()
        with self.tx() as c:
            for s in steps:
                c.execute("""INSERT INTO step_history(job_id, step, status, attempts, result, started_at, ended_at, archived_at, reason)
                             SELECT job_id, step, status, attempts, result, started_at, ended_at, ?, ? FROM steps
                             WHERE job_id=? AND step=?""", (now, reason, job_id, s))
                c.execute("DELETE FROM steps WHERE job_id=? AND step=?", (job_id, s))

    def step_history(self, job_id):
        return self.conn.execute("SELECT * FROM step_history WHERE job_id=? ORDER BY started_at", (job_id,)).fetchall()

    def steps(self, job_id):
        return self.conn.execute("SELECT * FROM steps WHERE job_id=? ORDER BY started_at", (job_id,)).fetchall()

    # evidence
    def add_evidence(self, job_id, **e):
        cols = ["claim", "value", "source", "record_ref", "field", "passage", "record_date", "date_basis",
                "retrieved_at", "raw_ref"]
        vals = [e.get(k) if k != "value" or e.get(k) is None else str(e[k]) for k in cols]
        with self.tx() as c:
            cur = c.execute(f"INSERT INTO evidence(job_id, {', '.join(cols)}) VALUES (?{',?' * len(cols)})",
                            (job_id, *vals))
            return cur.lastrowid

    def evidence(self, job_id):
        return self.conn.execute("SELECT * FROM evidence WHERE job_id=? ORDER BY evidence_id", (job_id,)).fetchall()

    # response cache plus ledger, written together
    def cached_response(self, job_id, call_key):
        return self.conn.execute("SELECT * FROM responses WHERE job_id=? AND call_key=?", (job_id, call_key)).fetchone()

    def supersede_responses(self, job_id, call_name):
        """Stop serving cached responses of one call, so a re-check asks again. The rows stay for the audit trail."""
        with self.tx() as c:
            c.execute("""UPDATE responses SET call_key = call_key || ':superseded:' || ?
                         WHERE job_id=? AND raw_ref LIKE ? AND call_key NOT LIKE '%:superseded:%'""",
                      (time.time(), job_id, f"{job_id}-{call_name}%"))

    def record_response(self, job_id, call_key, call, body, http_status, raw_ref, retrieved_at, cost, ms, status,
                        entry_id=None):
        """Cache a response and settle its ledger row in ONE transaction, so a kill can never leave a
        response without its cost, or a cost without its cached response."""
        with self.tx() as c:
            c.execute("""INSERT OR REPLACE INTO responses(job_id, call_key, body, http_status, raw_ref, retrieved_at)
                         VALUES (?,?,?,?,?,?)""", (job_id, call_key, json.dumps(body), http_status, raw_ref, retrieved_at))
            if entry_id:
                c.execute("UPDATE cost_ledger SET status=?, cost_inr=?, latency_ms=?, at=? WHERE entry_id=?",
                          (status, cost, ms, time.time(), entry_id))
            else:
                c.execute("INSERT INTO cost_ledger(job_id, call, status, cost_inr, latency_ms, at) VALUES (?,?,?,?,?,?)",
                          (job_id, call, status, cost, ms, time.time()))

    def log_cost(self, job_id, call, status, cost_inr, latency_ms):
        """Insert a ledger row; returns its entry_id."""
        with self.tx() as c:
            cur = c.execute("INSERT INTO cost_ledger(job_id, call, status, cost_inr, latency_ms, at) VALUES (?,?,?,?,?,?)",
                            (job_id, call, status, cost_inr, latency_ms, time.time()))
            return cur.lastrowid

    def settle_cost(self, entry_id, status, cost_inr, latency_ms):
        """Settle a write-ahead IN_FLIGHT row once the call's outcome is known."""
        with self.tx() as c:
            c.execute("UPDATE cost_ledger SET status=?, cost_inr=?, latency_ms=?, at=? WHERE entry_id=?",
                      (status, cost_inr, latency_ms, time.time(), entry_id))

    def job_cost(self, job_id):
        r = self.conn.execute("SELECT COALESCE(SUM(cost_inr),0) FROM cost_ledger WHERE job_id=?", (job_id,)).fetchone()
        return float(r[0])

    def ledger(self, job_id):
        return self.conn.execute("SELECT * FROM cost_ledger WHERE job_id=? ORDER BY entry_id", (job_id,)).fetchall()

    # actions
    def propose_action(self, action_key, job_id, action_type, payload, depends_on=None):
        """Insert once. The same key from any job is ignored, so a vendor is never onboarded twice."""
        with self.tx() as c:
            cur = c.execute("""INSERT OR IGNORE INTO actions(action_key, job_id, action_type, payload, payload_hash,
                               depends_on, status) VALUES (?,?,?,?,?,?, 'PENDING')""",
                            (action_key, job_id, action_type, json.dumps(payload), hash_obj(payload), depends_on))
            return cur.rowcount == 1

    def action(self, key):
        return self.conn.execute("SELECT * FROM actions WHERE action_key=?", (key,)).fetchone()

    def actions(self, status=None, job_id=None):
        q, args = "SELECT * FROM actions WHERE 1=1", []
        if status:
            q += " AND status=?"; args.append(status)
        if job_id:
            q += " AND job_id=?"; args.append(job_id)
        return self.conn.execute(q + " ORDER BY rowid", args).fetchall()

    def decide_action(self, key, approve, who, seen_hash):
        with self.tx() as c:
            cur = c.execute("""UPDATE actions SET status=?, decided_by=?, approved_hash=?, decided_at=?
                               WHERE action_key=? AND status='PENDING'""",
                            ("APPROVED" if approve else "REJECTED", who, seen_hash, time.time(), key))
            return cur.rowcount == 1

    def claim_action(self, key, owner, lease_seconds):
        """Take an APPROVED action, or an EXECUTING one whose lease has expired. Atomic."""
        now = time.time()
        with self.tx() as c:
            cur = c.execute("""UPDATE actions SET status='EXECUTING', owner=?, claimed_at=?
                               WHERE action_key=? AND (status='APPROVED'
                                 OR (status='EXECUTING' AND claimed_at < ?))""",
                            (owner, now, key, now - lease_seconds))
            return cur.rowcount == 1

    def finish_action(self, key, status, result):
        with self.tx() as c:
            c.execute("UPDATE actions SET status=?, done_at=?, result=? WHERE action_key=?",
                      (status, time.time(), json.dumps(result), key))

    def redact_job(self, job_id, fields, drop_responses=False):
        """Once a job is closed, mask personal fields everywhere the database holds them: the job's request,
        its row in every batch that contains it, and its action payloads. With drop_responses the cached
        API bodies are emptied too (their rows stay, so billed calls can still be counted)."""
        from .intake import plan
        from .privacy import mask_obj
        with self.tx() as c:
            row = c.execute("SELECT request FROM jobs WHERE job_id=?", (job_id,)).fetchone()
            if row:
                c.execute("UPDATE jobs SET request=? WHERE job_id=?",
                          (json.dumps(mask_obj(json.loads(row["request"]), fields)), job_id))
            for b in c.execute("SELECT batch_id, request FROM batches").fetchall():
                req = json.loads(b["request"])
                rows = req["vendors"] if "vendors" in req else [req.get("vendor")]
                mine = [j["row_index"] for j in plan(req, "")[1] if j["job_id"] == job_id]
                mine += [r["row_index"] for r in c.execute(
                    "SELECT row_index FROM jobs WHERE job_id=? AND batch_id=?", (job_id, b["batch_id"]))]
                if not mine:
                    continue
                rows = [mask_obj(r, fields) if i in mine else r for i, r in enumerate(rows)]
                req.update({"vendors": rows} if "vendors" in req else {"vendor": rows[0]})
                c.execute("UPDATE batches SET request=? WHERE batch_id=?", (json.dumps(req), b["batch_id"]))
            if drop_responses:
                c.execute("UPDATE responses SET body='null' WHERE job_id=?", (job_id,))
            for a in c.execute("SELECT action_key, payload FROM actions WHERE job_id=?", (job_id,)).fetchall():
                c.execute("UPDATE actions SET payload=? WHERE action_key=?",
                          (json.dumps(mask_obj(json.loads(a["payload"]), fields)), a["action_key"]))
