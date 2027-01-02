"""Chart confidence for the History list (2026-11-19, user).

The same rule as the frontend's ``confidenceLevel.ts`` (keep the two in step):

* 2026-12-13 (user: "Averages doesn't work"): each counted feature is scored 1-5 from its confidence
  through its table in ``app/data/confidenceScores.json`` (the frontend's copy is identical); the
  page's score is the sum over 5 x features (0-1), weighted (Page Type and Codability 0.5), banded by the page
  zones (High 0.90+, Medium 0.50+, else Low; confidenceScores.json page_zones). The average / penalty rule below is history.

* Features: the accuracy list's seven -- Member Verification (the average of Member Name and
  Member DOB), DOS, Blank / Junk, Page Type, Codability, Provider Signature, Orientation -- each
  from ``imaging_final.confidences``. A Blank / Junk or duplicate page counts Blank / Junk and
  Codability only. High >= 0.80, Medium 0.50-0.80, Low < 0.50.
* Page (2026-11-30, user): the Page Score -- the plain average of the counted features' confidences,
  at least the 20% floor -- is the page's value, and its level is that score banded (was NPS-like,
  2026-11-22 to 11-29).
* Chart (2026-11-30, user): the average of its pages' scores, a critical page (CRITICAL_PAGE_TYPES by
  its Final page type) counting twice, banded (High 0.80+, Medium 0.50-0.80, Low under 0.50); was
  the pages' levels weighted High 1.0 / Medium 0.6 / Low 0 (2026-11-23 to 11-29).
* A page's % is capped by its level: Medium at most 79%, Low at most 49% (LEVEL_CAP).
"""

from __future__ import annotations

import json
import re
from typing import Any, Iterable, Optional

from pathlib import Path

_SCORES = json.loads((Path(__file__).resolve().parents[1] / "data" / "confidenceScores.json").read_text(encoding="utf-8"))
METRIC_SCORES: dict[str, list[list[float]]] = _SCORES["metrics"]
HIGH_AT = float(_SCORES["page_zones"]["high_at"])
LOW_BELOW = float(_SCORES["page_zones"]["medium_at"])
FLOOR = 0.2


def metric_score(key: str, value: float) -> int:
    """A feature's score 1-5 from its confidence (0-1) through its table; 1 under every row."""
    pct = round(float(value) * 10000) / 100
    for lowest, score in METRIC_SCORES.get(key, []):
        if pct >= lowest:
            return int(score)
    return 1


def metric_weight(key: str) -> float:
    """A feature's weight in the page score (confidenceScores.json weights; 2026-12-13, user: Page Type
    and Codability 0.5 each); 1 when not listed."""
    found = (_SCORES.get("weights") or {}).get(key)
    return float(found) if isinstance(found, (int, float)) else 1.0


def score_level(score: int) -> str:
    """High 5, Medium 4 / 3, Low 2 / 1."""
    return "high" if score >= 5 else "medium" if score >= 3 else "low"
# The % never contradicts the level (2026-11-19, user): Medium at most 79%, Low at most 49%.
LEVEL_CAP = {"high": 1.0, "medium": 0.79, "low": 0.49}

# 2026-11-23 (user): a Low page of these Final page types (their family) makes the chart Low, and
# they count twice in its score.
CRITICAL_PAGE_TYPES = ("Discharge Summary", "Operative Note", "Procedure Note")
CHART_WEIGHTS = {"high": 1.0, "medium": 0.6, "low": 0.0}
CRITICAL_WEIGHT = 1.0  # 2026-12-30 (user: "make it equal"): critical pages no longer x2
JUNK_WEIGHT = 0.5  # 2026-12-30 (user): a Junk page counts 0.5

