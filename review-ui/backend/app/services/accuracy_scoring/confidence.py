"""Page and chart confidence levels (review-ui/frontend/src/confidenceLevel.ts), as the scorer uses them.

2026-12-13 (user: "Averages doesn't work"): each metric's confidence is scored 1-5 through its own table
(confidenceScores.json); the page's score is the weighted sum over 5 x the weights, banded by the page
zones. A chart averages its pages' scores, a critical page counting twice. 2026-12-27 (user): no
calibration curves: the stored confidence as is.

``extracted_matches(page)`` returns the metrics only the Extracted value matched (score.py supplies it):
their confidence is the Extracted value's (2026-12-03, user).
"""
from __future__ import annotations

import re
from typing import Any, Callable

from ._js import js_round, num, rx, trim
from .final_view import final_view
from .ground_truth import _load

_SCORES = _load("confidenceScores.json")
ZONES = _SCORES["page_zones"]
HIGH_AT = ZONES["high_at"]
LOW_BELOW = ZONES["medium_at"]
METRIC_SCORES: dict[str, list[list[float]]] = _SCORES["metrics"]
FLOOR = 0.2
NOT_FOUND_CONFIDENCE = 0.9
MEMBER_NOT_FOUND = NOT_FOUND_CONFIDENCE
MEMBER_PARTIAL_CAP = 0.79  # 2027-01-02 (user): only one of name / DOB found -> at most this
FINAL_DIFFERS_CAP = 0.9

CONFIDENCE_FIELDS = [
    ("member", "Member Verification"),
    ("dos", "DOS"),
    ("blank_junk", "Blank / Junk"),
    ("page_type", "Page Type"),
    ("codability", "Codability"),
    ("provider", "Provider Signature"),
    ("orientation", "Orientation"),
]
BLANK_JUNK_FIELDS = {"blank_junk", "codability"}
CRITICAL_PAGE_TYPES = ["Discharge Summary", "Operative Note", "Procedure Note"]
CRITICAL_WEIGHT = 1  # 2026-12-30 (user: "make it equal"): critical pages no longer x2
JUNK_WEIGHT = 0.5  # 2026-12-30 (user): a Junk page counts 0.5

ExtractedMatches = Callable[[dict], "set[str] | frozenset[str]"]


def round4(value: float) -> float:
    return js_round(value * 10000) / 10000


def band(value: float) -> str:
    return "high" if value >= HIGH_AT else "medium" if value >= LOW_BELOW else "low"


def page_bucket(value: float, lowest_score: float) -> dict:
    if value >= ZONES["very_high_at"]:
        return {"level": "high", "veryHigh": True, "value": value}
    if value >= HIGH_AT and lowest_score >= ZONES["high_min_score"]:
        return {"level": "high", "veryHigh": False, "value": value}
    if value >= LOW_BELOW and lowest_score >= ZONES["medium_min_score"]:
        return {"level": "medium", "veryHigh": False, "value": value}
    return {"level": "low", "veryHigh": False, "value": value}


def metric_weight(key: str) -> float:
    found = _SCORES["weights"].get(key)
    return found if isinstance(found, (int, float)) and not isinstance(found, bool) else 1


def score_level(score: float) -> str:
    return "high" if score >= 5 else "medium" if score >= 3 else "low"


def metric_score(key: str, value: float) -> float:
    pct = js_round(value * 10000) / 100
    for lowest, score in METRIC_SCORES.get(key) or []:
        if pct >= lowest:
            return score
    return 1


_WS_RUN = rx(r"\s+")


def _plain(value: Any) -> str:
    return _WS_RUN.sub(" ", trim(value).lower())


def _codable_side(value: Any) -> str:
    t = _plain(value)
    if not t or "sure" in t:
        return ""
    if "discharge" in t:
        return "discharge"
    return "non_codable" if re.search("non|not", t) else "codable" if "cod" in t else t


def _found(value: Any) -> bool:
    t = trim(value).lower()
    return t not in ("", "not found")


