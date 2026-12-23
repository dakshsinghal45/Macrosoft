"""Offline acceptance tests. A fake HTTP session stands in for the APIs
(mock data is allowed only in tests). Each test names the loophole it covers.

Fabricated records and news stories use fictional subjects ("Swiftline", "Kiran Testdirector").
Real names appear only in fixtures captured from live responses (tests/fixtures/), which the tests
use to check parsing and to show that forum posts are NOT treated as evidence.

Run: python3 -m pytest -q tests
"""
import json
import os
import shutil
import sys

import pytest
import requests
from urllib.parse import parse_qs, urlparse

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import main as cli  # noqa: E402
from vc import intake, io_formats, match, report, review  # noqa: E402
from vc.actions import Executor, decide  # noqa: E402
from vc.steps import screening  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def make_gstin(state, pan, entity="1"):
    body = f"{state}{pan}{entity}Z"
    for c in match.B36:
        if match.gstin_checksum_ok(body + c):
            return body + c


G_OK = make_gstin("06", "AAACD1234E")
G_OK_BRANCH = make_gstin("27", "AAACD1234E")      # same PAN, another state
G_OTHER = make_gstin("27", "AABCS9999K")
G_DOWN = make_gstin("07", "AAACX5555L")
G_CANCELLED = make_gstin("29", "AAACC7777M")
G_TRADE = make_gstin("09", "AAACT4444N")
G_NOSTATUS = make_gstin("24", "AAACN3333P")
G_404 = make_gstin("33", "AAACZ2222Q")
G_AUTH = make_gstin("32", "AAACY1111R")
G_PROP = make_gstin("08", "ABCPK6666S")
G_SLOW = make_gstin("10", "AAACW8888T")
CIN_OK = "U63090DL2011PLC221234"
CIN_NOSTATUS = "U63090DL2011PLC229999"

GST_DB = {
    G_OK: {"legal_name": "SWIFTLINE LIMITED", "trade_name": "Swiftline", "gst_in_status": "Active",
           "constitution_of_business": "Public Limited Company"},
    G_OTHER: {"legal_name": "SHREE RAM ROADWAYS PRIVATE LIMITED", "trade_name": "Shree Ram Roadways",
              "gst_in_status": "Active", "constitution_of_business": "Private Limited Company"},
    G_CANCELLED: {"legal_name": "CANCELLED CARRIERS LLP", "gst_in_status": "Cancelled",
                  "constitution_of_business": "Limited Liability Partnership"},
    G_TRADE: {"legal_name": "OM SAI FREIGHT SERVICES PRIVATE LIMITED", "trade_name": "Blue Dart Express",
              "gst_in_status": "Active", "constitution_of_business": "Private Limited Company"},
    G_NOSTATUS: {"legal_name": "NORTH STAR CARGO PRIVATE LIMITED", "constitution_of_business": "Private Limited Company"},
    G_PROP: {"legal_name": "RAMESH KUMAR", "trade_name": "Kumar Transport", "gst_in_status": "Active",
             "constitution_of_business": "Proprietorship"},
    G_SLOW: {"legal_name": "SLOW LANE LOGISTICS PRIVATE LIMITED", "gst_in_status": "Active",
             "constitution_of_business": "Private Limited Company"},
}


LIVE_RECORD = json.load(open(os.path.join(ROOT, "tests/fixtures/knowyourgst_live_sample.json")))
LIVE_NOTFOUND = json.load(open(os.path.join(ROOT, "tests/fixtures/knowyourgst_live_notfound.json")))


def kyg_body(gstin, rec):
    """A record in the exact shape of the live KnowYourGST response (tests/fixtures/knowyourgst_live_sample.json)."""
    body = {"status_code": 1, "gstin": gstin, "legal-name": rec["legal_name"], "pan": gstin[2:12],
            "dealer-type": "Regular", "registration-date": "01/07/2017", "entity-type": rec["constitution_of_business"],
            "business": "Supplier of Services", "adress": {"floor": "", "bno": "1", "bname": "", "street": "Main Road",
            "location": "Sector 1", "state": "Haryana", "lt": "", "lg": "", "pincode": "122001", "city": "Gurugram"}}
    if rec.get("trade_name"):
        body["trade-name"] = rec["trade_name"]
    if rec.get("gst_in_status"):
        body["status"] = rec["gst_in_status"]
    return body


def gstin_of(url):
    return parse_qs(urlparse(url).query)["gstin"][0]


def gst_calls(http):
    """GSTINs looked up, in order (KnowYourGST sends the GSTIN as a query parameter)."""
    return [gstin_of(u) for u, _ in http.calls if "/developers/gstincall/" in u]


class FakeResp:
    def __init__(self, code, body):
        self.status_code, self._b = code, body

    def json(self):
        if self._b is None:
            raise ValueError("no json")
        return self._b


class FakeHTTP:
    def __init__(self):
        self.calls = []
        self.search = {}          # director name -> response body or exception
        self.pages = {}           # url -> content

    def request(self, method, url, headers=None, json=None, timeout=None):
        self.calls.append((url, json))
        headers = headers or {}
        endpoint = "gstin" if "gstincall" in url else url.split("?")[0].rstrip("/").rsplit("/", 1)[-1]
        self.timeouts = getattr(self, "timeouts", []) + [(endpoint, timeout)]
        if "/developers/gstincall/" in url:                 # KnowYourGST, the live GST source
            assert method == "GET" and headers.get("passthrough") == "test-key"
            g = gstin_of(url)
            if g == G_DOWN:
                return FakeResp(503, {"message": "down"})
            if g == G_404:                                   # real not-found body (captured live 22 Nov)
                return FakeResp(200, {**LIVE_NOTFOUND, "gstin": g})
            if g == G_AUTH:
                return FakeResp(401, {"message": "invalid key"})
            if g == G_SLOW:
                raise requests.Timeout("slow")
            if g == LIVE_RECORD["gstin"]:                    # control lookup: the real captured record
                return FakeResp(200, LIVE_RECORD)
            return FakeResp(200, kyg_body(g, GST_DB[g]))
        if url.endswith("/cin"):
            c = json["cin"]
            rec = {"company_name": "SWIFTLINE LIMITED", "directors": [{"name": "Sahil Barua"}, {"name": "Kiran Testdirector"}]}
            if c == CIN_OK:
                rec["company_status"] = "Active"
            return FakeResp(200, {"status": "SUCCESS", "data": rec})
        if url.endswith("/web/search/live"):
            for name, body in self.search.items():
                if name in json["query"]:
                    if isinstance(body, Exception):
                        raise body
                    return FakeResp(200, body)
            return FakeResp(200, {"success": True, "results": [], "metadata": {"failed_pages": []}})
        if url.endswith("/web/enrich/live"):
            u = json["urls"][0]
            return FakeResp(200, [{"success": u in self.pages, "url": u, "content": self.pages.get(u)}])
        raise AssertionError(f"unexpected call {url}")


