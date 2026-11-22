"""Cost summary (finance numbers come from the ledger, never estimates) and the run log file."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import main as cli  # noqa: E402
from vc import costs  # noqa: E402
from vc.runlog import make_logger  # noqa: E402
from vc.store import Store  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _job(store, jid, verdict, ledger):
    store.create_batch("B1", {}, [{"job_id": jid, "row_index": 0, "request": {"vendor": {}},
                                   "payload_hash": jid, "policy_version": "p"}])
    store.set_job(jid, verdict=verdict, status="CLOSED")
    for call, cost in ledger:
        store.log_cost(jid, call, "OK" if cost else "CACHED", cost, 10)


def test_cost_summary_uses_measured_ledger(tmp_path):
    cfg = cli.load_cfg(os.path.join(ROOT, "config.toml"))
    store = Store(str(tmp_path / "t.db"))
    _job(store, "J1", "CLEARED", [("kyb.gstin", 9.0), ("crustdata.web_search", 1.0)])
    _job(store, "J2", "REJECTED", [("kyb.gstin", 9.0)])
    _job(store, "J3", "CLEARED", [("kyb.gstin", 0.0)])          # cached replay costs nothing
    s = costs.summary(store, cfg)
    assert s["total_cost_inr"] == 19.0 and s["cleared_jobs"] == 2
    assert s["cost_per_cleared_vendor_inr"] == 9.5               # all spend, including the rejected job, per cleared vendor
    assert s["gross_margin_per_cleared_vendor_inr"] == cfg["finance"]["price_inr_per_cleared_vendor"] - 9.5
    assert s["by_call"]["kyb.gstin"] == {"calls": 3, "billed_calls": 2, "cost_inr": 18.0}
    assert "Cost per cleared vendor" in costs.to_text(s)


def test_run_log_appends_timestamped_lines(tmp_path):
    cfg = {"paths": {"log_file": str(tmp_path / "logs" / "run.log")}}
    printed = []
    log = make_logger(cfg, echo=printed.append)
    log("first", 1)
    log("second")
    lines = open(log.path).read().splitlines()
    assert printed == ["first 1", "second"]
    assert len(lines) == 2 and lines[0].endswith("first 1") and " pid=" in lines[0]


def test_cli_costs_and_jobs_on_empty_store(tmp_path, capsys):
    cfg_text = open(os.path.join(ROOT, "config.toml")).read()
    for key in ("db", "raw_dir", "reports_dir", "log_file"):
        start = cfg_text.index(f"\n{key} = ") + 1
        end = cfg_text.index("\n", start)
        cfg_text = cfg_text[:start] + f'{key} = "{tmp_path / key}"' + cfg_text[end:]
    p = tmp_path / "config.toml"
    p.write_text(cfg_text)
    cli.main(["--config", str(p), "costs"])
    cli.main(["--config", str(p), "jobs"])
    assert "Jobs: 0" in capsys.readouterr().out
