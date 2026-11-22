"""Cost summary from the cost ledger: the measured numbers for the finance pitch.

Every external call writes a ledger row (vc/caller.py), including cached
replays (Rs 0) and timeouts that may have been billed. This module only reads
the ledger; it never estimates.

    python3 main.py costs
"""
from collections import defaultdict


def summary(store, cfg):
    """Aggregate cost per job, per verdict and per call type."""
    jobs = store.jobs()
    per_job = []
    by_call = defaultdict(lambda: {"calls": 0, "billed_calls": 0, "cost_inr": 0.0})
    for j in jobs:
        rows = store.ledger(j["job_id"])
        cost = sum(r["cost_inr"] for r in rows)
        per_job.append({"job_id": j["job_id"], "verdict": j["verdict"], "status": j["status"],
                        "cost_inr": round(cost, 2), "calls": len(rows)})
        for r in rows:
            c = by_call[r["call"]]
            c["calls"] += 1
            c["billed_calls"] += 1 if r["cost_inr"] > 0 else 0
            c["cost_inr"] += r["cost_inr"]

    decided = [x for x in per_job if x["verdict"]]
    cleared = [x for x in decided if x["verdict"] == "CLEARED"]
    total = sum(x["cost_inr"] for x in per_job)
    avg = lambda xs: round(sum(x["cost_inr"] for x in xs) / len(xs), 2) if xs else None  # noqa: E731

    price = cfg.get("finance", {}).get("price_inr_per_cleared_vendor")
    # Cost of clearing one vendor = everything spent (including rejected / held jobs) / vendors cleared.
    cost_per_cleared = round(total / len(cleared), 2) if cleared else None
    return {
        "jobs": len(per_job),
        "decided_jobs": len(decided),
        "cleared_jobs": len(cleared),
        "total_cost_inr": round(total, 2),
        "avg_cost_per_decided_job_inr": avg(decided),
        "cost_per_cleared_vendor_inr": cost_per_cleared,
        "price_inr_per_cleared_vendor": price,
        "gross_margin_per_cleared_vendor_inr": round(price - cost_per_cleared, 2) if price and cost_per_cleared is not None else None,
        "by_verdict": {v: {"jobs": len(xs), "avg_cost_inr": avg(xs)}
                       for v in sorted({x["verdict"] for x in decided})
                       for xs in [[x for x in decided if x["verdict"] == v]]},
        "by_call": {k: {**v, "cost_inr": round(v["cost_inr"], 2)} for k, v in sorted(by_call.items())},
        "per_job": per_job,
    }


def to_text(s):
    lines = [f"Jobs: {s['jobs']} ({s['decided_jobs']} decided, {s['cleared_jobs']} cleared)",
             f"Total measured cost: Rs {s['total_cost_inr']:.2f}",
             f"Average cost per decided job: {_rs(s['avg_cost_per_decided_job_inr'])}",
             f"Cost per cleared vendor (all spend / vendors cleared): {_rs(s['cost_per_cleared_vendor_inr'])}"]
    if s["price_inr_per_cleared_vendor"]:
        lines.append(f"Price per cleared vendor: Rs {s['price_inr_per_cleared_vendor']:.2f}   "
                     f"gross margin: {_rs(s['gross_margin_per_cleared_vendor_inr'])}")
    lines.append("By verdict:")
    for v, x in s["by_verdict"].items():
        lines.append(f"  {v:15} {x['jobs']:4} jobs   avg {_rs(x['avg_cost_inr'])}")
    lines.append("By call:")
    for k, x in s["by_call"].items():
        lines.append(f"  {k:24} {x['calls']:4} calls ({x['billed_calls']} billed)   Rs {x['cost_inr']:.2f}")
    return "\n".join(lines)


def _rs(v):
    return "n/a" if v is None else f"Rs {v:.2f}"
