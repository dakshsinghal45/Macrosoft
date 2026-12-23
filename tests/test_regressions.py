"""Regression tests for bugs found in the December 2026 review.

Each test failed on the hackathon version (commit e5ea7e6) and passes now.
They reuse the fake API layer from test_pipeline.py; nothing here calls a live service.
"""
import json
import os
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

import pytest

import main as cli
from test_pipeline import (BANK, CIN_OK, G_AUTH, G_DOWN, G_OK, G_PROP, V, _console, _fraud_story, acts_by_type,  # noqa: F401
                           approve_all, env, finding)
from vc import report, review
from vc.actions import Executor, decide
from vc.sources.cashfree import CashfreeRegistry


def quiet(*_):
    pass


def db_text(cfg):
    """Everything readable in the SQLite file, as one string."""
    import sqlite3
    conn = sqlite3.connect(cfg["paths"]["db"])
    tables = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")]
    return "\n".join(str(row) for t in tables for row in conn.execute(f"SELECT * FROM {t}"))


# ---------------- screening ----------------

def test_proprietor_name_is_not_its_own_second_identifier(env):
    """For a proprietorship the GST legal name IS the person. It must not count as the 'company' match."""
    cfg, http, _, run = env
    _fraud_story(http, "RAMESH KUMAR", "Police in Pune said RAMESH KUMAR, a jeweller, was arrested for fraud.")
    _, [(_, v)] = run([V(name="Ramesh Kumar", gstin=G_PROP)])
    assert v["verdict"] == "CANNOT_VERIFY" and any("possible namesake" in m for m in v["missing"])


def test_proprietor_is_still_held_when_the_trade_name_is_in_the_story(env):
    cfg, http, _, run = env
    _fraud_story(http, "RAMESH KUMAR", "RAMESH KUMAR of Kumar Transport was arrested for fraud.")
    _, [(_, v)] = run([V(name="Ramesh Kumar", gstin=G_PROP)])
    assert v["verdict"] == "HOLD" and "kumar transport" in v["review"][0]


@pytest.mark.parametrize("snippet", ["Asha Verma joins law firm as first partner", "Asha Verma is not afraid of competition"])
def test_adverse_terms_do_not_match_inside_other_words(env, snippet):
    """'FIR' is inside 'firm' and 'first'; 'raid' is inside 'afraid'."""
    cfg, http, _, run = env
    http.search["Asha Verma"] = {"success": True, "results": [
        {"source": "news", "url": "https://news.example.in/ok", "title": "Business news", "snippet": snippet}]}
    _, [(_, v)] = run([V(name="Swiftline Ltd", gstin=G_OK, directors=["Asha Verma"])])
    assert v["verdict"] == "CLEARED"


@pytest.mark.parametrize("snippet", ["FIR filed against Asha Verma", "Asha Verma offices raided", "Asha Verma named in scams"])
def test_adverse_terms_still_match_inflected_forms(env, snippet):
    cfg, http, _, run = env
    http.search["Asha Verma"] = {"success": True, "results": [
        {"source": "news", "url": "https://news.example.in/bad", "title": "News", "snippet": snippet}]}
    _, [(_, v)] = run([V(name="Swiftline Ltd", gstin=G_OK, directors=["Asha Verma"])])
    assert v["verdict"] == "CANNOT_VERIFY"


def test_a_longer_name_is_not_a_match(env):
    cfg, http, _, run = env
    http.search["Asha Verma"] = {"success": True, "results": [
        {"source": "news", "url": "https://news.example.in/x", "title": "News", "snippet": "Asha Vermani arrested for fraud"}]}
    _, [(_, v)] = run([V(name="Swiftline Ltd", gstin=G_OK, directors=["Asha Verma"])])
    assert v["verdict"] == "CLEARED"


# ---------------- duplicates ----------------

def test_two_rows_without_vendor_ids_are_not_versions_of_each_other(env):
    cfg, _, _, run = env
    rows = [{"name": "Swiftline Ltd", "gstin": G_OK, "email": e} for e in ("a@teammate.test", "b@teammate.test")]
    store, out = run(rows)
    assert finding(store, cfg, out[1][0], "duplicate")[0]["outcome"] == "HOLD"


def test_same_vendor_id_without_a_request_id_is_not_a_new_version(env):
    cfg, _, _, run = env
    run([V(name="Swiftline Ltd", gstin=G_OK)], request_id=None)
    store, [(jid, _)] = run([V(name="Swiftline Ltd", gstin=G_OK, email="other@teammate.test")], request_id=None)
    assert finding(store, cfg, jid, "duplicate")[0]["outcome"] == "HOLD"