# 2026-11-23 (user): a member field with no confidence (not found) reads this; 0.90 since
# 2026-12-01 (user), as every Not Found (a DOS with none too).
NOT_FOUND = 0.9
MEMBER_NOT_FOUND = NOT_FOUND
# 2027-01-02 (user: "Not found with found combos ... can't exceed X"): only one of name / DOB found -> at most this.
MEMBER_PARTIAL_CAP = 0.79
# 2026-12-01 (user): 5 points off the page's average for each feature below 75%.
PENALTY_BELOW = 0.75
PENALTY_EACH = 0.05
# 2026-12-02 (user): Blank / Junk is penalised from below 95% (not 75%).
PENALTY_BELOW_FEATURE = {"blank_junk": 0.95}
FEATURES = ["member", "dos", "blank_junk", "page_type", "codability", "provider", "orientation"]
BLANK_JUNK_FEATURES = {"blank_junk", "codability"}


def page_bucket(value: float, lowest_score: int) -> tuple[str, bool, float]:
    """2026-12-13 (user): (level, very_high, value), no caps. Very High 29+ / 30; High 25+ with no metric
    at 3 or below; Medium 18+ with no metric at 1; Low the rest."""
    zones = _SCORES["page_zones"]
    if value >= zones["very_high_at"]:
        return "high", True, value
    if value >= HIGH_AT and lowest_score >= zones["high_min_score"]:
        return "high", False, value
    if value >= LOW_BELOW and lowest_score >= zones["medium_min_score"]:
        return "medium", False, value
    return "low", False, value


def band(value: float) -> str:
    return "high" if value >= HIGH_AT else "medium" if value >= LOW_BELOW else "low"


# Per-feature cuts (High at, Low below), as the frontend: Orientation High from 90%, Low under 60%
# (2026-11-25, user; was 95% / 75%); DOS High from 75%; Blank / Junk and Provider Signature High from 99% (2026-11-24,
# user; was 95%), Low under 75%. Others: 80% / 50%.
FEATURE_CUTS = {"blank_junk": (0.99, 0.75), "provider": (0.99, 0.75), "orientation": (0.90, 0.60),
                "dos": (0.75, 0.50)}


def band_for(key: str, value: float) -> str:
    """A feature's level: its score's (2026-12-13, user; was its own cuts, FEATURE_CUTS)."""
    return score_level(metric_score(key, value))


def _num(value: Any) -> Optional[float]:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def _confidences(value: Any) -> dict[str, Any]:
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return {}
    return value if isinstance(value, dict) else {}


def is_critical(page_type: Any) -> bool:
    family = str(page_type or "").split(" (")[0].strip().casefold()
    return family in {t.casefold() for t in CRITICAL_PAGE_TYPES}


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


def is_discharge_summary(page_type: Any) -> bool:
    return str(page_type or "").split(" (")[0].strip().lower() == "discharge summary"


def page_level(confidences: Any, blank_junk_or_duplicate: bool,
               measured: Any = None, page_type: Any = None,
               review_fields: Any = None) -> Optional[tuple[str, float, bool]]:
    """(level, mean) of one page, or None when it has no feature with a confidence. ``measured``:
    stage 1's measured confidences, for Orientation when the Final ones lack it (as the
    frontend's fieldValue)."""
    conf = dict(_confidences(confidences))
    orientation = _num(_confidences(measured).get("orientation"))
    if conf.get("orientation") is None and orientation is not None:
        conf["orientation"] = orientation
    values: dict[str, float] = {}
    for key in FEATURES:
        if blank_junk_or_duplicate and key not in BLANK_JUNK_FEATURES:
            continue
        if key == "member":
            # 2026-11-23 (user): the average of Name and DOB; one with no confidence (not found) reads
            # MEMBER_NOT_FOUND (0.90 since 2026-12-01).
            parts = [MEMBER_NOT_FOUND if v is None else v
                     for v in (_num(conf.get("member_name")), _num(conf.get("member_dob")))]
            # Only on a page the Final stage scored (any confidence of its own).
            value = sum(parts) / len(parts) if any(_num(v) is not None for v in conf.values()) else None
            # 2027-01-02 (user): only one of name / DOB found (the other has no confidence) -> at most MEMBER_PARTIAL_CAP.
            if value is not None and (_num(conf.get("member_name")) is None) != (_num(conf.get("member_dob")) is None):
                value = min(value, MEMBER_PARTIAL_CAP)
            # 2027-01-02 (user): the member LLM answered -- its confidence, Not Found too.
            if _num(conf.get("member_llm")) is not None:
                value = _num(conf.get("member_llm"))
        elif key == "dos":
            # 2026-12-01 (user): no DOS (none stored on a scored page) reads NOT_FOUND (0.90).
            value = _num(conf.get(key))
            if value is None and any(_num(v) is not None for v in conf.values()):
                value = NOT_FOUND
        else:
            value = _num(conf.get(key))
        if value is not None:
            # 2026-11-24: 4 decimals before banding, as the frontend (round4): 0.79999... is 0.80.
            values[key] = round(value, 4)
            # 2026-11-30 (user): the Discharge Summary Codability cap (49%) is undone, as the frontend.
    return _scored(values, page_type)


