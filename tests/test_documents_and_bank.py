"""Document reading with Claude (faked), the cheque name check and the changed-bank-details check."""
import base64
import json
import os

import pytest
import requests

import main as cli
from test_pipeline import FakeResp, G_OK, G_PROP, V, _console, approve_all, env, finding  # noqa: F401
from vc import documents
from vc.actions import Executor


class FakeClaude:
    """Answers one Messages API call with the given fields."""

    def __init__(self, fields=None, status=200, stop="end_turn", expected=True, error=None):
        self.answer = json.dumps({"is_expected_document": expected, **(fields or {})})
        self.status, self.stop, self.error, self.sent = status, stop, error, None

    def post(self, url, headers=None, json=None, timeout=None):
        self.url, self.headers, self.sent = url, headers, json
        if self.error:
            raise self.error
        if self.status != 200:
            return FakeResp(self.status, {"type": "error", "error": {"message": "invalid key"}})
        return FakeResp(200, {"stop_reason": self.stop, "content": [{"type": "thinking", "thinking": ""},
                                                                    {"type": "text", "text": self.answer}]})


CERT = {"name": "SWIFTLINE LIMITED", "gstin": G_OK, "city": "Gurugram"}
CHEQUE = {"account_holder": "SWIFTLINE LIMITED", "bank_account": "1234 5678 9012", "ifsc": "hdfc0001234"}


