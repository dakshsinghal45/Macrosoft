"""Input/output adapters: our own format passes through unchanged, and an organizer format is a config edit."""
import copy
import json
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import main as cli  # noqa: E402
from vc import intake, io_formats  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


@pytest.fixture
def cfg():
    return cli.load_cfg(os.path.join(ROOT, "config.toml"))


def test_default_mapping_is_identity_for_our_sample(cfg):
    raw = json.load(open(os.path.join(ROOT, "requests/sample.json")))
    native = io_formats.to_native(copy.deepcopy(raw), cfg)
    _, ours = intake.plan(native, "p")
    _, direct = intake.plan(raw, "p")
    assert ours == direct                                    # same job ids, same normalised rows


def test_single_vendor_request_is_accepted(cfg):
    native = io_formats.to_native({"request_id": "R", "vendor": {"name": "X", "gstin": "G"}}, cfg)
    assert native == {"request_id": "R", "vendors": [{"name": "X", "gstin": "G"}]}


def test_kit_style_request_is_mapped_by_config_only(cfg):
    """A made-up organizer format: nested, renamed keys and director objects with other key names."""
    cfg["io"]["input"] = {
        "request_id": "meta.requestId", "vendors": "payload.carriers",
        "vendor": {"vendor_id": "carrierCode", "name": "legalName", "gstin": "tax.gstNumber", "pan": "tax.pan",
                   "directors": "promoters", "director_name": "fullName", "director_din": "dinNumber",
                   "city": "address.city", "bank_account": "bank.accountNo", "ifsc": "bank.ifsc",
                   "email": "contact.email"}}
    theirs = {"meta": {"requestId": "KIT-7"}, "payload": {"carriers": [
        {"carrierCode": "C-1", "legalName": "Delhivery Limited",
         "tax": {"gstNumber": "06AAPCS9575E1ZR", "pan": "AAPCS9575E"},
         "promoters": [{"fullName": "Kiran Testdirector", "dinNumber": "01234567"}],
         "address": {"city": "Gurugram"}, "bank": {"accountNo": "123456789012", "ifsc": "HDFC0001234"},
         "contact": {"email": "ops@outbox.test"}}]}}
    native = io_formats.to_native(theirs, cfg)
    _, jobs = intake.plan(native, "p")
    v = jobs[0]["request"]["vendor"]
    assert native["request_id"] == "KIT-7" and jobs[0]["request"]["input_problems"] == []
    assert (v["vendor_id"], v["name"], v["gstin"], v["pan"], v["city"]) == \
        ("C-1", "Delhivery Limited", "06AAPCS9575E1ZR", "AAPCS9575E", "Gurugram")
    assert v["directors"] == ["Kiran Testdirector"] and v["director_dins"] == {"Kiran Testdirector": "01234567"}
    assert (v["bank_account"], v["ifsc"], v["email"]) == ("123456789012", "HDFC0001234", "ops@outbox.test")


def test_missing_vendor_list_says_where_it_looked(cfg):
    with pytest.raises(ValueError, match="no vendor list at 'vendors'"):
        io_formats.to_native({"request_id": "R", "rows": []}, cfg)


def test_dot_paths():
    o = {}
    io_formats.set_path(o, "a.b.c", 1)
    assert o == {"a": {"b": {"c": 1}}} and io_formats.get_path(o, "a.b.c") == 1
    assert io_formats.get_path(o, "a.x", "d") == "d"