def _scored(values: dict[str, float], page_type: Any) -> Optional[tuple[str, float, bool]]:
    if not values:
        return None
    # 2026-12-13 (user: "add the scores ... and then normalize to 100"): each feature's score 1-5, the
    # sum over 5 x features is the page's score; its band the level. (Was the features' average less
    # 5 points per feature under 75%, 2026-11-30 to 12-12.)
    # 2026-12-13 (user): weighted -- Page Type and Codability count half (metric_weight).
    scores = {k: metric_score(k, v) for k, v in values.items()}
    points = sum(metric_weight(k) * s for k, s in scores.items())
    score = round(points / (5 * sum(metric_weight(k) for k in values)), 4)
    level, _very_high, value = page_bucket(score, min(scores.values()))
    return level, value, is_critical(page_type)


def _found(value: Any) -> bool:
    text = str(value or "").strip().lower()
    return text not in ("", "not found")


def _real_date(value: Any) -> bool:
    return _found(value) and not str(value).strip().startswith("2222")


def view_page_level(page: dict[str, Any]) -> Optional[tuple[str, float, bool]]:
    """One page's (level, score, critical) from a page shaped as the page view sends it
    (ImagingPageResult field names): line for line the frontend's pageConfidence on Final
    (confidenceLevel.ts, finalView.ts), so the History list's chart confidence is the one shown
    inside the chart (2026-12-10, user)."""
    final_conf = {k: float(v) for k, v in (page.get("finalConfidences") or {}).items() if _num(v) is not None}
    has_final = page.get("hasFinal") is True
    member_name = page.get("finalMemberName") if has_final else page.get("memberName")
    member_dob = page.get("finalMemberDob") if has_final else page.get("memberDob")
    final_type = page.get("finalPageType")
    duplicate = page.get("isDuplicate") is True
    if str(final_type or page.get("pageType") or "").strip().lower().startswith("invoice"):
        only_bj = duplicate
    else:
        only_bj = duplicate or str(page.get("blankOrJunk") or "").strip().lower().startswith("yes")
    fallback = {"dos": page.get("dosConfidence"), "page_type": page.get("pageTypeConfidence"),
                "blank_junk": page.get("blankJunkConfidence"),
                "orientation": (page.get("measuredConfidences") or {}).get("orientation")}
    values: dict[str, float] = {}
    for key in FEATURES:
        if only_bj and key not in BLANK_JUNK_FEATURES:
            continue
        if key == "member":
            raw = [final_conf.get("member_name"), final_conf.get("member_dob")]
            if not final_conf and all(v is None for v in raw):
                continue
            # 2027-01-02 (user: "let the algo/rerun handle that"): a Not Found field reads what the pipeline stored.
            parts = [_num(raw[0]), _num(raw[1])]
            value: Optional[float] = round(sum(MEMBER_NOT_FOUND if v is None else v for v in parts) / 2, 4)
            if _found(member_name) != _found(member_dob):
                value = min(value, MEMBER_PARTIAL_CAP)
            # 2027-01-02 (user): the member LLM answered -- its confidence, Not Found too.
            if _num(final_conf.get("member_llm")) is not None:
                value = round(float(final_conf["member_llm"]), 4)
        elif key == "dos" and final_conf and not (_real_date(page.get("finalDosFrom")) or _real_date(page.get("dosFrom"))):
            value = NOT_FOUND
        else:
            value = final_conf.get(key)
            if value is None:
                value = _num(fallback.get(key))
            if value is None:
                continue
            value = round(value, 4)
        values[key] = value
    out = _scored(values, final_type)
    # 2026-12-30 (user): (level, score, critical, junk) -- a Junk page weighs 0.5 in the chart.
    return None if out is None else (*out, is_junk_page(page))


