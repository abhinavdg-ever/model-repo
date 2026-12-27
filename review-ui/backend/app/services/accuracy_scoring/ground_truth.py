"""A pipeline value against the client's ground-truth cell (review-ui/frontend/src/groundTruth.ts).

A bit is ``{"label": ..., "mark": "match" | "partial" | "mismatch" | "unknown"}``; a field with no
label has no bit. Only what the accuracy scorer reads is ported.
"""
from __future__ import annotations

import datetime as _dt
import json
import re
from functools import lru_cache
from pathlib import Path
from typing import Any

from ._js import js_number, js_round, is_finite, rx, text

DATA = Path(__file__).resolve().parents[2] / "data"

PAGE_TYPE_SEMANTIC_MIN = 0.8

PENDING = {"", "na", "n/a", "not applicable", "not available", "not found", "not sure", "yet to process", "skipped"}

_WS_RUN = rx(r"\s+")


def fold(value: Any) -> str:
    return _WS_RUN.sub(" ", text(value).lower())


def missing(value: Any) -> bool:
    return fold(value) in PENDING


def yes_no(value: Any) -> str | None:
    folded = fold(value)
    if folded in ("yes", "y", "true"):
        return "yes"
    if folded in ("no", "n", "false"):
        return "no"
    return None


def bit(label: Any, mark: str) -> list[dict]:
    shown = text(label)
    return [{"label": shown, "mark": mark}] if shown else []


def _name_found(value: Any) -> bool:
    raw = text(value)
    return len(raw) > 0 and not missing(raw)


def _yes_found_mark(gt: Any, pipeline: Any, known: bool) -> list[dict]:
    """Yes matches a value on the page. No matches an empty page."""
    side = yes_no(gt)
    if not side:
        return [] if missing(gt) else bit(gt, "unknown")
    if not known:
        return bit(gt, "unknown")
    found = _name_found(pipeline)
    if (side == "yes" and found) or (side == "no" and not found):
        return bit(gt, "match")
    return bit(gt, "mismatch")


def _dob_mark(gt: Any, pipeline: Any, known: bool) -> list[dict]:
    return _yes_found_mark(gt, pipeline, known) if yes_no(gt) else []


def _visibility_mark(value: Any) -> list[dict]:
    return bit("Good Visibility", "unknown") if yes_no(value) == "yes" else []


MONTHS = {
    "jan": "01", "january": "01", "feb": "02", "february": "02", "mar": "03", "march": "03",
    "apr": "04", "april": "04", "may": "05", "jun": "06", "june": "06", "jul": "07", "july": "07",
    "aug": "08", "august": "08", "sep": "09", "sept": "09", "september": "09", "oct": "10", "october": "10",
    "nov": "11", "november": "11", "dec": "12", "december": "12",
}


def _year_of(raw: str) -> str:
    if len(raw) == 4:
        return raw
    year = js_number(raw)
    pivot = (_dt.date.today().year % 100) + 1
    return str(int(2000 + year if year <= pivot else 1900 + year))


_ORDINAL = rx(r"(\d)(?:st|nd|rd|th)\b", re.I)
_SEPT = rx(r"\bsept\b", re.I)
_ISO = rx(r"^(\d{4})-(\d{2})-(\d{2})")
_US = rx(r"^(\d{1,2})[/-](\d{1,2})[/-](\d{2,4})")
_MONTH_FIRST = rx(r"^([A-Za-z]+)\.?\s+(\d{1,2}),?\s+(\d{2,4})")
_DAY_FIRST = rx(r"^(\d{1,2})(?:[./\s-]+)([A-Za-z]+)\.?,?\s+(\d{2,4})")


def parse_date(value: Any) -> tuple[str, str, str] | None:
    raw = _SEPT.sub("Sep", _ORDINAL.sub(r"\1", text(value)))
    if not raw or missing(raw):
        return None
    m = _ISO.match(raw)
    if m:
        return (m[1], m[2], m[3])
    m = _US.match(raw)
    if m:
        return (_year_of(m[3]), m[1].zfill(2), m[2].zfill(2))
    m = _MONTH_FIRST.match(raw)
    if m and MONTHS.get(m[1].lower()):
        return (_year_of(m[3]), MONTHS[m[1].lower()], m[2].zfill(2))
    m = _DAY_FIRST.match(raw)
    if m and MONTHS.get(m[2].lower()):
        return (_year_of(m[3]), MONTHS[m[2].lower()], m[1].zfill(2))
    return None