@pytest.fixture
def env(tmp_path, monkeypatch):
    cfg = cli.load_cfg(os.path.join(ROOT, "config.toml"))
    cfg["paths"] = {"db": str(tmp_path / "t.db"), "raw_dir": str(tmp_path / "raw"), "reports_dir": str(tmp_path / "rep")}
    cfg["actions"].update(outbox_dir=str(tmp_path / "outbox"), vendor_master_path=str(tmp_path / "vm.json"))
    cfg["limits"]["retry_backoff_seconds"] = 0
    monkeypatch.setenv("GST_API_KEY", "test-key")
    # GST uses the shipped config (KnowYourGST), faked in its live response shape. There is no live
    # company-registry (CIN) source, so CIN logic is tested on the documented Cashfree response shape.
    assert cfg["sources"]["kyb"]["gst_provider"] == "knowyourgst"
    cfg["sources"]["kyb"].update(cin_provider="cashfree")
    cfg["screening"]["enabled"] = cfg["payout"]["enabled"] = True     # off in the shipped config, still tested
    json.dump([{"vendor_id": "V-OLD-1", "name": "Shree Ram Roadways Pvt Ltd", "gstin": "XXOLD", "bank_account": "111"}],
              open(tmp_path / "vm.json", "w"))
    http = FakeHTTP()

    def build():
        store, pipe = cli.build(cfg, http, log=lambda *_: None)
        pipe.kyb.c.sleep = lambda *_: None
        return store, pipe

    def run(vendors, request_id="R1"):
        store, pipe = build()
        req = {"request_id": request_id, "vendors": vendors}
        bid, jobs = intake.plan(req, cfg["_policy_version"])
        store.create_batch(bid, req, jobs)
        out = []
        for j in jobs:
            pipe.run_job(j["job_id"])
            out.append((j["job_id"], json.loads(store.step(j["job_id"], "verdict")["result"])))
        return store, out
    return cfg, http, build, run


def V(**kw):
    base = {"vendor_id": "V1", "email": "ops@teammate.test"}
    if kw.get("bank_account"):
        base["account_holder"] = kw.get("name")                       # a cheque in the vendor's own name
    return {**base, **kw}


def finding(store, cfg, jid, check):
    return [f for f in report.build(store, cfg, jid)["findings"] if f["check"] == check]


# ---------------- core behaviour ----------------

def test_gstin_checksum():
    assert match.check_gstin("27AAPFU0939F1ZV") == "valid"
    assert match.check_gstin("27AAPFU0939F1ZX").startswith("malformed")
    assert match.check_gstin(None) == "missing"


def test_clean_company_cleared_with_resolvable_sources(env):
    cfg, http, build, run = env
    store, [(jid, v)] = run([V(name="Swiftline Ltd", gstin=G_OK, cin=CIN_OK)])
    assert v["verdict"] == "CLEARED", v
    ln = finding(store, cfg, jid, "legal_name")[0]
    raw = json.load(open(os.path.join(cfg["paths"]["raw_dir"], ln["sources"][1]["raw_ref"])))
    assert ln["sources"][1]["field"] == "legal-name" and raw["legal-name"] == "SWIFTLINE LIMITED"   # path resolves
    assert ln["sources"][0]["source"] == "request"                                                 # both sides cited
    assert ln["sources"][1]["date_basis"].startswith("live registry lookup")


# ---------------- loophole: verdict and input ----------------

def test_missing_gstin_is_not_malformed(env):
    cfg, _, _, run = env
    store, [(jid, v)] = run([V(name="Some Carrier")])
    assert v["verdict"] == "CANNOT_VERIFY"
    assert not [f for f in finding(store, cfg, jid, "input") if f["outcome"] == "FAIL"]


def test_malformed_gstin_rejected_without_spending(env):
    cfg, http, _, run = env
    store, [(jid, v)] = run([V(name="X", gstin="06AAACD1234E1Z0")])
    assert v["verdict"] == "REJECTED" and store.job_cost(jid) == 0 and not gst_calls(http)


def test_whitespace_and_case_normalised_once(env):
    _, http, _, run = env
    store, [(_, v)] = run([V(name="Swiftline Ltd", gstin=" " + G_OK.lower()[:5] + " " + G_OK[5:] + " ", cin=CIN_OK)])
    assert v["verdict"] == "CLEARED"
    assert gst_calls(http) and all(g == G_OK for g in gst_calls(http))


def test_bad_rows_reported_independently(env):
    cfg, _, _, run = env
    store, out = run(["not a dict", V(vendor_id=123, name=None, gstin=G_OK), V(vendor_id="V3", name="Swiftline Ltd", gstin=G_OK, cin=CIN_OK)])
    assert [o[1]["verdict"] for o in out] == ["CANNOT_VERIFY", "HOLD", "HOLD"]   # rows 2 and 3 share a GSTIN: both held
    with pytest.raises(ValueError):
        intake.plan({"vendors": []}, "p")


def test_screening_timeout_does_not_clear(env):
    cfg, http, _, run = env
    http.search["Sahil Barua"] = requests.Timeout("search slow")
    _, [(_, v)] = run([V(name="Swiftline Ltd", gstin=G_OK, cin=CIN_OK)])
    assert v["verdict"] == "CANNOT_VERIFY"


def test_trade_name_cannot_override_legal_name(env):
    _, _, _, run = env
    _, [(_, v)] = run([V(name="Blue Dart Express", gstin=G_TRADE, directors=["A Person"])])
    assert v["verdict"] == "HOLD" and "trade name" in v["review"][0]


def test_completely_different_legal_name_rejected(env):
    _, _, _, run = env
    _, [(_, v)] = run([V(name="Gati Kintetsu Express", gstin=G_OTHER, directors=["A Person"])])
    assert v["verdict"] == "REJECTED"


def test_missing_cin_status_does_not_clear(env):
    _, _, _, run = env
    _, [(_, v)] = run([V(name="Swiftline Ltd", gstin=G_OK, cin=CIN_NOSTATUS)])
    assert v["verdict"] == "CANNOT_VERIFY"


def test_gst_without_status_field_is_unknown(env):
    _, _, _, run = env
    _, [(_, v)] = run([V(name="North Star Cargo Pvt Ltd", gstin=G_NOSTATUS, directors=["A Person"])])
    assert v["verdict"] == "CANNOT_VERIFY"


def test_proprietor_screened_by_registry_name(env):
    cfg, http, _, run = env
    store, [(jid, v)] = run([V(name="Ramesh Kumar", gstin=G_PROP)])
    assert v["verdict"] == "CLEARED", v
    assert "proprietor" in finding(store, cfg, jid, "screening")[0]["reason"]


def test_unicode_names_and_distinguishing_words():
    assert match.normalise("दिल्लीवेरी लिमिटेड") != ""
    assert match.normalise("Acme Logistics India Pvt Ltd") != match.normalise("Acme Logistics Pvt Ltd")
    assert match.name_score("Acme", None) is None