def nps_level(counts: dict[str, int]) -> dict[str, Any]:
    """{level, value, nps} from High / Medium / Low counts: (High - Low) / n, value (1 + nps) / 2
    with the floor, banded. Pages over their features and charts over their pages alike."""
    n = sum(counts.values())
    nps = (counts["high"] - counts["low"]) / n
    value = round(max(FLOOR, (1 + nps) / 2), 4)
    return {"level": band(value), "value": round(value, 4), "nps": round(nps, 4)}


def chart_level(pages: Iterable[Optional[tuple]]) -> dict[str, Any]:
    """{level, value, reason, counts} of a chart from its pages' (level, value, critical); None =
    a page not scored (2026-11-30, user: the pages' scores averaged, critical x2; the level is the
    average's band)."""
    counts = {"high": 0, "medium": 0, "low": 0}
    total = weight = 0.0
    for page in pages:
        if page is None:
            continue
        level, critical = page[0], bool(page[2]) if len(page) > 2 else False
        junk = bool(page[3]) if len(page) > 3 else False
        counts[level] += 1
        w = JUNK_WEIGHT if junk else CRITICAL_WEIGHT if critical else 1.0
        # 2026-11-30 (user): the page's score (was its level's weight, CHART_WEIGHTS).
        total += float(page[1]) * w
        weight += w
    n = sum(counts.values())
    if not n:
        return {"level": None, "value": None, "reason": None, "counts": counts}
    value = round(max(FLOOR, total / weight), 4)  # rounded first: 80% exactly is High
    # 2026-11-23 (user): the level is the score's band, no guardrails.
    level, reason = ("high" if value >= HIGH_AT else "medium" if value >= LOW_BELOW else "low"), ""
    level = capped_chart_level(level, counts)
    return {"level": level, "value": round(value, 4), "reason": reason, "counts": counts}