def _date_mark(gt: Any, pipeline: Any, known: bool) -> list[dict]:
    if missing(gt):
        return []
    expected = parse_date(gt)
    actual = parse_date(pipeline)
    shown = "-".join(expected) if expected else text(gt)
    if not known or not expected or not actual:
        return bit(shown, "unknown")
    if expected == actual:
        return bit(shown, "match")
    shared = sum(1 for a, b in zip(expected, actual) if a == b)
    return bit(shown, "partial" if shared > 0 else "mismatch")


_UNDERSCORES = rx(r"[_-]+")
_CAMEL = rx(r"([a-z0-9])([A-Z])")


def display_words(value: Any) -> str:
    """"ProgressNotes" -> "Progress Notes"."""
    t = _CAMEL.sub(r"\1 \2", _UNDERSCORES.sub(" ", text(value)))
    return " ".join(w[:1].upper() + w[1:].lower() for w in _WS_RUN.split(t) if w)


_CODEABLE = rx(r"\b(?:(non)[\s_-]*)?code?able\b", re.I)


def spell_codeable(value: str) -> str:
    return _CODEABLE.sub(lambda m: "Non-Codable" if m.group(1) else "Codable", value)


def display_codeable(value: Any) -> str:
    return spell_codeable(display_words(value))


def _codeable_mark(gt: Any, pipeline: Any, known: bool) -> list[dict]:
    if missing(gt):
        return []
    shown = display_codeable(gt)
    if not known or missing(pipeline):
        return bit(shown, "unknown")

    def side(value: str) -> str:
        t = fold(display_codeable(value))
        if "discharge" in t:
            return "discharge"
        if t.startswith("non") or t.startswith("not"):
            return "non"
        return "codable" if "codable" in t else "other"

    left, right = side(shown), side(pipeline or "")
    ok = (left == "codable" and right in ("codable", "discharge")) or (left == "non" and right == "non")
    return bit(shown, "match" if ok else "mismatch")


_ONE = rx(r"^1(\.0+)?$")


def invoice_flag(value: Any) -> bool:
    """Is Invoice: Yes / Y / True / 1 (2026-11-14, user: is_invoice = 1 counts as well as Yes)."""
    folded = fold(value)
    return bool(_ONE.search(folded)) or yes_no(folded) == "yes"


def blank_junk_truth(gt: dict) -> str | None:
    """Blank Page / Junk Page as the pipeline writes it; an invoice is a Main page (2026-11-14, user)."""
    blank = yes_no(gt.get("blankPage"))
    junk = yes_no(gt.get("junkPage"))
    if blank == "yes":
        return "Yes (Blank)"
    if junk == "yes":
        return "Yes (Junk)"
    if blank == "no" or junk == "no" or (gt.get("isInvoice") is not None and fold(gt.get("isInvoice")) != ""):
        return "No"
    return None


def gt_page_type_label(gt: dict) -> Any:
    """Encounter Type, else the Page Type cell; Is Invoice with neither = Invoice (2026-11-14, user)."""
    label = gt.get("pageType") if missing(gt.get("encounterType")) else gt.get("encounterType")
    return "Invoice" if missing(label) and invoice_flag(gt.get("isInvoice")) else label


def _blank_junk_mark(gt: dict, pipeline: Any, known: bool) -> list[dict]:
    expected = blank_junk_truth(gt)
    if not expected:
        return []
    if not known or missing(pipeline):
        return bit(expected, "unknown")
    left, right = fold(expected), fold(pipeline)
    # Blank against Junk is still a match: both say Yes.
    if left == right or (left.startswith("yes") and right.startswith("yes")):
        return bit(expected, "match")
    return bit(expected, "mismatch")


JUNK_PAGE = ["invoice", "cover", "junk", "blank", "letter", "fax", "instruction", "record request"]

_SEMI = rx(r"\s*[;|]\s*")


def page_type_names(value: Any) -> list[str]:
    """One ground-truth cell can name several page types, separated by ``;`` or ``|``."""
    if missing(value):
        return []
    parts = (p.strip(" ") for p in _SEMI.split(display_words(value)))
    return [p for p in (text(p) for p in parts) if p and not missing(p)]


_NON_ALNUM = rx(r"[^a-z0-9]+")


def accept_key(value: str) -> str:
    return _NON_ALNUM.sub("", value.lower())


def edit_distance(a: str, b: str) -> int:
    row = list(range(len(b) + 1))
    for i in range(1, len(a) + 1):
        nxt = [i]
        for j in range(1, len(b) + 1):
            nxt.append(min(row[j] + 1, nxt[j - 1] + 1, row[j - 1] + (0 if a[i - 1] == b[j - 1] else 1)))
        row = nxt
    return row[len(b)]