def test_pan_mismatch_rejected_and_missing_pan_is_na(env):
    cfg, _, _, run = env
    store, [(j1, v1), (j2, v2)] = run([V(name="Swiftline Ltd", gstin=G_OK, pan="AAACD9999E", cin=CIN_OK),
                                        V(vendor_id="V2", name="Shree Ram Roadways", gstin=G_OTHER, directors=["A"])])
    assert v1["verdict"] == "REJECTED"
    assert finding(store, cfg, j2, "pan_consistency")[0]["outcome"] == "NA"


def test_gst_outage_keeps_cin_findings(env):
    cfg, _, _, run = env
    store, [(jid, v)] = run([V(name="Swiftline Ltd", gstin=G_DOWN, cin=CIN_OK)])
    assert v["verdict"] == "CANNOT_VERIFY"
    assert finding(store, cfg, jid, "cin_link")[0]["outcome"] == "PASS"


def test_duplicate_plus_mismatch_is_rejected_with_both_reasons(env):
    cfg, _, _, run = env
    json.dump([{"vendor_id": "V-9", "name": "Other", "gstin": G_OTHER}], open(cfg["actions"]["vendor_master_path"], "w"))
    _, [(_, v)] = run([V(name="Gati Kintetsu", gstin=G_OTHER)])
    assert v["verdict"] == "REJECTED" and v["review"]


# ---------------- loophole: sources and screening ----------------

def test_http_errors_are_typed_not_data(env):
    cfg, _, _, run = env
    store, [(j1, v1), (j2, v2)] = run([V(name="A", gstin=G_404), V(vendor_id="V2", name="B", gstin=G_AUTH)])
    assert v1["verdict"] == "REJECTED"          # registry says the GSTIN does not exist
    assert v2["verdict"] == "CANNOT_VERIFY"     # bad credentials are not 'not found'
    assert "credentials" in finding(store, cfg, j2, "gst_found")[0]["reason"]


def test_forum_rant_is_not_evidence(env):
    cfg, http, _, run = env
    http.search["Sahil Barua"] = json.load(open(os.path.join(ROOT, "tests/fixtures/search_forum_rant.json")))
    store, [(jid, v)] = run([V(name="Swiftline Ltd", gstin=G_OK, cin=CIN_OK)])
    assert v["verdict"] == "CLEARED"
    assert "ignored as not evidence" in finding(store, cfg, jid, "screening")[0]["reason"]


def article_html(text, published="2026-10-02"):
    """A fetched article as Crustdata returns it: full HTML, dated only by the page's own JSON-LD."""
    return (f'<html><head><script type="application/ld+json">{{"datePublished": "{published}T09:00:00+05:30"}}'
            f'</script></head><body><p>{text}</p></body></html>')


def _fraud_story(http, person, page_text, url="https://news.example.in/a"):
    # Live search results carry no date (Crustdata docs and live responses, 22 Nov); the date is in the article.
    http.search[person] = {"success": True, "results": [{"source": "news", "url": url, "position": 1,
                           "title": f"{person} arrested", "snippet": f"{person} arrested in fraud case"}],
                           "metadata": {"failed_pages": [], "empty_pages": [], "total_results": 1}}
    http.pages[url] = article_html(page_text)


def test_namesake_without_second_identifier_is_cannot_verify_with_fetched_passage(env):
    cfg, http, _, run = env
    _fraud_story(http, "Kiran Testdirector", "Police said Kiran Testdirector, a trader from Agra, was arrested for fraud on 1 October.")
    store, [(jid, v)] = run([V(name="Swiftline Ltd", gstin=G_OK, cin=CIN_OK)])
    assert v["verdict"] == "CANNOT_VERIFY" and any("possible namesake" in m for m in v["missing"])
    src = [s for f in finding(store, cfg, jid, "screening") for s in f["sources"] if s.get("passage")][0]
    assert "trader from Agra" in src["passage"] and src["record_date"] == "2026-10-02"


@pytest.mark.parametrize("outcome,verdict", [("HOLD", "HOLD"), ("PASS", "CLEARED")])
def test_namesake_outcome_is_a_config_choice(env, outcome, verdict):
    cfg, http, _, run = env
    cfg["screening"]["namesake_outcome"] = outcome
    _fraud_story(http, "Kiran Testdirector", "Police said Kiran Testdirector, a trader from Agra, was arrested for fraud.")
    store, [(jid, v)] = run([V(name="Swiftline Ltd", gstin=G_OK, cin=CIN_OK)])
    assert v["verdict"] == verdict
    assert any("possible namesake" in f["reason"] for f in finding(store, cfg, jid, "screening"))


def test_company_named_in_story_is_held(env):
    cfg, http, _, run = env
    _fraud_story(http, "Kiran Testdirector", "Kiran Testdirector, co-founder of Swiftline, was named in a fraud complaint.")
    _, [(_, v)] = run([V(name="Swiftline Ltd", gstin=G_OK, cin=CIN_OK)])
    assert v["verdict"] == "HOLD" and "company 'swiftline'" in v["review"][0]


def test_din_in_story_is_held(env):
    cfg, http, _, run = env
    _fraud_story(http, "Asha Verma", "Asha Verma (DIN 01234567) was arrested for fraud by the EOW.")
    _, [(_, v)] = run([V(name="Swiftline Ltd", gstin=G_OK, directors=[{"name": "Asha Verma", "din": "0123 4567"}])])
    assert v["verdict"] == "HOLD" and "DIN 01234567" in v["review"][0]


def test_city_in_story_is_held_but_not_inside_another_word(env):
    cfg, http, _, run = env
    _fraud_story(http, "Asha Verma", "Asha Verma of Agra was arrested for fraud.")
    _, [(_, v)] = run([V(name="Swiftline Ltd", gstin=G_OK, city="Agra", directors=["Asha Verma"])])
    assert v["verdict"] == "HOLD" and "city Agra" in v["review"][0]
    ids = {"company": [], "cities": ["Agra"]}
    assert screening.second_identifiers_in("asha verma met mr agrawal", {"name": "Asha Verma"}, ids, ["city"]) == []


def test_malformed_din_is_reported_not_guessed(env):
    cfg, _, _, run = env
    store, [(jid, v)] = run([V(name="Swiftline Ltd", gstin=G_OK, directors=[{"name": "Asha Verma", "din": "12AB"}])])
    assert v["verdict"] == "CANNOT_VERIFY"
    assert "not 8 digits" in finding(store, cfg, jid, "input")[0]["reason"]


def test_partial_search_and_director_cap_are_not_silent(env):
    cfg, http, _, run = env
    cfg["screening"]["max_directors"] = 1
    _, [(_, v)] = run([V(name="Swiftline Ltd", gstin=G_OK, cin=CIN_OK)])
    assert v["verdict"] == "CANNOT_VERIFY" and any("NOT screened" in m for m in v["missing"])


