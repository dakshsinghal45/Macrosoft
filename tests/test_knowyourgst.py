"""KnowYourGST adapter and "no CIN source" behaviour, offline.

The fake responses follow the documented KnowYourGST response
(knowyourgst.com/gstin-search-api). Replace KYG_DOC_RECORD with the real
~/Downloads/gst_sample.json shape once it is captured.

Run: python3 -m pytest -q tests
"""
import json
import os
import sys
from urllib.parse import parse_qs, urlparse

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import main as cli  # noqa: E402
from vc import intake, match, report  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def make_gstin(state, pan, entity="1"):
    body = f"{state}{pan}{entity}Z"
    return next(body + c for c in match.B36 if match.gstin_checksum_ok(body + c))


G_PROP = make_gstin("08", "ABCPK6666S")
G_COMPANY = make_gstin("27", "AABCS9999K")
G_CANCELLED = make_gstin("29", "AAACC7777M")
G_BADREQ = make_gstin("07", "AAACX5555L")
G_ODD = make_gstin("24", "AAACN3333P")
G_FAKE = "27ZZZZZ9999Z1Z8"                       # used for the real not-found lookup on 22 Nov
CONTROL = "32AAAGM0289C1ZS"
LIVE_RECORD = json.load(open(os.path.join(ROOT, "tests/fixtures/knowyourgst_live_sample.json")))
LIVE_NOTFOUND = json.load(open(os.path.join(ROOT, "tests/fixtures/knowyourgst_live_notfound.json")))


def kyg_record(gstin, legal, trade, status="Active", entity="Private Limited Company"):
    """A record in the documented KnowYourGST shape (note the provider's own 'adress' spelling)."""
    return {"status_code": 1, "status": status, "registration-date": "02/07/2017", "business": "Service Provision",
            "adress": {"lg": "", "bname": "", "street": "MG Road", "bno": "12", "location": "Malviya Nagar",
                       "lt": "", "floor": "1st Floor", "state": "Rajasthan", "pincode": "302001", "city": "Jaipur"},
            "gstin": gstin, "dealer-type": "Regular", "trade-name": trade, "entity-type": entity,
            "pan": gstin[2:12], "legal-name": legal}


KYG_DB = {
    G_PROP: kyg_record(G_PROP, "RAMESH KUMAR", "Kumar Transport", entity="Proprietorship"),
    G_COMPANY: kyg_record(G_COMPANY, "SHREE RAM ROADWAYS PRIVATE LIMITED", "Shree Ram Roadways"),
    G_CANCELLED: kyg_record(G_CANCELLED, "CANCELLED CARRIERS LLP", "Cancelled Carriers", status="Cancelled",
                            entity="Limited Liability Partnership"),
}


class FakeResp:
    def __init__(self, code, body):
        self.status_code, self._b = code, body

    def json(self):
        return self._b


class FakeHTTP:
    """Answers KnowYourGST GETs and empty Crustdata searches; fails on anything else."""

    def __init__(self):
        self.calls = []
        self.gstn_down = False                   # when True, every lookup gets the not-found-or-outage error

    def request(self, method, url, headers=None, json=None, timeout=None):
        self.calls.append((method, url, headers, json))
        if "/developers/gstincall/" in url:
            assert method == "GET" and headers.get("passthrough") == "test-key"
            g = parse_qs(urlparse(url).query)["gstin"][0]
            if self.gstn_down or g == G_FAKE:
                return FakeResp(200, {**LIVE_NOTFOUND, "gstin": g})
            if g == CONTROL:
                return FakeResp(200, LIVE_RECORD)
            if g == G_BADREQ:
                return FakeResp(400, "Bad Request.")
            if g == G_ODD:
                return FakeResp(200, {"message": "something unexpected"})
            return FakeResp(200, KYG_DB[g])
        if url.endswith("/web/search/live"):
            return FakeResp(200, {"success": True, "results": [], "metadata": {"failed_pages": []}})
        raise AssertionError(f"unexpected call {method} {url}")


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("GST_API_KEY", "test-key")
    cfg = cli.load_cfg(os.path.join(ROOT, "config.toml"))
    assert cfg["sources"]["kyb"]["gst_provider"] == "knowyourgst"     # the shipped config uses the live source
    cfg["paths"] = {"db": str(tmp_path / "t.db"), "raw_dir": str(tmp_path / "raw"), "reports_dir": str(tmp_path / "rep")}
    cfg["actions"].update(outbox_dir=str(tmp_path / "outbox"), vendor_master_path=str(tmp_path / "vm.json"))
    cfg["limits"]["retry_backoff_seconds"] = 0
    cfg["screening"]["enabled"] = True                                # off in the shipped config, still tested
    json.dump([], open(tmp_path / "vm.json", "w"))
    http = FakeHTTP()

    def run(vendor):
        store, pipe = cli.build(cfg, http, log=lambda *_: None)
        pipe.kyb.c.sleep = lambda *_: None
        req = {"request_id": "K1", "vendor": {"vendor_id": "V1", "email": "ops@teammate.test", **vendor}}
        bid, jobs = intake.plan(req, cfg["_policy_version"])
        store.create_batch(bid, req, jobs)
        jid = jobs[0]["job_id"]
        return store, jid, pipe.run_job(jid)
    return cfg, http, run