# ---------------- recovering from an outage or a bad key ----------------

def test_recheck_retries_a_registry_lookup_that_failed(env, monkeypatch):
    import test_pipeline
    cfg, _, build, run = env
    monkeypatch.setitem(test_pipeline.GST_DB, G_DOWN, test_pipeline.GST_DB[G_OK])
    store, [(jid, v)] = run([V(name="Swiftline Ltd", gstin=G_DOWN, directors=["Asha Verma"])])
    assert v["verdict"] == "CANNOT_VERIFY"
    monkeypatch.setattr(test_pipeline, "G_DOWN", "registry is back")
    _, pipe = build()
    assert pipe.recheck(jid)[1]["verdict"] == "CLEARED"


def test_rejected_credentials_are_not_cached(env, monkeypatch):
    import test_pipeline
    cfg, _, build, run = env
    monkeypatch.setitem(test_pipeline.GST_DB, G_AUTH, test_pipeline.GST_DB[G_OK])
    store, [(jid, v)] = run([V(name="Swiftline Ltd", gstin=G_AUTH, directors=["Asha Verma"])])
    assert v["verdict"] == "CANNOT_VERIFY"
    monkeypatch.setattr(test_pipeline, "G_AUTH", "key fixed")
    _, pipe = build()
    assert pipe.recheck(jid)[1]["verdict"] == "CLEARED"


# ---------------- personal data ----------------

def test_malformed_pan_is_masked_in_reasons(env):
    cfg, _, _, run = env
    store, [(jid, _)] = run([V(name="Swiftline Ltd", gstin=G_OK, pan="ABCDE12345")])
    assert "ABCDE12345" not in json.dumps(report.build(store, cfg, jid))


def test_closing_a_job_removes_bank_details_from_the_whole_database(env):
    cfg, _, _, run = env
    store, [(jid, _)] = run([V(name="Swiftline Ltd", gstin=G_OK, cin=CIN_OK, **BANK)])
    approve_all(store, cfg, jid)
    Executor(store, cfg, log=quiet).run_pending()
    assert store.job(jid)["status"] == "CLOSED"
    assert BANK["bank_account"] not in db_text(cfg) and BANK["ifsc"] not in db_text(cfg)


def test_closing_a_reviewed_job_removes_cached_registry_responses(env):
    cfg, _, _, run = env
    store, [(jid, _)] = run([V(name="Swiftline Ltd", gstin=G_OK)])            # no directors: CANNOT_VERIFY
    assert store.conn.execute("SELECT COUNT(*) FROM responses WHERE job_id=?", (jid,)).fetchone()[0] > 0
    review.close_job(store, cfg, jid, "daksh", "checked")
    assert store.conn.execute("SELECT COUNT(*) FROM responses WHERE job_id=? AND body!='null'", (jid,)).fetchone()[0] == 0


def test_closing_one_vendor_keeps_the_other_rows_of_its_batch(env):
    cfg, _, _, run = env
    store, out = run([V(name="Swiftline Ltd", gstin=G_OK, bank_account="111122223333"),
                      V(vendor_id="V2", name="Other", bank_account="444455556666")])
    review.close_job(store, cfg, out[0][0], "daksh", "checked")
    batch = store.conn.execute("SELECT request FROM batches").fetchone()[0]
    assert "111122223333" not in batch and "444455556666" in batch
    assert "444455556666" in store.job(out[1][0])["request"]


def test_console_request_file_is_deleted_once_saved(env, tmp_path):
    """The console writes the submitted form to disk so main.py can read it; that copy must not stay behind."""
    c = _console(env, tmp_path)
    spawned = []
    c._spawn = lambda args: spawned.append(args) or 1
    r = c.run_request({"request_id": "C1", "vendors": [V(name="Swiftline Ltd", gstin=G_OK, **BANK)]}, native_format=True)
    cfg, _, build, _ = env
    store, pipe = build()
    cli.cmd_run(store, pipe, cfg, cli.parse_args(spawned[0]), quiet)
    assert len(store.jobs()) == 1
    assert not os.path.exists(r["file"])


# ---------------- approvals and actions ----------------

def test_one_character_is_not_a_payload_hash(env):
    cfg, _, _, run = env
    store, [(jid, _)] = run([V(name="Swiftline Ltd", gstin=G_OK, cin=CIN_OK)])
    a = acts_by_type(store, jid)["ACTIVATE_VENDOR"]
    assert "hash" in decide(store, cfg, a["action_key"], True, "daksh", a["payload_hash"][:1])
    assert store.action(a["action_key"])["status"] == "PENDING"


