"""Step 7: adverse news screening of the people behind the vendor.

Who is screened (first match wins):
    1. the proprietor, by the GST legal name, when GST says it is a proprietorship
    2. directors from the company registry (CIN record), with their DIN when the registry gives it
    3. directors named in the request, labelled "applicant-supplied, not confirmed"
       (a request may give {"name": ..., "din": ...} objects)

For each person, one live news search (Crustdata) with the adverse terms from
config.toml [screening]. A result counts as adverse evidence only if:
    - it names the person AND contains an adverse term,
    - its source type is in evidence_sources (news) and its domain is not in
      ignore_domains (forums and social media are opinion, not evidence),
    - it falls inside news_lookback_days.
Up to fetch_articles hits per person are fetched to cite the exact dated passage.

The namesake rule (Team Brief, hard case 3; Ethics: namesakes):
    A name match alone never links a news story to our vendor. The article must
    also contain a SECOND IDENTIFIER (config: second_identifiers):
        company  the GST legal name or trade name (normalised)
        din      the person's 8-digit DIN (from the registry, or the request)
        city     the vendor's city (GST address, or the request)

Outcome per person:
    PASS     no adverse news (the reason states the coverage searched)
    HOLD     adverse news that matches the person AND a second identifier.
             Never REJECTED automatically: a person reads the story and decides.
    name-only adverse news (possible namesake): config namesake_outcome
             UNKNOWN (default) -> CANNOT_VERIFY, a person confirms identity
             HOLD              -> held for review
             PASS              -> cleared, with the namesake hit kept in the reason
    UNKNOWN  search failed, returned partial results, or the person is over the
             max_directors cap (reported as NOT screened, never skipped silently)
"""
import re
import time
from datetime import datetime
from urllib.parse import urlparse

from .. import match
from ..caller import BudgetExceeded, CallFailed
from ..findings import F, HOLD, NA, PASS, UNKNOWN
from ..sources import article

NAMESAKE_OUTCOMES = (UNKNOWN, HOLD, PASS)
MIN_TRADE_NAME_CORE = 5          # shorter trade names ("Sai", "Om") would match unrelated stories


# ---------- small helpers ----------

def to_timestamp(s):
    """Parse an ISO date or datetime into a UNIX timestamp, or None if unparseable."""
    try:
        return datetime.fromisoformat(str(s).replace("Z", "+00:00")).timestamp()
    except ValueError:
        try:
            return datetime.strptime(str(s)[:10], "%Y-%m-%d").timestamp()
        except ValueError:
            return None


def passage_around(content, name, width=300):
    """The text around the first mention of `name` in a fetched page, whitespace-collapsed."""
    i = content.lower().find(name.lower())
    if i < 0:
        return None
    a, b = max(0, i - width), min(len(content), i + len(name) + width)
    return re.sub(r"\s+", " ", content[a:b]).strip()


def _contains_word(text, phrase):
    """Whole-word, case-insensitive match (so 'Agra' does not match 'Agrawal')."""
    return bool(phrase) and re.search(r"(?<!\w)" + re.escape(phrase.lower()) + r"(?!\w)", text) is not None


def _contains_term(text, term):
    """An adverse term at the start of a word, so 'raid' matches 'raided' but not 'afraid'.

    Terms of up to three letters must match the whole word, so 'FIR' does not match 'firm' or 'first'.
    """
    if len(term) <= 3:
        return _contains_word(text, term)
    return re.search(r"(?<!\w)" + re.escape(term.lower()), text) is not None


# ---------- who, and what identifies them ----------

def people_to_screen(v, ctx):
    """Who to screen, each with the basis for using that name, its evidence id and DIN if known."""
    gf = ctx["gst"].get("fields", {})
    constitution = (gf.get("constitution") or {}).get("value")
    if match.is_proprietorship(constitution) and gf.get("legal_name"):
        return [{"name": gf["legal_name"]["value"], "basis": "proprietor (GST legal name)",
                 "evidence": gf["legal_name"]["evidence"]}]
    if ctx["cin"].get("directors"):
        return [{**d, "basis": "company registry director"} for d in ctx["cin"]["directors"]]
    dins = v.get("director_dins") or {}
    return [{"name": d, "basis": "applicant-supplied, not confirmed from a registry", "evidence": None,
             **({"din": dins[d]} if d in dins else {})}
            for d in v.get("directors", [])]