def test_expired_articles_ignored(env):
    cfg, http, _, run = env
    http.search["Kiran Testdirector"] = {"success": True, "results": [{"source": "news", "url": "https://n.in/x",
                                  "title": "Kiran Testdirector fraud", "snippet": "Kiran Testdirector Swiftline fraud"}]}
    http.pages["https://n.in/x"] = article_html("Kiran Testdirector of Swiftline in fraud case.", published="2010-01-01")
    _, [(_, v)] = run([V(name="Swiftline Ltd", gstin=G_OK, cin=CIN_OK)])
    assert v["verdict"] == "CLEARED"


# ---------------- loophole: duplicates, approvals, recovery ----------------

def test_missing_master_is_not_a_clean_check(env):
    cfg, _, _, run = env
    os.remove(cfg["actions"]["vendor_master_path"])
    _, [(_, v)] = run([V(name="Swiftline Ltd", gstin=G_OK, cin=CIN_OK)])
    assert v["verdict"] == "CANNOT_VERIFY"


def test_branch_registration_is_not_duplicate(env):
    cfg, _, _, run = env
    json.dump([{"vendor_id": "V-HQ", "name": "Swiftline Limited", "gstin": G_OK_BRANCH}], open(cfg["actions"]["vendor_master_path"], "w"))
    store, [(jid, v)] = run([V(name="Swiftline Ltd", gstin=G_OK, cin=CIN_OK)])
    assert v["verdict"] == "CLEARED" and "related registration" in finding(store, cfg, jid, "duplicate_note")[0]["reason"]


def test_corrected_resubmission_is_a_new_job(env):
    cfg, _, _, run = env
    store, [(j1, v1)] = run([V(name="Wrong Name Co", gstin=G_OK, cin=CIN_OK)])
    store, [(j2, v2)] = run([V(name="Swiftline Ltd", gstin=G_OK, cin=CIN_OK)])
    assert j1 != j2 and v1["verdict"] == "REJECTED" and v2["verdict"] == "CLEARED"
    store, [(j3, _)] = run([V(name="Swiftline Ltd", gstin=G_OK, cin=CIN_OK)])
    assert j3 == j2                                   # identical resubmission reuses the job


def test_two_jobs_cannot_onboard_one_vendor(env):
    cfg, _, _, run = env
    store, [(j1, _)] = run([V(name="Swiftline Ltd", gstin=G_OK, cin=CIN_OK)], request_id="R1")
    store, [(j2, v2)] = run([V(vendor_id="V77", name="Swiftline Ltd", gstin=G_OK, cin=CIN_OK)], request_id="R2")
    assert v2["verdict"] == "HOLD"                    # flagged as duplicate of job 1
    assert len(store.actions(job_id=j1)) == 2 and not store.actions(job_id=j2)


def test_batch_rows_survive_a_kill_between_vendors(env):
    cfg, http, build, _ = env
    store, pipe = build()
    req = {"request_id": "RB", "vendors": [V(name="Swiftline Ltd", gstin=G_OK, cin=CIN_OK),
                                           V(vendor_id="V2", name="Shree Ram Roadways", gstin=G_OTHER, directors=["A"])]}
    bid, jobs = intake.plan(req, cfg["_policy_version"])
    store.create_batch(bid, req, jobs)
    pipe.run_job(jobs[0]["job_id"])                   # killed before row 2
    assert [j["job_id"] for j in store.jobs(("NEW", "RUNNING"))] == [jobs[1]["job_id"]]


def test_kill_after_response_does_not_rebill_and_nothing_repeats(env):
    cfg, http, build, _ = env
    store, pipe = build()
    req = {"request_id": "RK", "vendor": V(name="Swiftline Ltd", gstin=G_OK, cin=CIN_OK)}
    bid, jobs = intake.plan(req, cfg["_policy_version"])
    store.create_batch(bid, req, jobs)
    jid = jobs[0]["job_id"]
    orig = pipe.gst

    def killed(job_id, v):
        orig(job_id, v)                               # response arrived and was cached
        raise KeyboardInterrupt("killed on stage")
    pipe.gst = killed
    with pytest.raises(KeyboardInterrupt):
        pipe.run_job(jid)
    store2, pipe2 = build()
    pipe2.run_job(jid)
    assert len(gst_calls(http)) == 1
    assert sum(r["cost_inr"] for r in store2.ledger(jid) if r["call"] == "kyb.gstin") == cfg["costs"]["gstin_lookup"]

    acts = store2.actions("PENDING", jid)
    assert len(acts) == 2
    act = [a for a in acts if a["action_type"] == "ACTIVATE_VENDOR"][0]
    mail = [a for a in acts if a["action_type"] == "SEND_ONBOARDING_EMAIL"][0]
    assert "not an authorised" in decide(store2, cfg, act["action_key"], True, "mallory", act["payload_hash"][:8])
    assert "hash does not match" in decide(store2, cfg, act["action_key"], True, "daksh", "deadbeef")
    decide(store2, cfg, mail["action_key"], True, "daksh", mail["payload_hash"][:8])
    ex = Executor(store2, cfg, log=lambda *_: None, owner="w1")
    ex.run_pending()
    assert store2.action(mail["action_key"])["status"] == "APPROVED"     # waits for activation
    decide(store2, cfg, act["action_key"], True, "daksh", act["payload_hash"][:8])
    store2.claim_action(act["action_key"], "w1", 60)                    # worker w1 dies mid-action
    Executor(store2, cfg, log=lambda *_: None, owner="w2").run_pending()
    assert store2.action(act["action_key"])["status"] == "EXECUTING"    # w2 respects w1's live lease
    store2.conn.execute("UPDATE actions SET claimed_at=0 WHERE action_key=?", (act["action_key"],))
    Executor(store2, cfg, log=lambda *_: None, owner="w2").run_pending()
    Executor(store2, cfg, log=lambda *_: None, owner="w2").run_pending()
    assert len(os.listdir(cfg["actions"]["outbox_dir"])) == 1
    assert sum(1 for m in json.load(open(cfg["actions"]["vendor_master_path"])) if m.get("gstin") == G_OK) == 1
    assert store2.job(jid)["status"] == "CLOSED"


def test_rejected_activation_blocks_email_and_closes_job(env):
    cfg, _, _, run = env
    store, [(jid, _)] = run([V(name="Swiftline Ltd", gstin=G_OK, cin=CIN_OK)])
    acts = {a["action_type"]: a for a in store.actions(job_id=jid)}
    a = acts["ACTIVATE_VENDOR"]
    decide(store, cfg, a["action_key"], False, "daksh", a["payload_hash"][:8])
    assert store.action(acts["SEND_ONBOARDING_EMAIL"]["action_key"])["status"] == "BLOCKED"
    assert store.job(jid)["status"] == "CLOSED"


