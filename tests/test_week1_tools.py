"""gstinapi adapter, bank change acceptance, reading measurement and the retention limit for ignored approvals."""
import csv
import json
import os

import pytest

import main as cli
from test_documents_and_bank import BANK, CERT, CHEQUE, FakeClaude, ccfg  # noqa: F401
from test_pipeline import FakeResp, G_OK, V, acts_by_type, approve_all, env, finding  # noqa: F401
from test_regressions import db_text, quiet
from vc import intake, measure, report, review
from vc.actions import Executor, decide

NEW = {"bank_account": "999988887777", "ifsc": "SBIN0001234"}


# ---------------- gstinapi ----------------

class FakeGstinApi:
    def __init__(self, status, body):
        self.status, self.body = status, body

    def request(self, method, url, headers=None, json=None, timeout=None):
        assert url == f"https://gstinapi.com/api/get-taxpayer-info/{G_OK}" and headers == {"x-api-key": "k"}
        return FakeResp(self.status, self.body)


def tp(**kw):
    return {"taxpayer_data": {"status_code": 1, "gstin": G_OK, "name": "SWIFTLINE LIMITED", "status": "Active",
                              "constitution": "Public Limited Company", "registrationDate": "01/07/2017", **kw}}


def nope(msg):
    return {"taxpayer_data": {"status_code": 0, "error": {"error_cd": "X", "message": msg}}}


@pytest.mark.parametrize("status,body,verdict", [
    (200, tp(), "CLEARED"),
    (200, tp(status="Cancelled"), "REJECTED"),
    (200, nope("No records found"), "REJECTED"),
    (200, nope("GSTN servers are not responding"), "CANNOT_VERIFY"),
    (200, {"taxpayer_data": {"status_code": 0}}, "CANNOT_VERIFY"),
    (200, tp(gstin="27AAPFU0939F1ZV"), "CANNOT_VERIFY"),
    (200, {"unexpected": 1}, "CANNOT_VERIFY"),
    (404, {"message": "?"}, "CANNOT_VERIFY"),
    (402, {"success": False, "message": "Insufficient credits"}, "CANNOT_VERIFY"),
    (502, {"success": False, "message": "down"}, "CANNOT_VERIFY"),
])
def test_gstinapi_answers(env, monkeypatch, status, body, verdict):
    cfg = env[0]
    monkeypatch.setenv("GSTINAPI_KEY", "k")
    cfg["sources"]["kyb"]["gst_provider"] = "gstinapi"
    cfg["screening"]["enabled"] = False
    store, pipe = cli.build(cfg, FakeGstinApi(status, body), log=quiet)
    pipe.kyb.c.sleep = quiet
    bid, jobs = intake.plan({"request_id": "G", "vendors": [V(name="Swiftline Ltd", gstin=G_OK)]}, cfg["_policy_version"])
    store.create_batch(bid, {"vendors": [V(name="Swiftline Ltd", gstin=G_OK)]}, jobs)
    jid = jobs[0]["job_id"]
    assert pipe.run_job(jid)["verdict"] == verdict
    if verdict == "CLEARED":
        ev = next(e for e in store.evidence(jid) if e["claim"] == "gst.status")
        assert ev["field"] == "taxpayer_data.status"
        assert ev["record_date"] is None and "stored copy" in ev["date_basis"]          # never described as live
        assert store.job_cost(jid) == 0.5


# ---------------- accepting a changed bank account ----------------

def onboard_then_change(env, **change):
    cfg, _, _, run = env
    cfg["screening"]["enabled"] = False
    store, [(jid, _)] = run([V(name="Swiftline Ltd", gstin=G_OK, **BANK)])
    approve_all(store, cfg, jid)
    Executor(store, cfg, log=quiet).run_pending()
    store, [(j2, v)] = run([V(name="Swiftline Ltd", gstin=G_OK, **{**NEW, **change})], request_id="R2")
    assert v["verdict"] == "HOLD"
    return cfg, store, j2


def test_accepted_bank_change_updates_the_master_and_closes_the_job(env):
    cfg, store, jid = onboard_then_change(env)
    ok, msg = review.accept_bank_change(store, cfg, jid, "daksh", "called the number on file")
    assert ok and "ending 7777" in msg and NEW["bank_account"] not in msg
    text = open(cfg["actions"]["vendor_master_path"]).read()
    row = next(r for r in json.loads(text) if r.get("gstin") == G_OK)
    assert row["bank_account_last4"] == "7777" and NEW["bank_account"] not in text
    assert row["bank_changes"][0]["previous_last4"] == "9012" and row["bank_changes"][0]["by"] == "daksh"
    assert store.job(jid)["status"] == "CLOSED" and NEW["bank_account"] not in db_text(cfg)
    # the new account is now the known one, and the old one is the change
    run = env[3]
    store, [(a, _)] = run([V(name="Swiftline Ltd", gstin=G_OK, **NEW)], request_id="R3")
    store, [(b, _)] = run([V(name="Swiftline Ltd", gstin=G_OK, **BANK)], request_id="R4")
    assert finding(store, cfg, a, "bank_change") == [] and finding(store, cfg, b, "bank_change")