def findings(store, cfg, jid, check):
    return [f for f in report.build(store, cfg, jid)["findings"] if f["check"] == check]


def test_documented_record_clears_a_proprietor_with_cited_fields(env):
    cfg, http, run = env
    store, jid, v = run({"name": "Ramesh Kumar", "gstin": G_PROP})
    assert v["verdict"] == "CLEARED", v
    # the legal name is cited by its exact KnowYourGST key, and the path resolves in the saved raw response
    src = findings(store, cfg, jid, "legal_name")[0]["sources"][1]
    raw = json.load(open(os.path.join(cfg["paths"]["raw_dir"], src["raw_ref"])))
    assert src["field"] == "legal-name" and raw["legal-name"] == "RAMESH KUMAR"
    # proprietorship comes from entity-type, so the proprietor is screened by the registry name
    assert "proprietor" in findings(store, cfg, jid, "screening")[0]["reason"]
    assert findings(store, cfg, jid, "cin_link")[0]["outcome"] == "NA"


def test_registration_date_is_converted_to_iso(env):
    cfg, _, run = env
    store, jid, _ = run({"name": "Ramesh Kumar", "gstin": G_PROP})
    ev = [e for e in store.evidence(jid) if e["claim"] == "gst.registration_date"][0]
    assert ev["value"] == "02/07/2017" and ev["record_date"] == "2017-07-02"


def test_address_city_is_kept_as_evidence(env):
    cfg, _, run = env
    store, jid, _ = run({"name": "Ramesh Kumar", "gstin": G_PROP})
    ev = {e["claim"]: e for e in store.evidence(jid)}
    assert ev["gst.city"]["value"] == "Jaipur" and ev["gst.city"]["field"] == "adress.city"
    assert ev["gst.locality"]["value"] == "Malviya Nagar" and ev["gst.locality"]["field"] == "adress.location"


def test_cancelled_gst_is_rejected(env):
    _, _, run = env
    _, _, v = run({"name": "Cancelled Carriers LLP", "gstin": G_CANCELLED, "directors": ["A Person"]})
    assert v["verdict"] == "REJECTED" and any("Cancelled" in r for r in v["reasons"])


def test_legal_name_mismatch_is_rejected(env):
    _, _, run = env
    _, _, v = run({"name": "Delhivery Ltd", "gstin": G_COMPANY, "directors": ["A Person"]})
    assert v["verdict"] == "REJECTED"


def test_bad_request_is_cannot_verify_and_not_billed(env):
    cfg, _, run = env
    store, jid, v = run({"name": "X Logistics", "gstin": G_BADREQ, "directors": ["A Person"]})
    assert v["verdict"] == "CANNOT_VERIFY"
    assert "HTTP 400" in findings(store, cfg, jid, "gst_found")[0]["reason"]
    assert sum(r["cost_inr"] for r in store.ledger(jid) if r["call"] == "kyb.gstin") == 0   # a 400 is not billed


def test_unexpected_200_body_is_never_a_rejection(env):
    cfg, _, run = env
    store, jid, v = run({"name": "North Star Cargo", "gstin": G_ODD, "directors": ["A Person"]})
    assert v["verdict"] == "CANNOT_VERIFY"
    assert "malformed response" in findings(store, cfg, jid, "gst_found")[0]["reason"]


def test_cin_without_a_live_source_is_cannot_verify_and_not_called(env):
    cfg, http, run = env
    store, jid, v = run({"name": "Shree Ram Roadways Pvt Ltd", "gstin": G_COMPANY,
                         "cin": "U63090DL2011PTC221234", "directors": ["A Person"]})
    assert v["verdict"] == "CANNOT_VERIFY"
    assert "no live cin source configured" in findings(store, cfg, jid, "cin_link")[0]["reason"]
    assert not any("/cin" in url for _, url, _, _ in http.calls)