def test_payload_changed_after_approval_is_refused(env):
    cfg, _, _, run = env
    store, [(jid, _)] = run([V(name="Swiftline Ltd", gstin=G_OK, cin=CIN_OK, bank_account="999")])
    a = [x for x in store.actions(job_id=jid) if x["action_type"] == "ACTIVATE_VENDOR"][0]
    decide(store, cfg, a["action_key"], True, "daksh", a["payload_hash"][:8])
    store.conn.execute("UPDATE actions SET payload=? WHERE action_key=?",
                       (a["payload"].replace("999", "000"), a["action_key"]))
    Executor(store, cfg, log=lambda *_: None).run_pending()
    assert store.action(a["action_key"])["status"] == "FAILED"


# ---------------- loophole: time, cost, privacy ----------------

def test_cost_limit_stops_calls(env):
    cfg, http, _, run = env
    cfg["limits"]["max_cost_inr_per_job"] = 5.0
    _, [(_, v)] = run([V(name="Swiftline Ltd", gstin=G_OK)])
    assert v["verdict"] == "CANNOT_VERIFY" and not gst_calls(http)


def test_timeouts_are_billed_conservatively(env):
    cfg, _, _, run = env
    store, [(jid, _)] = run([V(name="Slow Lane Logistics", gstin=G_SLOW)])
    maybe = [r for r in store.ledger(jid) if r["status"] == "ERROR_MAYBE_BILLED"]
    assert maybe and all(r["cost_inr"] == cfg["costs"]["gstin_lookup"] for r in maybe)


def test_policy_change_redecides_without_rebilling(env):
    cfg, http, build, run = env
    store, pipe = build()
    req = {"request_id": "RP", "vendor": V(name="Swiftline Ltd", gstin=G_OK, cin=CIN_OK)}
    bid, jobs = intake.plan(req, cfg["_policy_version"])
    store.create_batch(bid, req, jobs)
    jid = jobs[0]["job_id"]
    orig = pipe.verdict
    pipe.verdict = lambda f: (_ for _ in ()).throw(KeyboardInterrupt())
    with pytest.raises(KeyboardInterrupt):
        pipe.run_job(jid)
    cfg["_policy_version"] = "changed"
    cfg["matching"]["name_match_clear"] = 0.99
    store2, pipe2 = build()
    v = pipe2.run_job(jid)
    assert store2.job(jid)["policy_version"] == "changed" and v["verdict"] in ("CLEARED", "CANNOT_VERIFY")
    assert len(gst_calls(http)) == 1


def test_personal_fields_masked_in_reports_and_after_close(env):
    cfg, _, _, run = env
    store, [(jid, _)] = run([V(name="Swiftline Ltd", gstin=G_OK, cin=CIN_OK, pan="AAACD1234E", bank_account="123456789012")])
    text = json.dumps(report.build(store, cfg, jid))
    assert "123456789012" not in text and "AAACD1234E" not in text.replace(G_OK, "")
    for a in store.actions(job_id=jid):
        decide(store, cfg, a["action_key"], True, "daksh", a["payload_hash"][:8])
    Executor(store, cfg, log=lambda *_: None).run_pending()
    assert "123456789012" not in store.job(jid)["request"]


# ---------------- payout bank account (irreversible, test mode only) ----------------

BANK = {"bank_account": "123456789012", "ifsc": "HDFC0001234"}


def approve_all(store, cfg, jid):
    for a in store.actions("PENDING", jid):
        decide(store, cfg, a["action_key"], True, "daksh", a["payload_hash"][:8])


def acts_by_type(store, jid):
    return {a["action_type"]: a for a in store.actions(job_id=jid)}


def test_payout_waits_for_approval_and_activation_then_runs_once(env):
    cfg, _, _, run = env
    store, [(jid, v)] = run([V(name="Swiftline Ltd", gstin=G_OK, cin=CIN_OK, **BANK)])
    acts = acts_by_type(store, jid)
    assert v["verdict"] == "CLEARED" and set(acts) == {"ACTIVATE_VENDOR", "ADD_PAYOUT_ACCOUNT", "SEND_ONBOARDING_EMAIL"}
    assert acts["ADD_PAYOUT_ACCOUNT"]["depends_on"] == acts["ACTIVATE_VENDOR"]["action_key"]
    Executor(store, cfg, log=lambda *_: None).run_pending()
    assert store.action(acts["ADD_PAYOUT_ACCOUNT"]["action_key"])["status"] == "PENDING"   # nothing runs unapproved
    approve_all(store, cfg, jid)
    for _ in range(3):                                                                     # repeated runs repeat nothing
        Executor(store, cfg, log=lambda *_: None).run_pending()
    pay = store.action(acts["ADD_PAYOUT_ACCOUNT"]["action_key"])
    assert pay["status"] == "DONE" and json.loads(pay["result"])["provider"] == "outbox"
    files = os.listdir(cfg["actions"]["outbox_dir"])
    assert len(files) == 2                                                                 # payout request + email
    text = open(os.path.join(cfg["actions"]["outbox_dir"], pay["action_key"] + ".json")).read()
    assert "123456789012" not in text and "9012" in text                                  # bank account masked


def test_payout_needs_both_account_and_ifsc(env):
    cfg, _, _, run = env
    store, [(jid, _)] = run([V(name="Swiftline Ltd", gstin=G_OK, cin=CIN_OK, bank_account="123456789012")])
    assert "ADD_PAYOUT_ACCOUNT" not in acts_by_type(store, jid)
    assert "IFSC" in json.loads(store.step(jid, "propose")["result"])["notes"][0]


def test_rejected_activation_blocks_payout(env):
    cfg, _, _, run = env
    store, [(jid, _)] = run([V(name="Swiftline Ltd", gstin=G_OK, cin=CIN_OK, **BANK)])
    a = acts_by_type(store, jid)["ACTIVATE_VENDOR"]
    decide(store, cfg, a["action_key"], False, "daksh", a["payload_hash"][:8])
    assert store.action(acts_by_type(store, jid)["ADD_PAYOUT_ACCOUNT"]["action_key"])["status"] == "BLOCKED"


class FakeRazorpayX:
    """Stateful fake of the RazorpayX contacts and fund_accounts endpoints."""

    def __init__(self, drop_first_fund_account_reply=False):
        self.contacts, self.fund_accounts, self.calls = [], [], []
        self.drop = drop_first_fund_account_reply

    def request(self, method, url, auth=None, params=None, json=None, timeout=None):
        path = url.split("/v1")[1]
        self.calls.append((method, path))
        if (method, path) == ("GET", "/contacts"):
            return FakeResp(200, {"items": [c for c in self.contacts if c["reference_id"] == params["reference_id"]]})
        if (method, path) == ("POST", "/contacts"):
            c = {"id": f"cont_{len(self.contacts) + 1}", **json}
            self.contacts.append(c)
            return FakeResp(201, c)
        if (method, path) == ("GET", "/fund_accounts"):
            return FakeResp(200, {"items": [f for f in self.fund_accounts if f["contact_id"] == params["contact_id"]]})
        if (method, path) == ("POST", "/fund_accounts"):
            fa = {"id": f"fa_{len(self.fund_accounts) + 1}", **json}
            self.fund_accounts.append(fa)                       # created on the provider side...
            if self.drop:
                self.drop = False
                raise requests.Timeout("reply lost")             # ...but the reply never arrives
            return FakeResp(201, fa)
        raise AssertionError(f"unexpected {method} {path}")


