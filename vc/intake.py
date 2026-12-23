"""Request validation and normalisation. Identifiers are normalised once, here,
and every later step uses only the normalised values.
"""
import hashlib
import json
import re

from .match import clean_id
from .store import hash_obj

ID_FIELDS = ("gstin", "pan", "cin")
DIN_RE = re.compile(r"^[0-9]{8}$")                 # Director Identification Number: 8 digits


def normalise_vendor(raw):
    """Returns (vendor_dict, problems). Never raises on bad input."""
    problems = []
    if not isinstance(raw, dict):
        return {"vendor_id": None, "raw": raw}, [f"row is not an object (got {type(raw).__name__})"]
    v = {}
    v["vendor_id"] = None if raw.get("vendor_id") in (None, "") else str(raw.get("vendor_id")).strip()
    name = raw.get("name")
    v["name"] = str(name).strip() if name not in (None, "") else None
    if v["name"] is None:
        problems.append("vendor name missing")
    for f in ID_FIELDS:
        v[f] = clean_id(raw.get(f))
    ba = raw.get("bank_account")
    v["bank_account"] = clean_id(ba)
    v["ifsc"] = clean_id(raw.get("ifsc"))
    if raw.get("account_holder"):
        v["account_holder"] = str(raw["account_holder"]).strip()      # only when supplied, so older job ids stay stable
    v["directors"], dins, dir_problems = normalise_directors(raw.get("directors"))
    problems += dir_problems
    if dins:
        v["director_dins"] = dins                  # only present when supplied, so older job ids stay stable
    v["email"] = str(raw["email"]).strip() if raw.get("email") else None
    city = raw.get("city")
    if city not in (None, ""):
        v["city"] = str(city).strip()              # optional; a second identifier for news screening
    return v, problems


def normalise_directors(dirs):
    """Accept directors as names or as objects with a DIN.

        ["Sahil Barua", ...]  or  [{"name": "Sahil Barua", "din": "01234567"}, ...]

    Returns (names, {name: din}, problems). A DIN is kept only if it is 8 digits;
    anything else is reported, never guessed.
    """
    if dirs in (None, "", []):
        return [], {}, []
    if isinstance(dirs, (str, dict)):
        dirs = [dirs]
    if not isinstance(dirs, list):
        return [], {}, ["directors is not a list; ignored"]
    names, dins, problems = [], {}, []
    for d in dirs:
        name, din = (d.get("name"), d.get("din")) if isinstance(d, dict) else (d, None)
        name = str(name or "").strip()
        if not name:
            continue
        names.append(name)
        if din not in (None, ""):
            din = re.sub(r"\s+", "", str(din))
            if DIN_RE.match(din):
                dins[name] = din
            else:
                problems.append(f"director {name}: DIN '{din}' is not 8 digits; ignored")
    return names, dins, problems


def plan(request, policy_version):
    """Turn a request into a batch id and a list of job specs. Never raises on a bad row."""
    if not isinstance(request, dict):
        raise ValueError("request must be a JSON object")
    if "vendors" in request:
        rows = request["vendors"]
        if not isinstance(rows, list) or not rows:
            raise ValueError("'vendors' must be a non-empty list")
    elif "vendor" in request:
        rows = [request["vendor"]]
    else:
        raise ValueError("request has neither 'vendor' nor 'vendors'")
    rid = str(request.get("request_id") or "")
    batch_id = "B-" + hashlib.sha256(f"{rid}|{hash_obj(request)}".encode()).hexdigest()[:12]
    jobs = []
    for i, raw in enumerate(rows):
        v, problems = normalise_vendor(raw)
        one = {"request_id": rid, "row_index": i, "vendor": v, "input_problems": problems}
        payload_hash = hash_obj(v)
        ident = v.get("vendor_id") or v.get("gstin") or f"row{i}"
        # job id binds to the exact payload: a corrected resubmission becomes a new job
        job_id = "J-" + hashlib.sha256(f"{rid}|{ident}|{payload_hash}".encode()).hexdigest()[:12]
        jobs.append({"job_id": job_id, "row_index": i, "request": one,
                     "payload_hash": payload_hash, "policy_version": policy_version})
    return batch_id, jobs