# 2026-12-10 (user: the History list's confidence must be the one shown inside the chart): each
# page's inputs exactly as the page view reads them (store/postgres/repository.py, store/rows.py),
# then view_page_level -- the frontend's pageConfidence.
_PAGES_SQL = """
SELECT c.chart_name,
       f.page_id IS NOT NULL, to_jsonb(f) -> 'confidences', f.page_type, to_jsonb(f) ->> 'page_subtype',
       f.dos_from, to_jsonb(f) ->> 'member_name', to_jsonb(f) ->> 'member_dob',
       q.quality_detail -> 'confidences',
       (CASE WHEN /*LLM*/TRUE AND to_jsonb(b) ->> 'llm_method' = 'llm' THEN to_jsonb(b) ->> 'llm_blank_junk_flag' ELSE b.blank_junk_flag END),
       (CASE WHEN /*LLM*/TRUE AND to_jsonb(b) ->> 'llm_method' = 'llm' THEN to_jsonb(b) ->> 'llm_junk_subtype' ELSE b.junk_subtype END),
       (CASE WHEN /*LLM*/TRUE AND to_jsonb(b) ->> 'llm_method' = 'llm' THEN (to_jsonb(b) ->> 'llm_confidence')::numeric ELSE b.confidence END),
       pc.page_id IS NOT NULL,
       (CASE WHEN /*LLM*/TRUE AND to_jsonb(pc) ->> 'llm_method' = 'llm' THEN to_jsonb(pc) ->> 'llm_page_type' ELSE pc.page_type END),
       (CASE WHEN /*LLM*/TRUE AND to_jsonb(pc) ->> 'llm_method' = 'llm' THEN to_jsonb(pc) ->> 'llm_page_subtype' ELSE pc.page_subtype END),
       (CASE WHEN /*LLM*/TRUE AND to_jsonb(pc) ->> 'llm_method' = 'llm' THEN (to_jsonb(pc) ->> 'llm_confidence')::numeric ELSE pc.confidence END),
       d.page_id IS NOT NULL,
       (CASE WHEN /*LLM*/TRUE AND to_jsonb(d) ->> 'llm_method' IS NOT NULL THEN (to_jsonb(d) ->> 'llm_dos_from')::date ELSE d.date_of_service_from END),
       (CASE WHEN /*LLM*/TRUE AND to_jsonb(d) ->> 'llm_method' IN ('llm', 'not_found', 'rejected')
             THEN (to_jsonb(d) ->> 'llm_confidence')::numeric ELSE d.confidence END),
       (CASE WHEN /*LLM*/TRUE AND to_jsonb(m) ->> 'llm_method' IS NOT NULL THEN to_jsonb(m) ->> 'llm_name' ELSE m.extracted_name END),
       (CASE WHEN /*LLM*/TRUE AND to_jsonb(m) ->> 'llm_method' IS NOT NULL THEN (to_jsonb(m) ->> 'llm_dob')::date ELSE m.extracted_dob END),
       -- The page, and what the No LLM / LLM basis compares (Final vs Extracted: confidenceLevel.ts finalDiffers).
       p.page_name, p.page_number,
       (CASE WHEN /*LLM*/TRUE AND to_jsonb(pc) ->> 'llm_method' = 'llm' THEN to_jsonb(pc) ->> 'llm_classification_category' ELSE pc.classification_category END),
       (CASE WHEN /*LLM*/TRUE AND to_jsonb(d) ->> 'llm_method' IS NOT NULL THEN (to_jsonb(d) ->> 'llm_dos_to')::date ELSE d.date_of_service_to END),
       f.classification_category, f.dos_to
  FROM chart_list c
  JOIN page_list p ON p.chart_id = c.id
  LEFT JOIN imaging_final f ON f.page_id = p.id
  LEFT JOIN ocr_quality_results q ON q.page_id = p.id
  LEFT JOIN blank_junk_classification b ON b.page_id = p.id AND b.is_final
  LEFT JOIN page_classification pc ON pc.page_id = p.id
  LEFT JOIN dos_extraction_results d ON d.page_id = p.id
  LEFT JOIN member_extraction_results m ON m.page_id = p.id
 WHERE c.chart_name = ANY(%s)
 ORDER BY c.chart_name, p.page_number NULLS LAST, p.id
"""