def _approved_payout(env, monkeypatch, key_id):
    cfg, _, _, run = env
    cfg["payout"]["provider"] = "razorpayx"
    monkeypatch.setenv("RAZORPAY_KEY_ID", key_id)
    monkeypatch.setenv("RAZORPAY_KEY_SECRET", "secret")
    store, [(jid, _)] = run([V(name="Swiftline Ltd", gstin=G_OK, cin=CIN_OK, **BANK)])
    approve_all(store, cfg, jid)
    return cfg, store, acts_by_type(store, jid)["ADD_PAYOUT_ACCOUNT"]["action_key"]


def test_razorpayx_lost_reply_is_reconciled_not_duplicated(env, monkeypatch):
    cfg, store, key = _approved_payout(env, monkeypatch, "rzp_test_abc")
    rzp = FakeRazorpayX(drop_first_fund_account_reply=True)
    for _ in range(2):
        Executor(store, cfg, log=lambda *_: None, http=rzp).run_pending()
    res = json.loads(store.action(key)["result"])
    assert store.action(key)["status"] == "DONE" and res["mode"] == "test"
    assert len(rzp.contacts) == 1 and len(rzp.fund_accounts) == 1          # the retry found it, did not re-create
    assert rzp.contacts[0]["reference_id"] == key
    assert "123456789012" not in json.dumps(res)


def test_razorpayx_live_key_is_refused(env, monkeypatch):
    cfg, store, key = _approved_payout(env, monkeypatch, "rzp_live_abc")
    rzp = FakeRazorpayX()
    for _ in range(2):
        Executor(store, cfg, log=lambda *_: None, http=rzp).run_pending()
    assert store.action(key)["status"] == "FAILED" and "not a test key" in json.loads(store.action(key)["result"])["reason"]
    assert rzp.calls == []


# ---------------- privacy: vendor master and jobs that never close ----------------

def _activate(store, cfg, jid):
    approve_all(store, cfg, jid)
    for _ in range(2):
        Executor(store, cfg, log=lambda *_: None).run_pending()


def test_vendor_master_stores_no_plain_bank_details(env):
    cfg, _, _, run = env
    store, [(jid, _)] = run([V(name="Swiftline Ltd", gstin=G_OK, cin=CIN_OK, pan="AAACD1234E", **BANK)])
    _activate(store, cfg, jid)
    text = open(cfg["actions"]["vendor_master_path"]).read()
    row = [m for m in json.loads(text) if m.get("gstin") == G_OK][0]
    assert "123456789012" not in text and "HDFC0001234" not in text and "AAACD1234E\"" not in text
    assert row["bank_account_hash"].startswith("hmac-sha256:") and row["bank_account_last4"] == "9012"
    key_file = os.path.join(os.path.dirname(cfg["paths"]["db"]), "master_hash.key")
    assert oct(os.stat(key_file).st_mode & 0o777) == "0o600"


def test_hashed_bank_account_is_still_caught_as_duplicate(env):
    cfg, _, _, run = env
    store, [(j1, _)] = run([V(name="Swiftline Ltd", gstin=G_OK, cin=CIN_OK, **BANK)], request_id="R1")
    _activate(store, cfg, j1)
    store, [(j2, v2)] = run([V(vendor_id="V9", name="Ramesh Kumar", gstin=G_PROP, **BANK)], request_id="R2")
    dup = finding(store, cfg, j2, "duplicate")[0]
    assert v2["verdict"] == "HOLD" and "same bank_account" in dup["reason"]
    assert any(s["field"].endswith("bank_account_hash") for s in dup["sources"])


def test_close_reviewed_job_redacts_and_purges(env):
    cfg, _, _, run = env
    store, [(jid, v)] = run([V(name="North Star Cargo Pvt Ltd", gstin=G_NOSTATUS, directors=["A Person"], **BANK)])
    assert v["verdict"] == "CANNOT_VERIFY" and store.job(jid)["status"] == "NEEDS_REVIEW"
    assert "123456789012" in store.job(jid)["request"]                       # held data before closing
    assert any(f.startswith(jid) for f in os.listdir(cfg["paths"]["raw_dir"]))
    assert "not an authorised" in review.close_job(store, cfg, jid, "mallory", "ok")
    assert "note is required" in review.close_job(store, cfg, jid, "daksh", "  ")
    assert "CLOSED by daksh" in review.close_job(store, cfg, jid, "daksh", "spoke to vendor; not onboarding")
    assert store.job(jid)["status"] == "CLOSED" and store.job(jid)["verdict"] == "CANNOT_VERIFY"
    assert "123456789012" not in store.job(jid)["request"]
    assert not any(f.startswith(jid) for f in os.listdir(cfg["paths"]["raw_dir"]))
    assert report.build(store, cfg, jid)["review"]["closed_by"] == "daksh"


def test_close_refuses_jobs_that_close_through_actions(env):
    cfg, _, _, run = env
    store, [(jid, _)] = run([V(name="Swiftline Ltd", gstin=G_OK, cin=CIN_OK)])
    assert "only NEEDS_REVIEW" in review.close_job(store, cfg, jid, "daksh", "done")
    assert store.job(jid)["status"] == "AWAITING_APPROVAL"


def test_retention_purge_closes_only_stale_review_jobs(env):
    cfg, _, _, run = env
    store, [(old, _), (new, _)] = run([V(name="North Star Cargo Pvt Ltd", gstin=G_NOSTATUS, directors=["A"], **BANK),
                                       V(vendor_id="V2", name="Some Carrier")])
    store.set_job(old, started_at=0)                                       # started long ago
    msgs = review.purge_stale(store, cfg)
    assert len(msgs) == 1 and store.job(old)["status"] == "CLOSED" and store.job(new)["status"] == "NEEDS_REVIEW"
    assert report.build(store, cfg, old)["review"]["closed_by"] == "retention-policy"
    assert "123456789012" not in store.job(old)["request"]


# ---------------- screening against real Crustdata response shapes (captured live 22 Nov) ----------------

LIVE_SEARCH = json.load(open(os.path.join(ROOT, "tests/fixtures/crustdata_live_news_search.json")))
LIVE_FETCH = json.load(open(os.path.join(ROOT, "tests/fixtures/crustdata_live_fetch_trimmed.json")))