def _load(name: str) -> Any:
    return json.loads((DATA / name).read_text(encoding="utf-8"))


GT_CANON: dict[str, dict] = _load("gtPageTypeCanon.json")["labels"]
_TAXONOMY = _load("pageTaxonomy.json")
_ACCEPT = _load("pageTypeAccept.json")
PAGE_L1_CHOICES: list[str] = _TAXONOMY["L1"]
PAGE_L2: dict[str, list[str]] = _TAXONOMY["L2"]
OUR_L1 = {k for k in (accept_key(n) for n in PAGE_L1_CHOICES) if k != "others"}


def _label_map(table: dict[str, list[str]]) -> dict[str, set[str]]:
    return {accept_key(model_type): {accept_key(label) for label in labels} for model_type, labels in table.items()}


ACCEPTED = _label_map(_ACCEPT["accept"])
BROADER = _label_map(_ACCEPT["broader"])
CLOSE_LABELS = _label_map(_ACCEPT.get("close_labels") or {})
CLOSE: dict[str, list[str]] = {}
for _group in _ACCEPT.get("close") or []:
    for _member in _group:
        CLOSE[accept_key(_member)] = [o.lower() for o in _group if o != _member]


@lru_cache(maxsize=None)
def _canon_fuzzy(key: str) -> str | None:
    most = 2 if len(key) >= 9 else 1
    best, best_d, tie = None, most + 1, False
    for other in GT_CANON:
        if abs(len(other) - len(key)) > most:
            continue
        d = edit_distance(key, other)
        if d < best_d:
            best, best_d, tie = other, d, False
        elif d == best_d:
            tie = True
    return best if best and not tie else None


def canon_entry(name: str) -> dict | None:
    """2026-12-20 (user: spelling mistakes like "referrel"): the label's canon entry, else the one closest
    canon label within 1 letter (2 for 9+ letters; none under 5 letters, none on a tie)."""
    key = accept_key(name)
    if GT_CANON.get(key):
        return GT_CANON[key]
    if len(key) < 5:
        return None
    found = _canon_fuzzy(key)
    return GT_CANON[found] if found else None


def _model_type_of(page_type: Any, page_subtype: Any) -> str:
    family, sub = text(page_type), text(page_subtype)
    return sub if family.lower() == "progress note" and sub else family


_NESTED = rx(r"^(.+?)\)?\s+\((.+?)\)?$")


def our_path(page_type: Any, page_subtype: Any) -> list[str]:
    """Our path, L1 first, folded with accept_key; "Others" dropped."""
    family, sub = text(page_type), text(page_subtype)
    nested = _NESTED.search(sub)
    # The pipeline's Invoice page is Administrative > Billing & Invoices (2026-11-16, user).
    if accept_key(family) == "invoice":
        return ["administrative", "billinginvoices"]
    # Signature Page / Signature Log is Progress Note > Signature (2026-11-28, user).
    if accept_key(family) == "signaturepage":
        return ["progressnote", "signature"]
    l1 = next((n for n in PAGE_L1_CHOICES if accept_key(n) == accept_key(family)), "")
    l2s = [accept_key(n) for n in PAGE_L2.get(l1) or []]
    if not sub:
        below: list[str] = []
    elif sub == family:
        below = [family] if accept_key(family) in l2s else []
    elif accept_key(sub) in l2s or not nested:
        below = [sub]
    else:
        below = [nested[1], nested[2]]
    return [lv for lv in (accept_key(x) for x in [family, *below]) if lv and lv != "others"]


def _starts_with(path: list[str], target: str) -> bool:
    levels = [accept_key(lv) for lv in target.split(">")]
    if len(levels) > 1 and levels[-1] == "others":
        head = levels[:-1]
        return len(head) == len(path) and all(lv == path[i] for i, lv in enumerate(head))
    return len(levels) <= len(path) and all(lv == path[i] for i, lv in enumerate(levels))


def _canon_mark(entry: dict, path: list[str]) -> str | None:
    if entry["status"] == "exclude":
        return None
    if not path:
        return "unknown"
    if any(_starts_with(path, t) for t in entry["full"]):
        return "match"
    same_l1 = any(accept_key(t.split(">")[0]) == path[0] for t in entry["full"])
    if same_l1 or any(_starts_with(path, t) for t in entry["partial"]):
        return "partial"
    return "mismatch"