@pytest.fixture
def ccfg(env, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-claude-key")
    return env[0]


# ---------------- reading ----------------

def test_certificate_fields_are_returned_and_request_is_well_formed(ccfg):
    fake = FakeClaude(CERT)
    r = documents.read(ccfg, "gst_certificate", b"%PDF-1.4", "application/pdf", fake)
    assert r["fields"] == CERT and r["warnings"] == []
    block = fake.sent["messages"][0]["content"][0]
    assert block["type"] == "document" and base64.b64decode(block["source"]["data"]) == b"%PDF-1.4"
    schema = fake.sent["output_config"]["format"]["schema"]
    assert schema["additionalProperties"] is False and set(schema["required"]) == set(schema["properties"])
    assert fake.headers["Authorization"] == "Bearer test-claude-key" and fake.headers["anthropic-version"]


def test_cheque_image_is_normalised(ccfg):
    fake = FakeClaude(CHEQUE)
    r = documents.read(ccfg, "cheque", b"img", "image/png", fake)
    assert r["fields"] == {"account_holder": "SWIFTLINE LIMITED", "bank_account": "123456789012", "ifsc": "HDFC0001234"}
    assert fake.sent["messages"][0]["content"][0]["type"] == "image"


def test_unreadable_and_misread_fields_are_flagged_not_guessed(ccfg):
    wrong = G_OK[:-1] + ("A" if G_OK[-1] != "A" else "B")
    r = documents.read(ccfg, "gst_certificate", b"x", "image/png", FakeClaude({**CERT, "gstin": wrong, "city": ""}))
    assert r["fields"]["city"] == "" and [w.split(":")[0] for w in r["warnings"]] == ["city", "gstin"]


@pytest.mark.parametrize("fake,text", [
    (FakeClaude(CERT, expected=False), "does not look like"),
    (FakeClaude(CERT, stop="max_tokens"), "did not finish"),
    (FakeClaude(CERT, stop="refusal"), "did not finish"),
    (FakeClaude({"name": "only one field"}), "expected format"),
    (FakeClaude(status=401), "HTTP 401"),
    (FakeClaude(error=requests.Timeout("slow")), "could not reach"),
])
def test_every_failure_is_a_clear_message(ccfg, fake, text):
    with pytest.raises(documents.ReadError, match=text):
        documents.read(ccfg, "gst_certificate", b"x", "image/png", fake)


@pytest.mark.parametrize("kind,data,media", [("passport", b"x", "image/png"), ("cheque", b"", "image/png"),
                                             ("cheque", b"x", "text/html"), ("cheque", b"x" * (8 * 1024 * 1024), "image/png")])
def test_bad_uploads_never_reach_the_api(ccfg, kind, data, media):
    fake = FakeClaude(CHEQUE)
    with pytest.raises(documents.ReadError):
        documents.read(ccfg, kind, data, media, fake)
    assert fake.sent is None


def test_without_a_key_the_message_says_what_to_do(env, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    with pytest.raises(documents.ReadError, match="ANTHROPIC_API_KEY is not set"):
        documents.read(env[0], "cheque", b"x", "image/png")


def test_console_reads_a_document_without_creating_a_job(env, ccfg, tmp_path, monkeypatch):
    c = _console(env, tmp_path)
    monkeypatch.setattr(documents.requests, "post", FakeClaude(CHEQUE).post)
    body = {"kind": "cheque", "media_type": "image/png", "data": base64.b64encode(b"img").decode()}
    assert c.read_document(body)["fields"]["ifsc"] == "HDFC0001234"
    assert c.read_document({**body, "data": "not base64!"})["ok"] is False
    assert c.store().jobs() == []


def test_cli_writes_a_request_file_that_runs(env, ccfg, tmp_path, monkeypatch, capsys):
    answers = iter([FakeClaude(CERT), FakeClaude(CHEQUE)])
    monkeypatch.setattr(documents.requests, "post", lambda *a, **k: next(answers).post(*a, **k))
    for name in ("cert.pdf", "cheque.jpg"):
        (tmp_path / name).write_bytes(b"x")
    out = tmp_path / "req.json"
    a = cli.parse_args(["read", "--gst-certificate", str(tmp_path / "cert.pdf"), "--cheque", str(tmp_path / "cheque.jpg"),
                        "--out", str(out)])
    cli.cmd_read(None, None, ccfg, a, print)
    assert "Check every field" in capsys.readouterr().out
    ccfg["screening"]["enabled"] = False
    store, [(_, v)] = env[3](json.load(open(out))["vendors"])
    assert v["verdict"] == "CLEARED"


# ---------------- bank name ----------------

BANK = {"bank_account": "123456789012", "ifsc": "HDFC0001234"}


@pytest.mark.parametrize("gstin,name,holder,outcome", [
    (G_OK, "Swiftline Ltd", "SWIFTLINE LTD", "PASS"),
    (G_OK, "Swiftline Ltd", "Rohan Mehta", "HOLD"),
    (G_PROP, "Ramesh Kumar", "Kumar Transport", "HOLD"),           # trade name only
    (G_OK, "Swiftline Ltd", None, "UNKNOWN"),
])
def test_account_holder_is_compared_with_the_gst_name(env, gstin, name, holder, outcome):
    cfg, _, _, run = env
    cfg["screening"]["enabled"] = False
    store, [(jid, v)] = run([V(name=name, gstin=gstin, account_holder=holder, **BANK)])
    assert finding(store, cfg, jid, "bank_name")[0]["outcome"] == outcome
    assert v["verdict"] == {"PASS": "CLEARED", "HOLD": "HOLD", "UNKNOWN": "CANNOT_VERIFY"}[outcome]


def test_no_bank_account_needs_no_name(env):
    cfg, _, _, run = env
    cfg["screening"]["enabled"] = False
    _, [(_, v)] = run([V(name="Swiftline Ltd", gstin=G_OK)])
    assert v["verdict"] == "CLEARED"


# ---------------- changed bank details ----------------

def test_known_vendor_with_a_new_bank_account_is_held(env):
    cfg, _, _, run = env
    cfg["screening"]["enabled"] = False
    store, [(jid, _)] = run([V(name="Swiftline Ltd", gstin=G_OK, **BANK)])
    approve_all(store, cfg, jid)
    Executor(store, cfg, log=lambda *_: None).run_pending()              # now in the vendor master, bank account hashed
    store, [(j2, v)] = run([V(name="Swiftline Ltd", gstin=G_OK, bank_account="999988887777", ifsc="SBIN0001234")], request_id="R2")
    f = finding(store, cfg, j2, "bank_change")
    assert v["verdict"] == "HOLD" and f[0]["outcome"] == "HOLD" and "ending 9012" in f[0]["reason"]
    assert "999988887777" not in json.dumps(f)
    store, [(j3, _)] = run([V(name="Swiftline Ltd", gstin=G_OK, **BANK)], request_id="R3")
    assert finding(store, cfg, j3, "bank_change") == []                   # same account: a duplicate, not a change


def test_shipped_config_matches_the_prd_scope():
    cfg = cli.load_cfg(os.path.join(cli.__file__.rsplit(os.sep, 1)[0], "config.toml"))
    assert not cfg["screening"]["enabled"] and not cfg["payout"]["enabled"]
    assert cfg["sources"]["kyb"]["cin_provider"] == "none" and "bank_name" in cfg["verdict"]["required"]
