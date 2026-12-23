"""Identifier validation and name matching. Pure functions, no network.

Names keep Unicode letters (Devanagari, Tamil, etc.). Only legal-form
suffixes are removed; words like "India" or "Logistics" stay, because they
can distinguish two different companies.
"""
import re
import unicodedata
from difflib import SequenceMatcher

GSTIN_RE = re.compile(r"^[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][1-9A-Z]Z[0-9A-Z]$")
PAN_RE = re.compile(r"^[A-Z]{5}[0-9]{4}[A-Z]$")
CIN_RE = re.compile(r"^[LU][0-9]{5}[A-Z]{2}[0-9]{4}[A-Z]{3}[0-9]{6}$")
B36 = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"

# legal-form suffixes only, longest first
LEGAL_SUFFIXES = [["private", "limited"], ["pvt", "ltd"], ["p", "ltd"], ["limited"], ["ltd"], ["llp"],
                  ["opc", "private", "limited"], ["opc", "pvt", "ltd"]]
LEGAL_SUFFIXES.sort(key=len, reverse=True)
PROPRIETOR_WORDS = ("proprietor", "proprietorship")


def clean_id(v):
    """Normalise an identifier once: str, strip all whitespace, upper case. None/empty -> None."""
    if v is None:
        return None
    s = re.sub(r"\s+", "", str(v)).upper()
    return s or None


def gstin_checksum_ok(gstin):
    total = 0
    for i, ch in enumerate(gstin[:14]):
        v = B36.index(ch) * (2 if i % 2 else 1)
        total += v // 36 + v % 36
    return B36[(36 - total % 36) % 36] == gstin[14]


def check_gstin(g):
    """Returns 'missing', 'malformed: <why>', or 'valid'. Expects an already cleaned value."""
    if not g:
        return "missing"
    if not GSTIN_RE.match(g):
        return "malformed: does not match the 15-character GSTIN format"
    if not gstin_checksum_ok(g):
        return "malformed: check digit is wrong"
    return "valid"


def pan_from_gstin(gstin):
    return gstin[2:12]


def normalise(name):
    n = unicodedata.normalize("NFKC", str(name or "")).casefold()
    n = re.sub(r"[^\w ]+", " ", n)          # \w keeps letters of every script
    n = n.replace("_", " ")
    words = n.split()
    changed = True
    while changed:
        changed = False
        for suf in LEGAL_SUFFIXES:
            if len(words) > len(suf) and words[-len(suf):] == suf:
                words = words[:-len(suf)]
                changed = True
                break
    return " ".join(words)


def name_score(a, b):
    """Similarity in [0, 1]. Returns None when either name is missing (different from a score of 0)."""
    na, nb = normalise(a), normalise(b)
    if not na or not nb:
        return None
    if na == nb:
        return 1.0
    return round(SequenceMatcher(None, na, nb).ratio(), 3)


def is_proprietorship(constitution):
    return bool(constitution) and any(w in str(constitution).lower() for w in PROPRIETOR_WORDS)
