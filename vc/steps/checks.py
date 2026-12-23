"""Step 5: compare the submitted details with the registry records.

Checks produced (names match config.toml [verdict].required):
    gst_found        the GST record exists
    legal_name       submitted name vs GST legal name (the legal name decides identity)
    gst_active       GST status is Active
    bank_name        account holder's name on the cheque vs GST legal name (never rejects: a person decides)
    pan_consistency  PAN inside the GSTIN vs the submitted PAN (input consistency only)
    pan_registry     company registry PAN vs PAN inside the GSTIN (only when the registry gives a PAN)
    cin_link         company registry name vs GST legal name
    cin_status       company status is Active

Name matching thresholds live in config.toml [matching]:
    score >= name_match_clear   PASS
    score <  name_match_reject  FAIL (or HOLD if only the trade name matches)
    in between                  UNKNOWN (not enough to confirm identity)
"""
from .. import match
from ..findings import F, FAIL, HOLD, NA, PASS, UNKNOWN
from ..privacy import mask_value


def name_check(p, check, submitted, submitted_ev, legal, trade=None):
    """Compare a submitted name with a registry legal name (and optionally the trade name).

    legal / trade are {"value": ..., "evidence": id} records from the registry step.
    A trade-name-only match never clears: it goes to a person (HOLD).
    """
    m = p.cfg["matching"]
    if submitted is None:
        return F(check, UNKNOWN, "no name submitted to compare", [])
    if legal is None:
        return F(check, UNKNOWN, "registry record has no legal name", [submitted_ev])

    score = match.name_score(submitted, legal["value"])
    evs = [submitted_ev, legal["evidence"]]
    if score is None:
        return F(check, UNKNOWN, f"a name normalises to nothing comparable ('{submitted}' vs '{legal['value']}')", evs)

    if score >= m["name_match_clear"]:
        return F(check, PASS, f"submitted name '{submitted}' matches registry legal name '{legal['value']}' (score {score})", evs)

    if score < m["name_match_reject"]:
        trade_score = match.name_score(submitted, trade["value"]) if trade else None
        if trade_score is not None and trade_score >= m["name_match_clear"]:
            return F(check, HOLD, f"submitted name '{submitted}' matches only the trade name '{trade['value']}'; "
                     f"legal name '{legal['value']}' differs (score {score}); a person must confirm the entity",
                     evs + [trade["evidence"]])
        return F(check, FAIL, f"submitted name '{submitted}' does not match registry legal name '{legal['value']}' (score {score})", evs)

    return F(check, UNKNOWN, f"submitted name '{submitted}' partly matches legal name '{legal['value']}' "
             f"(score {score}); not enough to confirm identity", evs + ([trade["evidence"]] if trade else []))


def _status_finding(check, status, what):
    """PASS when a registry status field says Active, FAIL for any other value, UNKNOWN when absent."""
    if not status:
        return F(check, UNKNOWN, f"{what} record has no status field")
    if str(status["value"]).strip().lower() == "active":
        return F(check, PASS, f"{what} status is {status['value']}", [status["evidence"]])
    return F(check, FAIL, f"{what} status is {status['value']}, not Active", [status["evidence"]])


def _gst_findings(p, job_id, v, g, submitted_ev):
    gf = g.get("fields", {})
    if g.get("exists") is True:
        return [F("gst_found", PASS, "GST record retrieved", [gf["legal_name"]["evidence"]]),
                name_check(p, "legal_name", v.get("name"), submitted_ev, gf.get("legal_name"), gf.get("trade_name")),
                _status_finding("gst_active", gf.get("status"), "GST")]
    if g.get("exists") is False:
        return [F("gst_found", FAIL, f"GSTIN {v.get('gstin')} not found in the GST registry ({g['reason']})",
                  [g.get("evidence"), g.get("control_evidence")])]
    return [F("gst_found", UNKNOWN, f"GST record not available: {g['reason']}. Missing: GST registry record")]