def vendor_identifiers(v, ctx):
    """Identifiers of the vendor (not the person) that can link a news story to it.

    company: normalised GST legal name (or submitted name) and trade name
    cities:  GST address city and locality (e.g. Thiruvananthapuram and Trivandrum), plus the request city
    """
    gf = ctx["gst"].get("fields", {})
    legal = (gf.get("legal_name") or {}).get("value") or v.get("name")
    names = [match.normalise(legal)] if legal else []
    trade = (gf.get("trade_name") or {}).get("value")
    if trade and len(match.normalise(trade)) >= MIN_TRADE_NAME_CORE:
        names.append(match.normalise(trade))
    cities = [(gf.get(k) or {}).get("value") for k in ("city", "locality")] + [v.get("city")]
    cities = list(dict.fromkeys(str(c).strip() for c in cities if c and str(c).strip()))   # unique, in order
    return {"company": [n for n in names if n], "cities": cities}


def second_identifiers_in(text, person, ids, enabled):
    """Which second identifiers appear in `text` (lower-cased). Returns labels like 'DIN 01234567'."""
    found = []
    if "company" in enabled:
        # A proprietor's GST legal name is the person's own name. It cannot confirm its own identity.
        own_name = match.normalise(person.get("name"))
        found += [f"company '{c}'" for c in ids["company"] if c != own_name and _contains_word(text, c)]
    if "din" in enabled and person.get("din") and person["din"] in text:
        found.append(f"DIN {person['din']}")
    if "city" in enabled:
        found += [f"city {c}" for c in ids["cities"] if _contains_word(text, c)]
    return found


# ---------- one search result ----------

def is_redirect_wrapper(url):
    """Google news redirect links (www.google.com/goto?url=...) hide the real publisher's domain."""
    u = urlparse(url or "")
    return u.netloc.lower().endswith("google.com") and u.path.startswith("/goto")


def _is_ignored_source(result, sc):
    """True for results that are not news, or come from a forum or social domain.

    A Google redirect link is judged by its source label only: its host is Google,
    not the publisher, so the domain list cannot be applied to it.
    """
    if result.get("source") not in sc["evidence_sources"]:
        return True
    if is_redirect_wrapper(result.get("url")):
        return False
    host = urlparse(result.get("url") or "").netloc.lower()
    return any(host == d or host.endswith("." + d) for d in sc["ignore_domains"])


def _read_article(p, job_id, result, person):
    """Fetch the article behind a search result. Returns None, or
    {"passage", "raw_ref", "date", "date_how", "text"} with the passage that names the person
    and the publication date read from the page (vc/sources/article.py)."""
    try:
        fr = p.crust.fetch(job_id, result["url"])
    except CallFailed:
        return None                              # keep the snippet; the search result is still evidence
    pages = [x for x in (fr.body if isinstance(fr.body, list) else []) if isinstance(x, dict) and x.get("success")]
    # Match by URL; a redirect link may come back under the publisher's URL, so with one page take it.
    page = next((x for x in pages if x.get("url") == result["url"]), pages[0] if len(pages) == 1 else None)
    if not page or not page.get("content"):
        return None
    text = article.html_to_text(page["content"])
    date, how = article.published_date(page["content"])
    return {"passage": passage_around(text, person), "raw_ref": fr.raw_ref, "date": date, "date_how": how,
            "text": text}


# ---------- one person ----------