def test_article_date_and_text_from_real_fetch():
    from vc.sources import article
    dates = [article.published_date(p["content"]) for p in LIVE_FETCH]
    assert dates == [("2025-04-11", "JSON-LD datePublished"), ("2021-06-17", "JSON-LD datePublished")]
    text = article.html_to_text(LIVE_FETCH[0]["content"])
    assert "Sahil Barua" in text.title() or "sahil barua" in text.lower()
    assert "<" not in text and "color:red" not in text                  # tags and styles stripped


def test_live_search_shape_is_parsed_and_sends_news_only_without_start_date(env):
    cfg, http, _, run = env
    http.search["Sahil Barua"] = LIVE_SEARCH                            # real results: neutral news, no adverse terms
    store, [(jid, v)] = run([V(name="Swiftline Ltd", gstin=G_OK, cin=CIN_OK)])
    assert v["verdict"] == "CLEARED"
    bodies = [b for u, b in http.calls if u.endswith("/web/search/live")]
    assert bodies and all(b["sources"] == ["news"] and "start_date" not in b for b in bodies)


def _redirect_story(http, person, html, date_note=""):
    url = "https://www.google.com/goto?url=CAESfakeRedirectToken"
    http.search[person] = {"success": True, "results": [{"source": "news", "url": url, "position": 1,
                           "title": f"{person} arrested", "snippet": f"{person} arrested in fraud case"}],
                           "metadata": {"failed_pages": [], "empty_pages": [], "total_results": 1}}
    http.pages[url] = html
    return url


def test_news_behind_google_redirect_is_evidence_dated_from_the_article(env):
    cfg, http, _, run = env
    html = ('<html><head><script type="application/ld+json">{"datePublished": "2026-10-05T10:00:00+05:30"}</script>'
            '</head><body><p>Kiran Testdirector, co-founder of Swiftline, was arrested in a fraud case.</p></body></html>')
    _redirect_story(http, "Kiran Testdirector", html)
    store, [(jid, v)] = run([V(name="Swiftline Ltd", gstin=G_OK, cin=CIN_OK)])
    assert v["verdict"] == "HOLD"                                        # not ignored for being a google.com link
    src = [s for f in finding(store, cfg, jid, "screening") for s in f["sources"] if s.get("passage")][0]
    assert src["record_date"] == "2026-10-05" and "JSON-LD datePublished" in src["date_basis"]
    assert "<p>" not in src["passage"] and "co-founder of Swiftline" in src["passage"]


def test_article_older_than_lookback_is_outside_the_window(env):
    cfg, http, _, run = env
    html = ('<html><head><meta property="article:published_time" content="2015-01-01T00:00:00Z"></head>'
            '<body>Kiran Testdirector of Swiftline named in fraud case.</body></html>')
    _redirect_story(http, "Kiran Testdirector", html)
    store, [(jid, v)] = run([V(name="Swiftline Ltd", gstin=G_OK, cin=CIN_OK)])
    assert v["verdict"] == "CLEARED"
    assert any("outside the window" in f["reason"] for f in finding(store, cfg, jid, "screening"))


def test_direct_social_domain_is_still_ignored_even_if_labelled_news(env):
    cfg, http, _, run = env
    http.search["Kiran Testdirector"] = {"success": True, "results": [{"source": "news", "url": "https://www.facebook.com/x",
                                    "title": "Kiran Testdirector fraud", "snippet": "Kiran Testdirector Swiftline fraud"}]}
    store, [(jid, v)] = run([V(name="Swiftline Ltd", gstin=G_OK, cin=CIN_OK)])
    assert v["verdict"] == "CLEARED"
    assert any("ignored as not evidence" in f["reason"] for f in finding(store, cfg, jid, "screening"))


def test_each_source_uses_its_own_timeout(env):
    cfg, http, _, run = env
    run([V(name="Swiftline Ltd", gstin=G_OK, cin=CIN_OK)])
    by = dict(http.timeouts)
    assert by["gstin"] == cfg["limits"]["call_timeout_seconds"]                 # GST: 20 s default
    assert by["live"] == cfg["sources"]["crustdata"]["timeout_seconds"]         # Crustdata search: its own, longer limit


# ---------------- batch result file (config [io.output]) ----------------

def test_results_file_default_format_is_sourced_and_masked(env, tmp_path):
    cfg, _, _, run = env
    cfg["io"]["output"]["dir"] = str(tmp_path / "results")
    store, [(jid, _), (j2, _)] = run([V(name="Swiftline Ltd", gstin=G_OK, cin=CIN_OK, **BANK),
                                      V(vendor_id="V2", name="X", gstin="06AAACD1234E1Z0")])
    batch_id = store.job(jid)["batch_id"]
    out = json.load(open(io_formats.write_results(store, cfg, batch_id)))
    assert out["request_id"] == "R1" and out["batch_id"] == batch_id and len(out["vendors"]) == 2
    first = out["vendors"][0]
    assert first["verdict"] == {"code": "CLEARED", "label": "CLEARED"}
    legal = [c for c in first["checks"] if c["check"] == "legal_name"][0]
    assert any(s["field"] == "legal-name" and s.get("record_date") for s in legal["sources"])   # field + date
    assert out["vendors"][1]["verdict"]["label"] == "REJECTED" and out["vendors"][1]["reasons"]
    assert "123456789012" not in json.dumps(out)                                              # masked
    assert out["total_cost_inr"] == round(sum(v["cost_inr"] for v in out["vendors"]), 2)


def test_results_file_can_be_reshaped_for_the_kit(env, tmp_path):
    cfg, _, _, run = env
    cfg["io"]["output"] = {"dir": str(tmp_path / "r"), "vendors": "data.results",
                           "batch": {"requestId": "request_id", "cost": "total_cost_inr"},
                           "vendor": {"carrier_id": "vendor.vendor_id", "decision": "verdict.label",
                                      "why.rejected": "reasons", "why.unverified": "missing", "evidence": "checks"}}
    store, [(jid, _)] = run([V(name="Swiftline Ltd", gstin=G_OK, cin=CIN_OK)])
    out = json.load(open(io_formats.write_results(store, cfg, store.job(jid)["batch_id"])))
    row = out["data"]["results"][0]
    assert out["requestId"] == "R1" and set(row) == {"carrier_id", "decision", "why", "evidence"}
    assert row["carrier_id"] == "V1" and row["decision"] == "CLEARED" and row["evidence"]


def test_sample_vendor_master_is_labelled_in_every_check_that_uses_it(env):
    cfg, _, _, run = env
    shutil.copy(os.path.join(ROOT, "requests/vendor_master.sample.json"), cfg["actions"]["vendor_master_path"])
    store, [(jid, _)] = run([V(name="Swiftline Ltd", gstin=G_OK, cin=CIN_OK)])
    for check in ("duplicate", "lookalike"):
        assert "SAMPLE vendor master" in finding(store, cfg, jid, check)[0]["reason"]


def test_shipped_sample_request_uses_a_valid_gstin_for_its_real_company():
    req = json.load(open(os.path.join(ROOT, "requests/sample.json")))
    v101 = [v for v in req["vendors"] if v["vendor_id"] == "V-101"][0]
    assert match.check_gstin(v101["gstin"]) == "valid" and v101["gstin"] == "06AAPCS9575E1ZR"