MARK_RANK = {"match": 3, "partial": 2, "mismatch": 1, "unknown": 0}


def _page_type_mark(gt: Any, pipeline: list[Any], known: bool, semantic: Any = None) -> list[dict]:
    names = page_type_names(gt)
    if not names:
        return []
    shown = " | ".join(names)
    if not known:
        return bit(shown, "unknown")
    actuals = [
        v for v in (fold(n) for value in pipeline for n in page_type_names(value))
        if v and v not in ("yet to process", "skipped", "not found")
    ]
    if not actuals:
        return bit(shown, "unknown")
    own_path = our_path(pipeline[0], pipeline[1])
    if own_path and any(accept_key(n) in OUR_L1 and accept_key(n) == own_path[0] for n in names):
        return bit(shown, "match")
    # 2026-11-16 (user): the label naming our L2 or L3 is a full match.
    if len(own_path) > 1 and any(accept_key(n) in own_path[1:] for n in names):
        return bit(shown, "match")
    mapped = [n for n in names if canon_entry(n)]
    if len(mapped) == len(names):
        marks = [m for m in (_canon_mark(canon_entry(n), own_path) for n in mapped) if m is not None]
        if not marks:
            return []
        best = marks[0]
        for m in marks[1:]:
            if MARK_RANK[m] > MARK_RANK[best]:
                best = m
        return bit(shown, best)
    expected = [fold(n) for n in names]
    if any(n == "accept" for n in expected):
        junk = any(word in actual for actual in actuals for word in JUNK_PAGE)
        return bit(shown, "mismatch" if junk else "match")

    def agrees(actual: str) -> bool:
        return any(n == actual or n in actual or actual in n for n in expected)

    model_type = fold(_model_type_of(pipeline[0], pipeline[1]))

    def listed(table: dict[str, set[str]]) -> bool:
        labels = table.get(accept_key(model_type)) or set()
        return any(accept_key(n) in labels for n in names)

    if (model_type and agrees(model_type)) or listed(ACCEPTED):
        return bit(shown, "match")

    def close_one(other: str) -> bool:
        labels = set(ACCEPTED.get(accept_key(other)) or ()) | set(CLOSE_LABELS.get(accept_key(other)) or ())
        return agrees(other) or any(accept_key(n) in labels for n in names)

    close = any(close_one(o) for o in CLOSE.get(accept_key(model_type)) or [])
    if listed(BROADER) or any(agrees(a) for a in actuals) or close:
        return bit(shown, "partial")
    if semantic is not None and semantic > PAGE_TYPE_SEMANTIC_MIN:
        return bit(shown, "match")
    return bit(shown, "mismatch")


# 2026-12-13 (user: "if the Page Type matches with speciality then make it a partial match").
NOTE_WORDS = {"note", "notes", "visit", "consult", "consultation", "report", "reports", "data", "record",
              "records", "progress", "office", "clinic", "follow", "up", "evaluation", "exam"}
NO_SPECIALTY = {"", "general", "notapplicable", "unknown", "notfound", "others", "na"}
_LETTERS = rx(r"[a-z]+")
_NON_LETTER = rx(r"[^a-z]")


def _specialty_stem(v: str) -> str:
    return "".join(w for w in _LETTERS.findall(v.lower()) if w not in NOTE_WORDS).replace("h", "")


def specialty_partial(gt: Any, specialty: Any) -> bool:
    spec = _specialty_stem(text(specialty))
    if _NON_LETTER.sub("", text(specialty).lower()) in NO_SPECIALTY or len(spec) < 4:
        return False
    for name in page_type_names(gt):
        stem = _specialty_stem(name)
        if len(stem) >= 4 and edit_distance(stem, spec) <= max(1, js_round(0.2 * max(len(stem), len(spec)))):
            return True
    return False


def _specialty_bits(bits: list[dict], gt: Any, specialty: Any) -> list[dict]:
    label = text(gt)
    if not label or not specialty or not specialty_partial(gt, specialty):
        return bits
    if not bits:
        return bit(label, "partial")
    return [b if b["mark"] == "match" else {**b, "mark": "partial"} for b in bits]


def _turn(value: float) -> int:
    return ((js_round(value) % 360) + 360) % 360