def _screen_person(p, job_id, person, company, ids, query_terms, cutoff):
    sc = p.cfg["screening"]
    enabled = sc.get("second_identifiers", ["company", "din", "city"])
    name = person["name"]
    try:
        resp = p.crust.web_search(job_id, f'"{name}" ({query_terms})')
    except BudgetExceeded:
        raise                                    # the step runner turns this into UNKNOWN for the whole step
    except CallFailed as e:
        return F("screening", UNKNOWN, f"{name}: search failed ({e}); not screened", [person.get("evidence")])
    if getattr(resp, "partial", False):
        return F("screening", UNKNOWN, f"{name}: search returned partial results; coverage incomplete", [person.get("evidence")])

    linked, name_only = [], []                   # evidence ids: with a second identifier / name only
    matched = set()                              # which second identifiers matched, for the reason text
    ignored = expired = fetched = 0
    for i, r in enumerate(resp.body["results"]):
        text = " ".join(str(r.get(k, "")) for k in ("title", "snippet", "description")).lower()
        if not _contains_word(text, name) or not any(_contains_term(text, t) for t in sc["adverse_terms"]):
            continue                             # not about this person, or not adverse
        if _is_ignored_source(r, sc):
            ignored += 1
            continue

        # Default citation: the search snippet. Search results carry no date (Crustdata), so a
        # date usually comes from the fetched article.
        passage, field, raw_ref = r.get("snippet"), f"results[{i}].snippet", resp.raw_ref
        published = r.get("date") or r.get("published_date")
        date_basis = "publication date from search result" if published else "publication date not given by source"
        if fetched < sc["fetch_articles"] and r.get("url"):
            fetched += 1
            art = _read_article(p, job_id, r, name)
            if art:
                if art["passage"]:
                    passage, field, raw_ref = art["passage"], "content (passage containing the name)", art["raw_ref"]
                    text = text + " " + art["passage"].lower()
                if not published and art["date"]:
                    published, date_basis = art["date"], f"publication date from the article ({art['date_how']})"

        # Lookback window, applied once a date is known. Undated hits are kept (a person can judge them).
        if published and to_timestamp(published) and to_timestamp(published) < cutoff:
            expired += 1
            continue

        eid = p.s.add_evidence(job_id, claim="screening.adverse_mention", value=r.get("title"),
                               source=r.get("url") or resp.source, record_ref=r.get("url"), field=field,
                               passage=passage, record_date=published, date_basis=date_basis,
                               retrieved_at=resp.retrieved_at, raw_ref=raw_ref)
        found = second_identifiers_in(text, person, ids, enabled)
        matched.update(found)
        (linked if found else name_only).append(eid)

    coverage = (f"sources {sc['evidence_sources']} within {sc['news_lookback_days']} days"
                + (f"; {ignored} forum or social results ignored as not evidence" if ignored else "")
                + (f"; {expired} older results outside the window" if expired else ""))
    label = f"{name} ({person['basis']})"
    if linked:
        return F("screening", HOLD, f"{label}: adverse news names the person and a second identifier "
                 f"({', '.join(sorted(matched))}); a person must review ({coverage})",
                 linked + [person.get("evidence")])
    if name_only:
        outcome = sc.get("namesake_outcome", UNKNOWN)
        if outcome not in NAMESAKE_OUTCOMES:
            raise ValueError(f"screening.namesake_outcome must be one of {NAMESAKE_OUTCOMES}, got {outcome!r}")
        checked = ", ".join(enabled) or "none configured"
        return F("screening", outcome, f"{label}: adverse news mentions this name but no second identifier "
                 f"({checked}) links it to {company}; identity unresolved (possible namesake)"
                 + {UNKNOWN: ", cannot verify: a person must confirm who the story is about",
                    HOLD: ", a person must review",
                    PASS: ", treated as a namesake and not held (config namesake_outcome = PASS)"}[outcome]
                 + f" ({coverage})", name_only + [person.get("evidence")])
    return F("screening", PASS, f"{label}: no adverse news found; coverage limited to {coverage}", [person.get("evidence")])


# ---------- step entry ----------

def run(p, job_id, v, ctx):
    sc = p.cfg["screening"]
    if not sc["enabled"]:
        return [F("screening", NA, "screening disabled in config")]
    people = people_to_screen(v, ctx)
    if not people:
        return [F("screening", UNKNOWN, "no director or proprietor names available from registry or request")]

    company = (ctx["gst"].get("fields", {}).get("legal_name") or {}).get("value") or v.get("name")
    ids = vendor_identifiers(v, ctx)
    cap = sc["max_directors"]

    # People over the cap are reported, never silently skipped.
    out = [F("screening", UNKNOWN, f"{x['name']}: NOT screened (over the cap of {cap})", [x.get("evidence")])
           for x in people[cap:]]
    query_terms = " OR ".join(f'"{t}"' for t in sc["adverse_terms"])
    cutoff = time.time() - sc["news_lookback_days"] * 86400
    for person in people[:cap]:
        out.append(_screen_person(p, job_id, person, company, ids, query_terms, cutoff))
    return out
