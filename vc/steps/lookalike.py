"""Step 6: is the name suspiciously close to a different existing vendor?

A lookalike is a vendor master row whose name scores at or above
config.toml [matching].lookalike_threshold but which has a different GSTIN
and a different PAN (so it is not the same business or a branch of it).
Lookalikes are HOLD: a person checks for impersonation.
"""
from .. import match
from ..findings import F, HOLD, PASS, UNKNOWN
from ..vendor_master import load_master, sample_note
from .duplicate import vendor_pan


def run(p, job_id, v, ctx):
    master, meta = load_master(p.cfg)
    if master is None:
        if p.cfg["actions"].get("require_vendor_master", True):
            return [F("lookalike", UNKNOWN, f"lookalike check not possible: {meta}")]
        master, meta = [], {}

    threshold = p.cfg["matching"]["lookalike_threshold"]
    vpan = vendor_pan(v)
    hits, evs = [], []
    for i, m in enumerate(master):
        if not isinstance(m, dict):
            continue
        score = match.name_score(v.get("name"), m.get("name"))
        m_gstin = match.clean_id(m.get("gstin"))
        m_pan = match.clean_id(m.get("pan")) or (match.pan_from_gstin(m_gstin) if m_gstin and len(m_gstin) == 15 else None)
        is_other_entity = m_gstin != v.get("gstin") and (not vpan or m_pan != vpan)
        if score is not None and score >= threshold and is_other_entity:
            hits.append(f"{m.get('vendor_id')} '{m.get('name')}' (score {score}, different GSTIN and PAN)")
            evs.append(p.ev.from_master(job_id, "master.name", m.get("name"), meta, i, "name", m.get("vendor_id")))

    if hits:
        return [F("lookalike", HOLD, "name is close to existing vendors that are different entities: "
                  + "; ".join(hits) + sample_note(meta), evs)]
    return [F("lookalike", PASS, f"no lookalike among {len(master)} vendor master rows" + sample_note(meta))]