def test_documented_sample_response_parses_exactly(tmp_path, monkeypatch):
    """The exact sample response from knowyourgst.com/gstin-search-api (fixture copied verbatim)."""
    from vc.sources.knowyourgst import KnowYourGST
    sample = json.load(open(os.path.join(ROOT, "tests/fixtures/knowyourgst_doc_sample.json")))

    class Caller:
        def call(self, job_id, name, cost, method, url, headers=None, body=None):
            assert method == "GET" and url.endswith("/developers/gstincall/?gstin=32AAAGM0289C1ZS")
            return type("R", (), {"body": sample})()
    monkeypatch.setenv("GST_API_KEY", "k")
    cfg = cli.load_cfg(os.path.join(ROOT, "config.toml"))
    r = KnowYourGST(Caller(), cfg).gstin("J1", "32AAAGM0289C1ZS")
    f = {k: v for k, v in r["fields"].items()}
    assert r["exists"] is True
    assert f["legal_name"] == ("Ministry of Railways", "legal-name")
    assert f["trade_name"] == ("INDIAN RAILWAYS", "trade-name")
    assert f["status"] == ("Active", "status")
    assert f["registration_date"] == ("02/07/2017", "registration-date")
    assert f["constitution"] == ("Government Department", "entity-type")
    assert f["locality"] == ("Trivandrum", "adress.location")
    assert match.check_gstin("32AAAGM0289C1ZS") == "valid"


def test_real_live_response_parses(monkeypatch):
    """The real response captured on 22 Nov 2026 (one live call), saved verbatim."""
    from vc.sources.knowyourgst import KnowYourGST
    live = json.load(open(os.path.join(ROOT, "tests/fixtures/knowyourgst_live_sample.json")))
    caller = type("C", (), {"call": lambda self, *a, **k: type("R", (), {"body": live})()})()
    monkeypatch.setenv("GST_API_KEY", "k")
    r = KnowYourGST(caller, cli.load_cfg(os.path.join(ROOT, "config.toml"))).gstin("J1", live["gstin"])
    assert r["exists"] is True and live["status_code"] == 1
    assert r["fields"]["legal_name"][0] == live["legal-name"]
    assert r["fields"]["city"] == (live["adress"]["city"], "adress.city")
    assert r["fields"]["locality"] == (live["adress"]["location"], "adress.location")


def test_status_code_other_than_1_is_cannot_verify_not_rejected(monkeypatch):
    from vc.sources.knowyourgst import KnowYourGST
    body = {"status_code": 0, "message": "No records found"}
    caller = type("C", (), {"call": lambda self, *a, **k: type("R", (), {"body": body})()})()
    monkeypatch.setenv("GST_API_KEY", "k")
    r = KnowYourGST(caller, cli.load_cfg(os.path.join(ROOT, "config.toml"))).gstin("J1", G_PROP)
    assert r["exists"] is None and "status_code 0" in r["reason"]


def _gst_calls(http):
    return [parse_qs(urlparse(u).query)["gstin"][0] for _, u, _, _ in http.calls if "gstincall" in u]


def test_not_found_with_registry_up_is_rejected_citing_both_lookups(env):
    cfg, http, run = env
    store, jid, v = run({"name": "Ghost Logistics", "gstin": G_FAKE, "directors": ["A Person"]})
    assert v["verdict"] == "REJECTED"
    f = findings(store, cfg, jid, "gst_found")[0]
    assert f["outcome"] == "FAIL" and "GSTN was responding" in f["reason"]
    assert {s["record_ref"] for s in f["sources"]} == {G_FAKE, CONTROL}          # both responses cited
    assert _gst_calls(http) == [G_FAKE, CONTROL]
    assert [r["call"] for r in store.ledger(jid) if r["call"].startswith("kyb")] == ["kyb.gstin", "kyb.gstin_control"]


def test_not_found_during_outage_is_cannot_verify(env):
    cfg, http, run = env
    http.gstn_down = True                                                       # control lookup fails too
    store, jid, v = run({"name": "Ghost Logistics", "gstin": G_FAKE, "directors": ["A Person"]})
    assert v["verdict"] == "CANNOT_VERIFY"
    assert "GSTN may be down" in findings(store, cfg, jid, "gst_found")[0]["reason"]


def test_not_found_without_control_is_cannot_verify_and_makes_one_call(env):
    cfg, http, run = env
    cfg["sources"]["knowyourgst"]["control_gstin"] = ""
    store, jid, v = run({"name": "Ghost Logistics", "gstin": G_FAKE, "directors": ["A Person"]})
    assert v["verdict"] == "CANNOT_VERIFY" and _gst_calls(http) == [G_FAKE]