def final_differs(page: dict, key: str) -> bool:
    """The page's Final value is there and differs from its Extracted value."""
    if key == "page_type":
        own = _plain(page.get("pageType"))
        if not own or own == "not available":
            return False
        return bool(_plain(page.get("finalPageType"))) and _plain(page.get("finalPageType")) != own
    if key == "codability":
        fin, own = _codable_side(page.get("finalCodeable")), _codable_side(page.get("isCodeable"))
        return bool(fin and own) and fin != own
    if key == "dos":
        def real(v: Any) -> str:
            return _plain(v) if _found(v) and not _plain(v).startswith("2222") else ""
        fin_from = real(page.get("finalDosFrom"))
        if not fin_from:
            return False
        fin_to = real(page.get("finalDosTo")) or fin_from
        own_from = real(page.get("dosFrom"))
        own_to = real(page.get("dosTo")) or own_from
        return fin_from != own_from or fin_to != own_to
    return False


def _dated(page: dict) -> bool:
    def real(v: Any) -> bool:
        return _found(v) and not trim(v).startswith("2222")
    return real(page.get("finalDosFrom")) or real(page.get("dosFrom"))


def _raw_value(page: dict, key: str) -> float | None:
    stored = num((page.get("finalConfidences") or {}).get(key))
    if stored is not None:
        return stored
    # Rows written before the Final confidences: the stage's own number.
    if key == "dos":
        return num(page.get("dosConfidence"))
    if key == "page_type":
        return num(page.get("pageTypeConfidence"))
    if key == "blank_junk":
        return num(page.get("blankJunkConfidence"))
    if key == "orientation":
        return num((page.get("measuredConfidences") or {}).get("orientation"))
    return None


def _extracted_confidence(page: dict, key: str) -> float | None:
    if key == "page_type":
        return num(page.get("pageTypeConfidence"))
    if key == "codability":
        own = num(page.get("codabilityConfidence"))
        return own if own is not None else num(page.get("pageTypeConfidence"))
    if key == "dos":
        return num(page.get("dosConfidence"))
    return None


def _side_value(page: dict, key: str, extracted_matches: ExtractedMatches | None) -> float | None:
    if extracted_matches is not None and key in extracted_matches(page):
        own = _extracted_confidence(page, key)
        if own is not None:
            return own
    return _raw_value(page, key)


def _field_value(page: dict, key: str, final_only: bool, extracted_matches: ExtractedMatches | None) -> float | None:
    final_conf = page.get("finalConfidences") or {}
    if key == "member":
        # 2026-11-23 (user): the average of Member Name and DOB; a field not found reads 90% (2026-12-01).
        # 2027-01-02 (user): the member LLM answered -- its confidence, Not Found too.
        llm = final_conf.get("member_llm")
        if isinstance(llm, (int, float)) and not isinstance(llm, bool):
            return round4(float(llm))
        scored = any(isinstance(v, (int, float)) and not isinstance(v, bool) for v in final_conf.values())
        raw = [_raw_value(page, "member_name"), _raw_value(page, "member_dob")]
        if not scored and all(v is None for v in raw):
            return None
        # 2027-01-02 (user: "let the algo/rerun handle that"): a Not Found field reads what the pipeline stored.
        parts = [raw[0], raw[1]]
        total = 0.0
        for v in parts:
            total += MEMBER_NOT_FOUND if v is None else v
        # 2027-01-02 (user): only one of name / DOB found -> at most MEMBER_PARTIAL_CAP.
        if _found(page.get("memberName")) != _found(page.get("memberDob")):
            return round4(min(total / len(parts), MEMBER_PARTIAL_CAP))
        return round4(total / len(parts))
    if key == "dos" and len(final_conf) and not _dated(page):
        return NOT_FOUND_CONFIDENCE
    value = _side_value(page, key, extracted_matches)
    if value is None:
        return None
    # 2026-12-03 (user): a Final value that differs from the Extracted reads at most 90% (not on Final only).
    return round4(min(value, FINAL_DIFFERS_CAP) if not final_only and final_differs(page, key) else value)


def feature_confidences(page: dict, *, final_only: bool, extracted_matches: ExtractedMatches | None) -> dict[str, float]:
    out: dict[str, float] = {}
    for key, _ in CONFIDENCE_FIELDS:
        value = _field_value(page, key, final_only, extracted_matches)
        if value is not None:
            out[key] = value
    return out


_INVOICE = rx(r"^\s*invoice\b", re.I)


def is_blank_junk_or_duplicate(page: dict) -> bool:
    # 2026-12-02 (user): a Junk / Invoice page counts every feature.
    if _INVOICE.search(page.get("finalPageType") or page.get("pageType") or ""):
        return page.get("isDuplicate") is True
    return page.get("isDuplicate") is True or trim(page.get("blankOrJunk") or "").lower().startswith("yes")


