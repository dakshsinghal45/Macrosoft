"""Measure how well Claude reads documents (PRD metric: at least 95% of fields correct on 20 samples).

    python3 main.py measure samples/answers.csv

answers.csv is typed by a person from the paper documents. One row per document:
    file,kind,name,gstin,city,account_holder,bank_account,ifsc
Leave a cell empty only when the field really is not readable on the document: the right answer is then blank.
Cells that do not belong to the document kind are ignored.

Each field ends in one of three groups, because they do not cost the user the same:
    correct   same value (identifiers: letters and digits; text: ignoring case, spaces and punctuation)
    blank     Claude left it empty, so the user types it. Slower, but safe
    wrong     Claude gave a different value. Dangerous, because the user may not notice
A document that could not be read at all counts as blank for every field.
"""
import csv
import os
import re

from . import documents, match

IDENTIFIERS = ("gstin", "bank_account", "ifsc")


def same(field, expected, got):
    if field in IDENTIFIERS:
        return (match.clean_id(expected) or "") == (match.clean_id(got) or "")
    # Text must match letter for letter: 'Pvt' for 'Private' is a misreading here, although the checks accept it.
    return re.sub(r"[\W_]+", "", expected.lower()) == re.sub(r"[\W_]+", "", got.lower())


def run(cfg, answers_path, http=None, log=print):
    """Read every document in answers.csv and compare. Returns a summary dict."""
    with open(answers_path, encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))
    if not rows or not {"file", "kind"} <= set(rows[0]):
        raise ValueError("answers.csv needs the columns file and kind, and at least one row")
    folder = os.path.dirname(os.path.abspath(answers_path))
    per_field, problems = {}, []
    for n, row in enumerate(rows, 2):
        name, kind = (row["file"] or "").strip(), (row["kind"] or "").strip()
        if kind not in documents.KINDS:
            raise ValueError(f"line {n}: kind '{kind}' must be one of {', '.join(documents.KINDS)}")
        missing = [k for k in documents.KINDS[kind] if row.get(k) is None]
        if missing:
            raise ValueError(f"line {n}: missing column(s) {', '.join(missing)}")
        try:
            got = documents.read_file(cfg, kind, os.path.join(folder, name), http)["fields"]
        except documents.ReadError as e:
            got = {}
            problems.append(f"{name}: not read ({e})")
        for field in documents.KINDS[kind]:
            want, have = row[field].strip(), got.get(field, "")
            group = "correct" if same(field, want, have) and (got or want) else "blank" if not have else "wrong"
            per_field.setdefault(field, {"correct": 0, "blank": 0, "wrong": 0})[group] += 1
            if group == "wrong":                     # name the field, never print the value: it may be a bank account
                problems.append(f"{name}: {field} is wrong" + (" (should be blank)" if not want else ""))
        log(f"read {name}")
    totals = {g: sum(f[g] for f in per_field.values()) for g in ("correct", "blank", "wrong")}
    count = sum(totals.values())
    return {"documents": len(rows), "fields": count, **totals, "accuracy": totals["correct"] / count,
            "per_field": per_field, "problems": problems}


def to_text(s, target=0.95, samples=20):
    lines = [f"{'field':16}{'correct':>9}{'blank':>7}{'wrong':>7}"]
    lines += [f"{k:16}{v['correct']:>9}{v['blank']:>7}{v['wrong']:>7}" for k, v in s["per_field"].items()]
    lines += ["", f"{s['documents']} document(s), {s['fields']} fields: {s['accuracy']:.1%} correct "
              f"({s['correct']} correct, {s['blank']} blank, {s['wrong']} wrong)"]
    if s["documents"] < samples:
        lines.append(f"Too few to judge the PRD target: {s['documents']} of {samples} documents.")
    else:
        lines.append(f"PRD target {target:.0%}: {'met' if s['accuracy'] >= target else 'NOT met'}")
    return "\n".join(lines + ([""] + s["problems"] if s["problems"] else []))