def view_page(row: tuple) -> dict[str, Any]:
    """One _PAGES_SQL row as the page view's fields (store/rows.py page_imaging_fields)."""
    from app.services.imaging_overlays import compose_page_type
    from app.store.rows import NOT_FOUND as ROWS_NOT_FOUND, _CODEABLE_DISPLAY, _blank_junk_ui, _fmt_date

    (_chart, has_final, final_conf, final_type, final_sub, final_from, final_name, final_dob, measured,
     flag, subtype, bj_conf, has_pc, pc_type, pc_sub, pc_conf, has_dos, dos_from, dos_conf,
     member_name, member_dob, page_name, page_number, pc_category, dos_to, final_category, final_to) = row
    page: dict[str, Any] = {"fileName": str(page_name), "pageNumber": int(page_number or 0)}
    flag_text = str(flag or "").strip().lower()
    junk = flag_text in ("blank", "junk")
    invoice = flag_text == "junk" and str(subtype or "") == "Invoice"
    if flag:
        blank, dup, page_type = _blank_junk_ui(flag, subtype)
        page.update(blankOrJunk=blank, isDuplicate=dup, pageType=page_type)
        if bj_conf is not None:
            page.update(pageTypeConfidence=float(bj_conf), blankJunkConfidence=float(bj_conf))
    if has_pc and not junk:
        shown = compose_page_type(pc_type, pc_sub)
        if shown:
            page["pageType"] = shown
        key = str(pc_category or "").strip()
        page["isCodeable"] = _CODEABLE_DISPLAY.get(key, key or "Not Sure")
        if pc_conf is not None:
            page["pageTypeConfidence"] = float(pc_conf)
    if str(page.get("pageType") or "").strip() == "Not Available" and not page.get("isCodeable"):
        page["isCodeable"] = "Not Sure"
    if has_dos and (not junk or invoice):
        page["dosFrom"] = _fmt_date(dos_from)
        page["dosTo"] = _fmt_date(dos_to)
        if dos_conf is not None:
            page["dosConfidence"] = float(dos_conf)
    page.update(memberName=member_name, memberDob=_fmt_date(member_dob))
    measured = _confidences(measured)
    if measured:
        page["measuredConfidences"] = {k: float(v) for k, v in measured.items() if _num(v) is not None}
    if has_final:
        # Numbers only (2026-12-12): imaging_final.confidences also holds member_raw (nested);
        # ImagingPageResult.finalConfidences is {metric: number}, as rows.py reads it.
        numeric = {k: float(v) for k, v in _confidences(final_conf).items()
                   if isinstance(v, (int, float)) and not isinstance(v, bool)}
        page.update(hasFinal=True, finalConfidences=numeric,
                    finalMemberName=final_name or None, finalMemberDob=(str(final_dob)[:10] if final_dob else None),
                    finalPageType=compose_page_type(final_type, final_sub) or None,
                    finalDosFrom=_fmt_date(final_from) or ROWS_NOT_FOUND,
                    finalDosTo=_fmt_date(final_to) if final_from else ROWS_NOT_FOUND,
                    finalCodeable=_CODEABLE_DISPLAY.get(final_category or ""))
    return page


def view_pages(database_url: str, db_schema: str, names: list[str]) -> dict[str, list[dict[str, Any]]]:
    """Every page of each chart, as the page view's fields (view_page), in page order."""
    from app.services.db import connection
    from app.services import extracted_mode

    out: dict[str, list[dict[str, Any]]] = {name: [] for name in names}
    with connection(database_url, db_schema) as conn, conn.cursor() as cur:
        from app.services import final_source

        ready = final_source.table_ready(cur, database_url) if final_source.llm() else False
        cur.execute(final_source.sql(extracted_mode.sql(_PAGES_SQL), ready=ready), (names,))
        for row in cur.fetchall():
            out.setdefault(str(row[0]), []).append(view_page(row))
    return out


def for_charts_postgres(database_url: str, db_schema: str, names: list[str]) -> dict[str, dict[str, Any]]:
    pages = view_pages(database_url, db_schema, names)
    return {name: chart_level(view_page_level(page) for page in pages.get(name, [])) for name in names}


def for_charts_cosmos(names: list[str]) -> dict[str, dict[str, Any]]:
    from app.services import backend
    from app.store.cosmos import summaries

    found = summaries.current(backend.cosmos(), names)
    out: dict[str, dict[str, Any]] = {}
    for name in names:
        summary = found.get(name)
        if summary is None:
            out[name] = chart_level([])
            continue
        document = summaries.document(summary)
        # The chart view's own pages (2026-12-10, user): scored as the frontend scores them.
        out[name] = chart_level(view_page_level(page.model_dump()) for page in document.pages)
    return out