def page_confidence(page: dict, *, final_only: bool, extracted_matches: ExtractedMatches | None) -> dict:
    page = final_view(page)
    only = BLANK_JUNK_FIELDS if is_blank_junk_or_duplicate(page) else None
    fields = []
    for key, label in CONFIDENCE_FIELDS:
        if only and key not in only:
            continue
        value = _field_value(page, key, final_only, extracted_matches)
        if value is None:
            continue
        score = metric_score(key, value)
        fields.append({"key": key, "label": label, "value": value, "level": score_level(score), "score": score})
    counts = {"high": 0, "medium": 0, "low": 0}
    for f in fields:
        counts[f["level"]] += 1
    if not fields:
        return {"level": None, "value": None, "nps": None, "score": None, "counts": counts, "fields": fields}
    nps = (counts["high"] - counts["low"]) / len(fields)
    total = 0.0
    for f in fields:
        total += metric_weight(f["key"]) * f["score"]
    points = js_round(100 * total) / 100
    weights = 0.0
    for f in fields:
        weights += metric_weight(f["key"])
    max_points = 5 * weights
    score = round4(points / max_points)
    bucket = page_bucket(score, min(f["score"] for f in fields))
    return {"level": bucket["level"], "value": bucket["value"], "nps": nps, "score": bucket["value"],
            "points": points, "maxPoints": max_points, "counts": counts, "fields": fields,
            "veryHigh": bucket["veryHigh"]}


def is_junk_page(page: dict[str, Any]) -> bool:
    """A page whose Blank / Junk is Yes (Junk), not a Junk / Invoice page (2026-12-30, user: weighs 0.5)."""
    if str(page.get("finalPageType") or page.get("pageType") or "").strip().lower().startswith("invoice"):
        return False
    return bool(re.match(r"\s*yes\s*\(\s*junk", str(page.get("blankOrJunk") or ""), re.IGNORECASE))


def capped_chart_level(level: str, counts: dict[str, int]) -> str:
    """2026-12-30 (user): more than half the pages Low -> Low; fewer than a quarter High -> not High."""
    n = sum(counts.values())
    if not n:
        return level
    if counts["low"] > n / 2:
        return "low"
    if level == "high" and counts["high"] < n / 4:
        return "medium"
    return level


def is_critical_page_type(page_type: Any) -> bool:
    family = trim((page_type or "").split(" (")[0]).lower()
    return any(t.lower() == family for t in CRITICAL_PAGE_TYPES)


def chart_score(pages: list[dict]) -> dict | None:
    if not pages:
        return None
    total = weight = 0.0
    critical_low = 0
    counts = {"high": 0, "medium": 0, "low": 0}
    for p in pages:
        w = JUNK_WEIGHT if p.get("junk") else CRITICAL_WEIGHT if p["critical"] else 1
        counts[p["level"]] += 1
        total += p["value"] * w
        weight += w
        if p["level"] == "low" and p["critical"]:
            critical_low += 1
    value = js_round(max(FLOOR, total / weight) * 10000) / 10000
    return {"value": value, "level": capped_chart_level(band(value), counts), "reason": "", "criticalLow": critical_low}


def chart_confidence(pages: list[dict], *, final_only: bool, extracted_matches: ExtractedMatches | None) -> dict:
    counts = {"high": 0, "medium": 0, "low": 0}
    by_level: dict[str, list[int]] = {"high": [], "medium": [], "low": []}
    scored = []
    very_high = 0
    for page in pages:
        pc = page_confidence(page, final_only=final_only, extracted_matches=extracted_matches)
        if not pc["level"] or pc["value"] is None:
            continue
        counts[pc["level"]] += 1
        if pc.get("veryHigh"):
            very_high += 1
        by_level[pc["level"]].append(page["pageNumber"])
        scored.append({"level": pc["level"], "value": pc["value"], "critical": is_critical_page_type(page.get("finalPageType")),
                       "junk": is_junk_page(page)})
    score = chart_score(scored)
    if not score:
        return {"level": None, "value": None, "reason": None, "counts": counts, "pages": by_level, "veryHigh": very_high}
    return {"level": score["level"], "value": score["value"], "reason": score["reason"], "counts": counts,
            "pages": by_level, "veryHigh": very_high}