def test_failed_activation_blocks_unapproved_dependents_and_closes(env):
    cfg, _, _, run = env
    store, [(jid, _)] = run([V(name="Swiftline Ltd", gstin=G_OK, cin=CIN_OK, **BANK)])
    a = acts_by_type(store, jid)["ACTIVATE_VENDOR"]
    decide(store, cfg, a["action_key"], True, "daksh", a["payload_hash"][:8])          # only activation approved
    json.dump([{"vendor_id": "V-X", "name": "Swiftline", "gstin": G_OK}], open(cfg["actions"]["vendor_master_path"], "w"))
    Executor(store, cfg, log=quiet).run_pending()
    assert {t: x["status"] for t, x in acts_by_type(store, jid).items()} == {
        "ACTIVATE_VENDOR": "FAILED", "ADD_PAYOUT_ACCOUNT": "BLOCKED", "SEND_ONBOARDING_EMAIL": "BLOCKED"}
    assert store.job(jid)["status"] == "CLOSED"


def test_fund_account_with_the_same_last_four_digits_is_not_reused(env, monkeypatch):
    from vc.payout import RazorpayX
    monkeypatch.setenv("RAZORPAY_KEY_ID", "rzp_test_abc")
    rp = RazorpayX(env[0], http=object())
    item = {"id": "fa_1", "bank_account": {"ifsc": "HDFC0001234", "account_number": "999999999012"}}
    monkeypatch.setattr(rp, "_req", lambda *a, **k: {"items": [item]})
    assert rp._find_fund_account("cont_1", "HDFC0001234", "123456789012") is None
    item["bank_account"]["account_number"] = "XXXXXXXX9012"                             # masked by the provider
    assert rp._find_fund_account("cont_1", "HDFC0001234", "123456789012")["id"] == "fa_1"


# ---------------- Cashfree adapter ----------------

@pytest.mark.parametrize("body,exists", [({"status": "ERROR", "message": "upstream down"}, None),
                                         ({"valid": False, "message": "GSTIN does not exist"}, False)])
def test_cashfree_error_is_not_read_as_not_registered(env, body, exists):
    from vc.caller import Resp

    class C:
        def call(self, *a, **k):
            return Resp(body, "r", "now", "u", 200)
    assert CashfreeRegistry(C(), env[0]).gstin("J", G_OK)["exists"] is exists


# ---------------- console: other websites must not be able to drive it ----------------

def _post(url, headers, body=b"{}"):
    try:
        return urllib.request.urlopen(urllib.request.Request(url, data=body, method="POST", headers=headers)).status
    except urllib.error.HTTPError as e:
        return e.code


def test_console_refuses_other_origins_and_hosts(env, tmp_path):
    from vc.web import make_handler
    c = _console(env, tmp_path)
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(c))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    port = httpd.server_address[1]
    url, js = f"http://127.0.0.1:{port}/api/execute", {"Content-Type": "application/json"}
    try:
        assert _post(url, {"Content-Type": "text/plain"}) == 415                        # what a cross-site form can send
        assert _post(url, {**js, "Origin": "https://evil.example"}) == 403
        assert _post(url, {**js, "Host": "evil.example"}) == 403                        # DNS rebinding
        assert _post(url, {**js, "Origin": f"http://127.0.0.1:{port}"}) == 200
        assert _post(url, {**js, "Host": f"localhost:{port}"}) == 200
        req = urllib.request.Request(f"http://127.0.0.1:{port}/api/approvals", headers={"Host": "evil.example"})
        with pytest.raises(urllib.error.HTTPError) as e:
            urllib.request.urlopen(req)
        assert e.value.code == 403
    finally:
        httpd.shutdown()


# ---------------- command line ----------------

@pytest.fixture
def cli_dir(tmp_path, monkeypatch):
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    monkeypatch.chdir(tmp_path)
    return ["--config", os.path.join(root, "config.toml")]


@pytest.mark.parametrize("args", [["report", "J-nope"], ["results", "B-nope"]])
def test_unknown_id_is_a_message_not_a_traceback(cli_dir, args, capsys):
    with pytest.raises(SystemExit) as e:
        cli.main(cli_dir + args)
    assert e.value.code == 1 and "no " in capsys.readouterr().out


def test_every_command_loads_dotenv(cli_dir, tmp_path, monkeypatch):
    monkeypatch.setenv("GST_API_KEY", "")
    monkeypatch.delenv("GST_API_KEY")
    (tmp_path / ".env").write_text("GST_API_KEY=from-dotenv\n")
    cli.main(cli_dir + ["jobs"])
    assert os.environ.pop("GST_API_KEY", None) == "from-dotenv"
