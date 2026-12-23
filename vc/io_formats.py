"""The organizer's input and output formats, as config, so the kickoff kit is a config edit.

    their request JSON --to_native()--> our request {"request_id", "vendors": [...]} --> pipeline
    store --build_results()--> our canonical results --to_output()--> their results JSON

Both mappings live in config.toml:

    [io.input]           where things are in THEIR request
    request_id = "request_id"          path to the request id
    vendors    = "vendors"             path to the list of vendor rows
    single_vendor = "vendor"           or a single vendor object at this path
    [io.input.vendor]    our field = path inside one of THEIR vendor rows
    gstin = "gstin"                    e.g. gstin = "tax.gst_number" for {"tax": {"gst_number": ...}}
    ...
    director_name = "name"             inside each director object, when directors are objects
    director_din  = "din"

    [io.output]
    dir     = "data/results"           one file per batch: <dir>/<batch_id>.json
    vendors = "results"                key holding the per-vendor list in THEIR output
    [io.output.batch]    their key = path into our batch summary
    [io.output.vendor]   their key = path into our canonical vendor result (see build_vendor_result)

Paths are dot-separated keys, e.g. "verdict.label" or "vendor.gstin". With the default
config both mappings are the identity, so our own request format keeps working.
Personal identifiers are masked in the output (it is built from the masked report).
"""
import json
import os
import time

from . import report

MISSING = object()


# ---------- dot paths ----------

def get_path(obj, path, default=None):
    """Read 'a.b.c' from nested dicts. Empty path returns obj itself."""
    if not path:
        return obj
    cur = obj
    for part in str(path).split("."):
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
        else:
            return default
    return cur


def set_path(obj, path, value):
    """Write 'a.b.c' into nested dicts, creating them as needed."""
    parts = str(path).split(".")
    cur = obj
    for part in parts[:-1]:
        cur = cur.setdefault(part, {})
    cur[parts[-1]] = value


# ---------- input ----------

def to_native(request, cfg):
    """Map THEIR request onto ours. Raises ValueError with a clear message if it cannot."""
    io = cfg.get("io", {}).get("input", {})
    if not isinstance(request, dict):
        raise ValueError("request must be a JSON object")
    rows = get_path(request, io.get("vendors", "vendors"), MISSING)
    if rows is MISSING:
        single = get_path(request, io.get("single_vendor", "vendor"), MISSING)   # one vendor instead of a list
        if single is MISSING:
            raise ValueError(f"request has no vendor list at '{io.get('vendors', 'vendors')}' "
                             f"and no single vendor at '{io.get('single_vendor', 'vendor')}' (see config [io.input])")
        rows = [single]
    if not isinstance(rows, list):
        raise ValueError(f"'{io.get('vendors', 'vendors')}' must be a list of vendor rows")

    fields = io.get("vendor", {})
    name_key, din_key = fields.get("director_name", "name"), fields.get("director_din", "din")
    out_rows = []
    for row in rows:
        if not fields:                                 # no mapping configured: rows are already ours
            out_rows.append(row)
            continue
        if not isinstance(row, dict):
            out_rows.append(row)                       # intake reports it as a bad row; never dropped
            continue
        v = {}
        for ours, theirs in fields.items():
            if ours in ("director_name", "director_din"):
                continue
            val = get_path(row, theirs, None)
            if val is not None:
                v[ours] = val
        if "directors" in v:
            v["directors"] = _directors(v["directors"], name_key, din_key)
        out_rows.append(v)
    return {"request_id": get_path(request, io.get("request_id", "request_id")), "vendors": out_rows}


def _directors(value, name_key, din_key):
    """Directors as names or objects; their key names become ours ("name", "din")."""
    items = value if isinstance(value, list) else [value]
    out = []
    for d in items:
        if isinstance(d, dict):
            out.append({"name": d.get(name_key), "din": d.get(din_key)})
        else:
            out.append(d)
    return out


# ---------- output ----------

def build_vendor_result(rep):
    """Our canonical result for one vendor, from the (already masked) report."""
    v = rep["verdict"] or {}
    return {
        "job_id": rep["job_id"],
        "row_index": rep["row_index"],
        "vendor": rep["vendor"],
        "verdict": {"code": v.get("verdict"), "label": v.get("label")},
        "status": rep["status"],
        "reasons": v.get("reasons", []),            # why REJECTED
        "review": v.get("review", []),              # what a person must look at
        "missing": v.get("missing", []),            # what could not be verified, and why
        "closed_by": (rep.get("review") or {}).get("closed_by"),
        "checks": [{"check": f["check"], "outcome": f["outcome"], "reason": f["reason"],
                    "sources": [_source(s) for s in f["sources"]]} for f in rep["findings"]],
        "actions": [{"type": a["action_type"], "key": a["action_key"], "status": a["status"]} for a in rep["actions"]],
        "cost_inr": rep["cost_inr"],
        "policy_version": rep["policy_version"],
    }


def _source(s):
    """One cited fact: which record, which field, what value, how it is dated."""
    return {k: s.get(k) for k in ("source", "record_ref", "field", "value", "passage", "record_date",
                                  "date_basis", "retrieved_at", "raw_ref") if s.get(k) is not None}


def build_results(store, cfg, batch_id):
    """Our canonical results for a whole batch."""
    vendors = [build_vendor_result(report.build(store, cfg, j["job_id"])) for j in store.jobs(batch_id=batch_id)]
    batch = store.conn.execute("SELECT request FROM batches WHERE batch_id=?", (batch_id,)).fetchone()
    req = json.loads(batch["request"]) if batch else {}
    return {"request_id": req.get("request_id"), "batch_id": batch_id,
            "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
            "total_cost_inr": round(sum(x["cost_inr"] for x in vendors), 2),
            "vendors": vendors}


def to_output(results, cfg):
    """Shape our canonical results into THEIR format. Default config = our format unchanged."""
    io = cfg.get("io", {}).get("output", {})
    batch_map, vendor_map = io.get("batch"), io.get("vendor")
    out = {}
    if batch_map:
        for theirs, ours in batch_map.items():
            set_path(out, theirs, get_path(results, ours))
    else:
        out = {k: v for k, v in results.items() if k != "vendors"}
    rows = []
    for r in results["vendors"]:
        if vendor_map:
            row = {}
            for theirs, ours in vendor_map.items():
                set_path(row, theirs, get_path(r, ours))
            rows.append(row)
        else:
            rows.append(r)
    set_path(out, io.get("vendors", "vendors"), rows)
    return out


def write_results(store, cfg, batch_id):
    """Write <io.output.dir>/<batch_id>.json atomically. Returns the path."""
    d = cfg.get("io", {}).get("output", {}).get("dir", "data/results")
    os.makedirs(d, exist_ok=True)
    path = os.path.join(d, f"{batch_id}.json")
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(to_output(build_results(store, cfg, batch_id), cfg), f, indent=2, ensure_ascii=False, default=str)
    os.replace(tmp, path)
    return path
