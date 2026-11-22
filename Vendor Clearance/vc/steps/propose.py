"""Step 9: queue irreversible actions. Nothing is executed here.

Every action waits in the actions table for an authorised reviewer
(main.py approve/reject), then vc/actions.py executes it exactly once.

    CLEARED  -> ACTIVATE_VENDOR, then (both depend on activation)
                ADD_PAYOUT_ACCOUNT     when bank account and IFSC are given (vc/payout.py)
                SEND_ONBOARDING_EMAIL
    REJECTED -> SEND_REJECTION_EMAIL (a rejection affects a real business, so a person sees it first)
    HOLD / CANNOT_VERIFY -> nothing; the job waits for a person (status NEEDS_REVIEW)

Action keys:
    Onboarding keys are vendor-level (GSTIN, else vendor_id), so two jobs for
    the same vendor can never both activate it. The rejection key is per job.
"""
import hashlib


def action_key(*parts):
    """Stable unique key for an action, derived from its type and target."""
    return hashlib.sha256("|".join(str(x) for x in parts).encode()).hexdigest()[:24]


def run(p, job_id, v, verdict):
    vendor_key = v.get("gstin") or v.get("vendor_id")
    proposed, notes = [], []

    if verdict["verdict"] == "CLEARED":
        activate = action_key("ACTIVATE_VENDOR", vendor_key)
        if p.s.propose_action(activate, job_id, "ACTIVATE_VENDOR", {"vendor": v}):
            proposed.append(activate)
        else:
            notes.append(f"activation for this vendor already proposed by job {p.s.action(activate)['job_id']}")

        # Payout bank account: only with both account number and IFSC, and only after activation.
        # The key includes the account, so a changed bank account is a new action needing new approval.
        if p.cfg.get("payout", {}).get("enabled", True):
            if v.get("bank_account") and v.get("ifsc"):
                payout = action_key("ADD_PAYOUT_ACCOUNT", vendor_key, v["bank_account"])
                payload = {"vendor_id": v.get("vendor_id"), "gstin": v.get("gstin"), "name": v.get("name"),
                           "email": v.get("email"), "bank_account": v["bank_account"], "ifsc": v["ifsc"]}
                if p.s.propose_action(payout, job_id, "ADD_PAYOUT_ACCOUNT", payload, depends_on=activate):
                    proposed.append(payout)
            elif v.get("bank_account") or v.get("ifsc"):
                notes.append("payout account not proposed: both bank account and IFSC are needed")

        mail = action_key("SEND_ONBOARDING_EMAIL", vendor_key)
        payload = {"to": v.get("email"), "vendor": v.get("name"), "body": "Your vendor registration has been approved."}
        if p.s.propose_action(mail, job_id, "SEND_ONBOARDING_EMAIL", payload, depends_on=activate):
            proposed.append(mail)

    elif verdict["verdict"] == "REJECTED":
        reject = action_key("SEND_REJECTION_EMAIL", job_id)
        payload = {"to": v.get("email"), "vendor": v.get("name"), "reasons": verdict["reasons"]}
        if p.s.propose_action(reject, job_id, "SEND_REJECTION_EMAIL", payload):
            proposed.append(reject)

    return {"proposed": proposed, "notes": notes}