def _bank_findings(p, job_id, v, gf):
    """Account holder's name vs the GST record. A cheque shows only what the vendor sent, so a match is
    consistency, not proof of who owns the account."""
    if not v.get("bank_account"):
        return [F("bank_name", NA, "no bank account submitted")]
    holder = v.get("account_holder")
    if not holder:
        return [F("bank_name", UNKNOWN, "bank account submitted without the account holder's name. Missing: name on the cheque")]
    ev = p.ev.from_request(job_id, "request.account_holder", holder, "account_holder")
    legal, trade = gf.get("legal_name"), gf.get("trade_name")
    if not legal:
        return [F("bank_name", UNKNOWN, "no GST legal name to compare the account holder with", [ev])]
    clear = p.cfg["matching"]["name_match_clear"]
    evs = [ev, legal["evidence"]]
    if (match.name_score(holder, legal["value"]) or 0) >= clear:
        return [F("bank_name", PASS, f"account holder '{holder}' matches GST legal name '{legal['value']}' "
                  "(as supplied by the vendor; not proof of account ownership)", evs)]
    if trade and (match.name_score(holder, trade["value"]) or 0) >= clear:
        return [F("bank_name", HOLD, f"account holder '{holder}' matches only the trade name '{trade['value']}', not the "
                  f"legal name '{legal['value']}'; a person must confirm", evs + [trade["evidence"]])]
    return [F("bank_name", HOLD, f"account holder '{holder}' differs from GST legal name '{legal['value']}'; "
              "a person must confirm before any payment", evs)]


def _pan_findings(p, job_id, v, cf):
    out = []
    gstin_ok = v.get("gstin") and match.check_gstin(v["gstin"]) == "valid"
    # Input consistency: characters 3-12 of a GSTIN are the PAN. This is not independent proof.
    if v.get("pan") and gstin_ok:
        gstin_pan = match.pan_from_gstin(v["gstin"])
        ok = gstin_pan == v["pan"]
        out.append(F("pan_consistency", PASS if ok else FAIL,
                     f"input consistency only: PAN inside the submitted GSTIN ({mask_value(gstin_pan)}) "
                     f"{'matches' if ok else 'differs from'} the submitted PAN",
                     [p.ev.from_request(job_id, "request.pan", v["pan"], "pan")]))
    else:
        out.append(F("pan_consistency", NA, "no PAN submitted; PAN inside the GSTIN is structural, not independent proof"))
    # Independent check, only when the company registry returns a PAN.
    if cf.get("pan") and gstin_ok:
        ok = match.clean_id(cf["pan"]["value"]) == match.pan_from_gstin(v["gstin"])
        out.append(F("pan_registry", PASS if ok else FAIL,
                     f"company registry PAN {'matches' if ok else 'differs from'} the PAN inside the GSTIN",
                     [cf["pan"]["evidence"]]))
    return out


def _cin_findings(p, v, g, c, submitted_ev):
    gf, cf = g.get("fields", {}), c.get("fields", {})
    constitution = (gf.get("constitution") or {}).get("value")

    if c.get("skipped"):                     # no CIN submitted
        if match.is_proprietorship(constitution):
            return [F("cin_link", NA, f"proprietorship per GST constitution '{constitution}'; no company registry"),
                    F("cin_status", NA, "proprietorship; no company registry")]
        why = f"business type '{constitution}'" if constitution else "business type unknown"
        return [F("cin_link", NA, f"no CIN submitted ({why}); company registry not checked"),
                F("cin_status", NA, "no CIN submitted")]

    if c.get("exists") is True:
        # Link the company record to the GST legal name (or, without one, the submitted name).
        target = gf.get("legal_name") or ({"value": v.get("name"), "evidence": submitted_ev} if v.get("name") else None)
        name = cf.get("name")
        link = name_check(p, "cin_link", name["value"] if name else None, name["evidence"] if name else None, target)
        link["reason"] = ("company registry name vs " + ("GST legal name: " if gf.get("legal_name") else "submitted name: ")
                          + link["reason"])
        status = _status_finding("cin_status", cf.get("status"), "company")
        return [link, status]

    if c.get("exists") is False:
        return [F("cin_link", FAIL, f"CIN {v.get('cin')} not found in the company registry", [c.get("evidence")]),
                F("cin_status", NA, "no company record")]

    return [F("cin_link", UNKNOWN, f"company record not available: {c['reason']}"),
            F("cin_status", UNKNOWN, f"company record not available: {c['reason']}")]


def run(p, job_id, v, ctx):
    """ctx = {"gst": record from step 3, "cin": record from step 4}."""
    g, c = ctx["gst"], ctx["cin"]
    submitted_ev = p.ev.from_request(job_id, "request.name", v.get("name"), "name") if v.get("name") else None
    return (_gst_findings(p, job_id, v, g, submitted_ev)
            + _bank_findings(p, job_id, v, g.get("fields", {}))
            + _pan_findings(p, job_id, v, c.get("fields", {}))
            + _cin_findings(p, v, g, c, submitted_ev))