@pytest.mark.parametrize("by,note,why", [("stranger", "ok", "not an authorised"), ("daksh", "  ", "note is required")])
def test_bank_change_needs_a_reviewer_and_a_note(env, by, note, why):
    cfg, store, jid = onboard_then_change(env)
    before = open(cfg["actions"]["vendor_master_path"]).read()
    ok, msg = review.accept_bank_change(store, cfg, jid, by, note)
    assert not ok and why in msg
    assert open(cfg["actions"]["vendor_master_path"]).read() == before and store.job(jid)["status"] == "NEEDS_REVIEW"


def test_accepting_despite_a_different_name_is_recorded(env):
    cfg, store, jid = onboard_then_change(env, account_holder="Rohan Mehta")
    ok, msg = review.accept_bank_change(store, cfg, jid, "daksh", "called the number on file")
    assert ok and "WARNING" in msg and "Rohan Mehta" in msg
    assert "WARNING" in report.build(store, cfg, jid)["review"]["note"]


def test_only_a_bank_change_hold_can_be_accepted(env):
    cfg, _, _, run = env
    cfg["screening"]["enabled"] = False
    store, [(jid, _)] = run([V(name="Swiftline Ltd", gstin=G_OK, **BANK, account_holder="Rohan Mehta")])
    assert review.accept_bank_change(store, cfg, jid, "daksh", "ok") == (False, f"job {jid} was not held for a changed bank account")
    assert review.accept_bank_change(store, cfg, "J-none", "daksh", "ok")[0] is False


# ---------------- retention ----------------

def test_purge_closes_an_ignored_approval_but_not_an_approved_one(env):
    cfg, _, _, run = env
    cfg["screening"]["enabled"] = False
    store, [(old, _)] = run([V(name="Swiftline Ltd", gstin=G_OK, **BANK)])
    store.set_job(old, started_at=1.0)
    a = acts_by_type(store, old)["ACTIVATE_VENDOR"]
    decide(store, cfg, a["action_key"], True, "daksh", a["payload_hash"][:8])
    assert review.purge_stale(store, cfg) == [] and store.job(old)["status"] == "AWAITING_APPROVAL"
    with store.tx() as c:
        c.execute("UPDATE actions SET status='PENDING' WHERE action_key=?", (a["action_key"],))
    assert len(review.purge_stale(store, cfg)) == 1
    assert store.job(old)["status"] == "CLOSED" and BANK["bank_account"] not in db_text(cfg)
    assert {x["status"] for x in acts_by_type(store, old).values()} <= {"REJECTED", "BLOCKED"}
    assert not any(r.get("gstin") == G_OK for r in json.load(open(cfg["actions"]["vendor_master_path"])))
    report.build(store, cfg, old)


# ---------------- measuring Claude's reading ----------------

COLS = ["file", "kind", "name", "gstin", "city", "account_holder", "bank_account", "ifsc"]


def answers(tmp_path, rows):
    p = tmp_path / "answers.csv"
    with open(p, "w", newline="") as f:
        w = csv.DictWriter(f, COLS, restval="")
        w.writeheader()
        w.writerows(rows)
    for r in rows:
        (tmp_path / r["file"]).write_bytes(b"x")
    return str(p)


class Replies:
    def __init__(self, *fakes):
        self.fakes = list(fakes)

    def post(self, *a, **k):
        return self.fakes.pop(0).post(*a, **k)


def test_measure_separates_correct_blank_and_wrong(ccfg, tmp_path):
    path = answers(tmp_path, [{"file": "a.png", "kind": "gst_certificate", **CERT, "name": "Swiftline  Limited."},
                              {"file": "b.png", "kind": "cheque", **CHEQUE, "bank_account": "123456789013"},
                              {"file": "c.png", "kind": "cheque", **CHEQUE, "ifsc": ""}])
    s = measure.run(ccfg, path, Replies(FakeClaude({**CERT, "city": ""}), FakeClaude(CHEQUE), FakeClaude({**CHEQUE, "ifsc": ""})), log=quiet)
    assert (s["correct"], s["blank"], s["wrong"]) == (7, 1, 1)
    assert s["per_field"]["bank_account"] == {"correct": 1, "blank": 0, "wrong": 1}
    text = measure.to_text(s)
    assert "Too few to judge" in text and "b.png: bank_account is wrong" in text and "12345678901" not in text


def test_measure_counts_an_unread_document_as_blank_not_correct(ccfg, tmp_path):
    path = answers(tmp_path, [{"file": "a.png", "kind": "cheque"}])          # even when the right answer is blank
    s = measure.run(ccfg, path, FakeClaude(CHEQUE, status=500), log=quiet)
    assert (s["correct"], s["blank"], s["wrong"]) == (0, 3, 0) and "not read" in s["problems"][0]


def test_measure_reports_the_target_only_with_enough_documents(ccfg, tmp_path):
    path = answers(tmp_path, [{"file": f"{i}.png", "kind": "cheque", **CHEQUE} for i in range(20)])
    assert "95%: met" in measure.to_text(measure.run(ccfg, path, Replies(*[FakeClaude(CHEQUE)] * 20), log=quiet))


@pytest.mark.parametrize("text", ["", "file,kind\n", "file,kind\na.png,passport\n", "file,kind\na.png,cheque\n"])
def test_measure_explains_a_bad_answers_file(ccfg, tmp_path, text):
    (tmp_path / "answers.csv").write_text(text)
    with pytest.raises(ValueError):
        measure.run(ccfg, str(tmp_path / "answers.csv"), log=quiet)
