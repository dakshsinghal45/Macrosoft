"""Findings: the unit every check produces.

A finding is a plain dict so it can be stored as JSON in the steps table:

    {"check": "gst_active", "outcome": "PASS", "reason": "...", "evidence": [12, 13]}

Outcomes, strongest first (see config.toml [verdict].precedence):
    FAIL     a confirmed problem; the vendor is REJECTED
    HOLD     a person must look (duplicate, lookalike, adverse news, trade-name-only match)
    UNKNOWN  no source settles it; the vendor is CANNOT_VERIFY
    PASS     the check is satisfied, with evidence
    NA       the check does not apply (for example, no CIN for a proprietorship)

`evidence` holds evidence_id values from the evidence table, never free text,
so every reason can be traced to a source, a field and a date.
"""

PASS, NA, FAIL, HOLD, UNKNOWN = "PASS", "NA", "FAIL", "HOLD", "UNKNOWN"


def finding(check, outcome, reason, evidence=()):
    """Build one finding. Empty evidence ids (None) are dropped."""
    return {"check": check, "outcome": outcome, "reason": reason, "evidence": [e for e in evidence if e]}


# Short alias used throughout the step modules.
F = finding
