"""Builds the final report for a job: verdict, every reason with its source, cost.
Personal identifiers are masked in every report and printout.
"""
import json
import os

from .privacy import mask_obj


def build(store, cfg, job_id):
    job = store.job(job_id)
    req = json.loads(job["request"])
    mask = cfg["privacy"]["mask_fields"]
    ev = {e["evidence_id"]: dict(e) for e in store.evidence(job_id)}
    findings, verdict, review = [], None, None
    for st in store.steps(job_id):
        res = json.loads(st["result"]) if st["result"] else None
        if st["step"] == "verdict":
            verdict = res
        elif st["step"] == "review":                # a person (or the retention policy) closed the job
            review = res
        elif isinstance(res, list):
            findings += res
    for f in findings:
        f["sources"] = [mask_obj(ev[i], mask) for i in f.get("evidence", []) if i in ev]
    return {
        "job_id": job_id,
        "batch_id": job["batch_id"],
        "row_index": job["row_index"],
        "vendor": mask_obj(req["vendor"], mask),
        "verdict": verdict,
        "review": review,
        "findings": findings,
        "actions": [mask_obj({**dict(a), "payload": json.loads(a["payload"])}, mask) for a in store.actions(job_id=job_id)],
        "cost_inr": round(store.job_cost(job_id), 2),
        "cost_ledger": [dict(r) for r in store.ledger(job_id)],
        "status": job["status"],
        "policy_version": job["policy_version"][:12],
    }


def to_text(r):
    v = r["verdict"]
    lines = [f"Job {r['job_id']}  row {r['row_index']}  vendor: {r['vendor'].get('name')} ({r['vendor'].get('vendor_id')})",
             f"VERDICT: {v['label'] if v else 'not reached'}   status: {r['status']}"]
    if v:
        for x in v["reasons"]:
            lines.append(f"  reason: {x}")
        for x in v.get("review", []):
            lines.append(f"  needs review: {x}")
        for x in v["missing"]:
            lines.append(f"  cannot verify: {x}")
    if r.get("review"):
        lines.append(f"  closed by {r['review']['closed_by']}: {r['review']['note']}")
    lines.append("Checks:")
    for f in r["findings"]:
        lines.append(f"  [{f['outcome']:7}] {f['check']}: {f['reason']}")
        for s in f["sources"]:
            lines.append(f"      source: {s['source']} | record {s.get('record_ref') or '-'} | field {s['field']} = "
                         f"{s['value']!r} | record date {s['record_date'] or 'n/a'} ({s.get('date_basis')}) | "
                         f"retrieved {s['retrieved_at']}" + (f" | raw {s['raw_ref']}" if s.get("raw_ref") else ""))
            if s.get("passage"):
                lines.append(f"      passage: \"{s['passage'][:240]}\"")
    lines.append("Actions:")
    for a in r["actions"]:
        lines.append(f"  {a['action_type']} {a['action_key']}: {a['status']}")
    lines.append(f"Cost: Rs {r['cost_inr']:.2f} over {len(r['cost_ledger'])} ledger entries   policy {r['policy_version']}")
    return "\n".join(lines)


def save(cfg, r):
    os.makedirs(cfg["paths"]["reports_dir"], exist_ok=True)
    p = os.path.join(cfg["paths"]["reports_dir"], f"{r['job_id']}.json")
    tmp = p + ".tmp"
    with open(tmp, "w") as f:
        json.dump(r, f, indent=2, default=str)
    os.replace(tmp, p)
    return p