def _rotation_mark(gt: Any, angle: Any, known: bool) -> list[dict]:
    if missing(gt):
        return []
    t = text(gt)
    expected = js_number(t[:-1] if t.endswith("°") else t)
    if not is_finite(expected) or js_round(expected) % 90 != 0:
        return bit(gt, "unknown")
    if not known or angle is None or (isinstance(angle, float) and angle != angle):
        return bit(gt, "unknown")
    side = lambda v: _turn(v) in (90, 270)  # noqa: E731
    # 2026-12-23 (user: "Rotation 90 and 270 show as Match").
    return bit(gt, "match" if _turn(expected) == _turn(angle) or (side(expected) and side(angle)) else "mismatch")


def _sequence_mark(gt: Any, actual: Any, known: bool) -> list[dict]:
    if missing(gt):
        return []
    expected = js_number(text(gt))
    if not is_finite(expected):
        return bit(gt, "unknown")
    if not known or actual is None:
        return bit(gt, "unknown")
    return bit(gt, "match" if expected == actual else "mismatch")


LABEL_FIELDS = ["memberName", "memberDob", "memberId", "dosFrom", "dosTo", "encounterType", "pageType", "codeable",
                "blankPage", "junkPage", "isInvoice", "pageSequence", "rotation", "isVisible", "renderingProvider",
                "providerSignature", "providerCredentials"]


def gt_credentials(gt: dict | None) -> str:
    """Provider Credentials; older rows keep them in providerSignature."""
    own = text((gt or {}).get("providerCredentials"))
    if own and not missing(own):
        return own
    legacy = text((gt or {}).get("providerSignature"))
    return legacy if legacy and not missing(legacy) and yes_no(legacy) is None else ""


def gt_signature(gt: dict | None) -> str:
    """Provider Signature as Yes / No ("" unlabelled). Credentials mean signed (2026-12-09, user)."""
    side = yes_no((gt or {}).get("providerSignature"))
    if side:
        return "Yes" if side == "yes" else "No"
    if gt_credentials(gt):
        return "Yes"
    folded = text((gt or {}).get("providerSignature")).lower()
    return "No" if folded in ("na", "n/a", "not found", "none") else ""


_ANSWERED = rx(r"^(not found|skipped)$", re.I)


def has_ground_truth(gt: dict | None) -> bool:
    """At least one ground-truth cell holds a value (Not Found / Skipped member answers count)."""
    if not gt:
        return False
    if _ANSWERED.search(text(gt.get("memberName"))) or _ANSWERED.search(text(gt.get("memberDob"))):
        return True
    return any(not missing(gt.get(f)) for f in LABEL_FIELDS)


_INVOICE = rx(r"^\s*invoice\b", re.I)


def ground_truth_bits(inp: dict) -> dict[str, list[dict]]:
    gt = inp.get("gt")
    keys = ("memberName", "memberDob", "memberId", "quality", "rotation", "dosFrom", "dosTo", "blankJunk",
            "pageType", "codeable", "pageSequence")
    if not gt:
        return {k: [] for k in keys}
    pt_known = inp["pageTypeKnown"]
    if invoice_flag(gt.get("isInvoice")) and pt_known and _INVOICE.search(text(inp.get("pageType"))):
        page_type = bit(text(gt_page_type_label(gt)) or "Invoice", "match")
    else:
        page_type = _specialty_bits(
            _page_type_mark(gt_page_type_label(gt), [inp.get("pageType"), inp.get("pageSubtype")], pt_known,
                            inp.get("pageTypeSemantic")),
            gt_page_type_label(gt), inp.get("pageSpecialty") if pt_known else None)
    return {
        "memberName": _yes_found_mark(gt.get("memberName"), inp.get("memberName"), inp["memberKnown"]),
        "memberDob": _dob_mark(gt.get("memberDob"), inp.get("memberDob"), inp["memberKnown"]),
        "memberId": _dob_mark(gt.get("memberId"), inp.get("memberId"), inp["memberKnown"]),
        "quality": _visibility_mark(gt.get("isVisible")),
        "rotation": _rotation_mark(gt.get("rotation"), inp.get("orientationAngle"), inp["rotationKnown"]),
        "dosFrom": _date_mark(gt.get("dosFrom"), inp.get("dosFrom"), inp["dosKnown"]),
        "dosTo": _date_mark(gt.get("dosTo"), inp.get("dosTo"), inp["dosKnown"]),
        "blankJunk": _blank_junk_mark(gt, inp.get("blankOrJunk"), inp["junkKnown"]),
        "pageType": page_type,
        "codeable": _codeable_mark(gt.get("codeable"), inp.get("isCodeable"), inp["codeableKnown"]),
        "pageSequence": _sequence_mark(gt.get("pageSequence"), inp.get("actualSequence"), inp["sequenceKnown"]),
    }
