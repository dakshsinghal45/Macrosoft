"""Step 8: combine every finding into one verdict.

Precedence (config.toml [verdict].precedence): FAIL over HOLD over UNKNOWN.
    any FAIL                                  -> REJECTED
    else any HOLD                             -> HOLD (label HELD_FOR_REVIEW)
    else any UNKNOWN or a required check
         that produced no finding at all      -> CANNOT_VERIFY
    else                                      -> CLEARED
All reasons stay visible in the result, whatever the verdict.
"""
from ..findings import FAIL, HOLD, UNKNOWN


def run(p, findings):
    vc = p.cfg["verdict"]
    produced = {f["check"] for f in findings}
    missing = [f"check not completed: {c}" for c in vc["required"] if c not in produced]

    fails = [f for f in findings if f["outcome"] == FAIL]
    holds = [f for f in findings if f["outcome"] == HOLD]
    unknown = [f for f in findings if f["outcome"] == UNKNOWN]

    if fails:
        verdict = "REJECTED"
    elif holds:
        verdict = "HOLD"
    elif unknown or missing:
        verdict = "CANNOT_VERIFY"
    else:
        verdict = "CLEARED"

    return {"verdict": verdict,
            "label": vc["labels"].get(verdict, verdict),          # public label, mapped to the organizer schema
            "reasons": [f["reason"] for f in fails],              # why it was rejected
            "review": [f["reason"] for f in holds],               # what a person must look at
            "missing": [f["reason"] for f in unknown] + missing}  # what could not be verified, and why