def test_kill_while_a_call_is_in_flight_leaves_a_conservative_ledger_row(env):
    cfg, http, build, _ = env
    store, pipe = build()
    req = {"request_id": "RF", "vendor": V(name="Swiftline Ltd", gstin=G_OK, cin=CIN_OK)}
    bid, jobs = intake.plan(req, cfg["_policy_version"])
    store.create_batch(bid, req, jobs)
    jid = jobs[0]["job_id"]
    real = http.request

    def killed_mid_call(method, url, **kw):
        if "gstincall" in url:
            raise KeyboardInterrupt("killed while the GST request was in flight")
        return real(method, url, **kw)
    http.request = killed_mid_call
    with pytest.raises(KeyboardInterrupt):
        pipe.run_job(jid)
    rows = [dict(r) for r in store.ledger(jid)]
    assert [(r["call"], r["status"], r["cost_inr"]) for r in rows] == [("kyb.gstin", "IN_FLIGHT", cfg["costs"]["gstin_lookup"])]
    http.request = real                                            # restart
    store2, pipe2 = build()
    assert pipe2.run_job(jid)["verdict"] == "CLEARED"
    statuses = [r["status"] for r in store2.ledger(jid) if r["call"] == "kyb.gstin"]
    assert statuses == ["IN_FLIGHT", "OK"]                         # the maybe-billed attempt stays on the books


# ---------------- reviewer console backend (vc/web.py) ----------------

def _console(env, tmp_path):
    from vc.web import Console
    cfg = env[0]
    cfg["paths"]["log_file"] = str(tmp_path / "logs" / "run.log")
    cfg["io"]["output"]["dir"] = str(tmp_path / "results")
    return Console(cfg, os.path.join(ROOT, "config.toml"))


def test_console_views_match_the_store(env, tmp_path):
    cfg, _, _, run = env
    c = _console(env, tmp_path)
    store, [(jid, v)] = run([V(name="Swiftline Ltd", gstin=G_OK, cin=CIN_OK, **BANK)])
    o = c.overview()
    assert o["kpis"]["cleared"] == 1 and o["kpis"]["rebilled"] == 0 and o["rows"][0]["job_id"] == jid
    j = c.job(jid)
    spans = [i for i in j["trace"]["items"] if i["kind"] == "span"]
    assert round(sum(s["cost"] for s in spans), 2) == j["report"]["cost_inr"]          # each ledger row counted once
    assert "123456789012" not in json.dumps(c.approvals())                              # payloads masked
    assert c.search("swiftline")[0]["job_id"] == jid


def test_console_approval_is_the_same_gate_as_the_cli(env, tmp_path):
    cfg, _, _, run = env
    c = _console(env, tmp_path)
    store, [(jid, _)] = run([V(name="Swiftline Ltd", gstin=G_OK, cin=CIN_OK)])
    act = [a for a in c.approvals()["actions"] if a["type"] == "ACTIVATE_VENDOR"][0]
    assert not c.decide(act["key"], {"decision": "approve", "by": "daksh", "hash": "dead"})["ok"]
    assert not c.decide(act["key"], {"decision": "approve", "by": "mallory", "hash": act["hash"][:4]})["ok"]
    for a in c.approvals()["actions"]:
        assert c.decide(a["key"], {"decision": "approve", "by": "daksh", "hash": a["hash"][:4]})["ok"]
    first, second = c.execute(), c.execute()
    assert len(first["ran"]) == 2 and second["ran"] == [] and "none repeated" in second["log"][-1]


def test_console_reset_archives_and_never_touches_the_vendor_master(env, tmp_path):
    cfg, _, _, run = env
    c = _console(env, tmp_path)
    run([V(name="Swiftline Ltd", gstin=G_OK, cin=CIN_OK)])
    master_before = open(cfg["actions"]["vendor_master_path"]).read()
    assert not c.reset({})["ok"]                                                      # must type RESET
    r = c.reset({"confirm": "RESET"})
    assert r["ok"] and os.path.exists(os.path.join(r["archived_to"], "t.db"))
    assert open(cfg["actions"]["vendor_master_path"]).read() == master_before


def test_console_http_serves_api_and_blocks_path_traversal(env, tmp_path):
    import threading
    import urllib.error
    import urllib.request
    from http.server import ThreadingHTTPServer
    from vc.web import make_handler
    cfg, _, _, run = env
    c = _console(env, tmp_path)
    run([V(name="Swiftline Ltd", gstin=G_OK, cin=CIN_OK)])
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(c))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{httpd.server_address[1]}"
    try:
        assert json.load(urllib.request.urlopen(base + "/api/overview"))["kpis"]["cleared"] == 1
        assert b"Vendor Clearance" in urllib.request.urlopen(base + "/console").read()
        with pytest.raises(urllib.error.HTTPError) as e:
            urllib.request.urlopen(base + "/..%2fconfig.toml")
        assert e.value.code == 404
        bad = urllib.request.Request(base + "/api/execute", data=b"{not json", method="POST",
                                     headers={"Content-Type": "application/json", "Content-Length": "9"})
        with pytest.raises(urllib.error.HTTPError) as e:
            urllib.request.urlopen(bad)
        assert e.value.code == 400
    finally:
        httpd.shutdown()


def test_recheck_after_loading_the_vendor_master_reuses_cached_responses(env):
    cfg, http, build, run = env
    master = cfg["actions"]["vendor_master_path"]
    saved = open(master).read()
    os.remove(master)
    store, [(jid, v)] = run([V(name="Swiftline Ltd", gstin=G_OK, cin=CIN_OK)])
    assert v["verdict"] == "CANNOT_VERIFY" and store.job(jid)["status"] == "NEEDS_REVIEW"
    billed_before = [dict(r) for r in store.ledger(jid) if r["cost_inr"] > 0]
    calls_before = len(http.calls)
    open(master, "w").write(saved)                                   # the missing data arrives
    store, pipe = build()
    before, after = pipe.recheck(jid)
    assert (before, after["verdict"]) == ("CANNOT_VERIFY", "CLEARED")
    assert [dict(r) for r in store.ledger(jid) if r["cost_inr"] > 0] == billed_before   # nothing billed again
    assert len(http.calls) == calls_before                          # no new API call at all
    with pytest.raises(ValueError, match="only NEEDS_REVIEW"):
        pipe.recheck(jid)                                            # now awaiting approval: not re-opened
    # the trace keeps the first run (superseded) and every rupee lands on a span
    from vc.web import build_trace
    items = build_trace(store, cfg, jid, [])["items"]
    assert any(i.get("superseded") and i["step"] == "screening" for i in items)
    assert round(sum(i.get("cost", 0) for i in items if i["kind"] == "span"), 2) == round(store.job_cost(jid), 2)
