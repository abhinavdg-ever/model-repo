"""Page Type scored with the client-label canon, as the Accuracy View does (groundTruth.ts
pageTypeMark; 2026-11-16, user: Manual Review uses the same rules).

The ground truth's Page Type is a client label ("Echo Report", "Memo", "progressNotes");
the algo's is our path, Page Type + Page Subtype ("Lab Report" + "Diagnostic Study
(Echocardiogram Report)"). ``verdict`` returns "match" / "partial" / "mismatch", or None
when the label is not one the canon knows (the caller then compares the text).

app/data/gtPageTypeCanon.json and pageTaxonomy.json are copies of the frontend's
(review-ui/frontend/src); tests/test_excel_compare_page_type.py keeps them identical.
"""
from __future__ import annotations

import json
import re
from functools import lru_cache
from pathlib import Path
from typing import Optional

DATA = Path(__file__).resolve().parents[2] / "data"


def accept_key(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", (value or "").lower())


@lru_cache(maxsize=1)
def _canon() -> dict:
    return json.loads((DATA / "gtPageTypeCanon.json").read_text(encoding="utf-8"))["labels"]


def _edit_distance(a: str, b: str) -> int:
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        row = [i]
        for j, cb in enumerate(b, 1):
            row.append(min(prev[j] + 1, row[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = row
    return prev[-1]


@lru_cache(maxsize=4096)
def canon_key(key: str) -> Optional[str]:
    """2026-12-20 (user: "spelling mistakes like referrel and all can match?"): the canon key for a GT label key --
    itself, else the one closest canon label within 1 letter (2 for 9+ letters; none under 5 letters, none on a
    tie). groundTruth.ts canonEntry does the same."""
    canon = _canon()
    if key in canon:
        return key
    if len(key) < 5:
        return None
    most = 2 if len(key) >= 9 else 1
    near = sorted((_edit_distance(key, other), other) for other in canon if abs(len(other) - len(key)) <= most)
    near = [(d, other) for d, other in near if d <= most]
    if not near or (len(near) > 1 and near[0][0] == near[1][0]):
        return None
    return near[0][1]


@lru_cache(maxsize=1)
def _taxonomy() -> tuple[dict[str, str], dict[str, list[str]]]:
    """Our L1s (key -> name, Others left out) and each L1's L2 keys."""
    data = json.loads((DATA / "pageTaxonomy.json").read_text(encoding="utf-8"))
    l1 = {accept_key(name): name for name in data["L1"] if accept_key(name) != "others"}
    l2 = {accept_key(name): [accept_key(sub) for sub in subs] for name, subs in data["L2"].items()}
    return l1, l2


_NESTED = re.compile(r"^(.+?)\)?\s+\((.+?)\)?$")


def our_path(page_type: str, page_subtype: str) -> list[str]:
    """Our path, L1 first, folded, Others dropped (groundTruth.ts ourPath)."""
    family = (page_type or "").strip()
    sub = (page_subtype or "").strip()
    if accept_key(family) == "invoice":
        # The pipeline's Invoice page is our Administrative > Billing & Invoices.
        return ["administrative", "billinginvoices"]
    if accept_key(family) == "signaturepage":
        # The pipeline's Signature Page / Signature Log (2026-11-28, user) is our Progress Note >
        # Signature: a GT "Signature page" label on it is a full match.
        return ["progressnote", "signature"]
    _, l2 = _taxonomy()
    l2s = l2.get(accept_key(family), [])
    if not sub:
        below: list[str] = []
    elif sub == family:
        below = [family] if accept_key(family) in l2s else []
    else:
        nested = _NESTED.match(sub)
        below = [sub] if accept_key(sub) in l2s or not nested else [nested.group(1), nested.group(2)]
    return [k for k in (accept_key(level) for level in [family, *below]) if k and k != "others"]


def _starts_with(path: list[str], target: str) -> bool:
    levels = [accept_key(level) for level in target.split(">")]
    if len(levels) > 1 and levels[-1] == "others":
        head = levels[:-1]
        return len(head) == len(path) and head == path
    return len(levels) <= len(path) and levels == path[: len(levels)]


_RANK = {"match": 3, "partial": 2, "mismatch": 1}


def _names(label: str) -> list[str]:
    return [part.strip() for part in re.split(r"\s*[;|]\s*", label or "") if part.strip()]


def verdict(label: str, page_type: str, page_subtype: str) -> Optional[str]:
    """One ground-truth label (or several, "a | b") against one algo path."""
    names = _names(label)
    path = our_path(page_type, page_subtype)
    if not names or not path:
        return None
    l1, _ = _taxonomy()
    keys = [accept_key(name) for name in names]
    # One of our L1s named, and it is ours; or the label names our L2 / L3.
    if any(k in l1 and k == path[0] for k in keys):
        return "match"
    if len(path) > 1 and any(k in path[1:] for k in keys):
        return "match"
    canon = _canon()
    keys = [canon_key(k) or k for k in keys]
    if not all(k in canon for k in keys):
        return None
    marks = []
    for k in keys:
        entry = canon[k]
        if entry["status"] == "exclude":
            continue
        if any(_starts_with(path, t) for t in entry["full"]):
            marks.append("match")
        elif any(accept_key(t.split(">")[0]) == path[0] for t in entry["full"]) or any(
            _starts_with(path, t) for t in entry["partial"]
        ):
            marks.append("partial")
        else:
            marks.append("mismatch")
    return max(marks, key=_RANK.get) if marks else None


# 2026-12-13 (user: "if the Page Type matches with speciality then make it a partial match.. Opthamology
# Note with Speciality Opthal"): a label naming the page's specialty ("Ophthalmology Note" on an
# Ophthalmology page) is at least a Partial. The label's note words are dropped; the rest is compared
# with the specialty spelling-tolerantly (h's dropped, edit distance at most 20% of the longer).
_NOTE_WORDS = {"note", "notes", "visit", "consult", "consultation", "report", "reports", "data", "record",
               "records", "progress", "office", "clinic", "follow", "up", "evaluation", "exam"}
_NO_SPECIALTY = {"", "general", "notapplicable", "unknown", "notfound", "others", "na"}


def _stem(value: str) -> str:
    words = [w for w in re.findall(r"[a-z]+", (value or "").lower()) if w not in _NOTE_WORDS]
    return "".join(words).replace("h", "")


def _distance(a: str, b: str) -> int:
    row = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        prev, row[0] = row[0], i
        for j, cb in enumerate(b, 1):
            prev, row[j] = row[j], min(row[j] + 1, row[j - 1] + 1, prev + (ca != cb))
    return row[-1]


def specialty_partial(label: str, specialty: str) -> bool:
    """The ground-truth label names the page's specialty (Partial)."""
    spec = _stem(specialty)
    if re.sub(r"[^a-z]", "", (specialty or "").lower()) in _NO_SPECIALTY or len(spec) < 4:
        return False
    for name in _names(label):
        stem = _stem(name)
        if len(stem) >= 4 and _distance(stem, spec) <= max(1, round(0.2 * max(len(stem), len(spec)))):
            return True
    return False
