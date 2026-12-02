"""Chart confidence for the History list (2026-11-19, user).

The same rule as the frontend's ``confidenceLevel.ts`` (keep the two in step):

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
from typing import Any, Iterable, Optional

HIGH_AT = 0.8
LOW_BELOW = 0.5
FLOOR = 0.2
# The % never contradicts the level (2026-11-19, user): Medium at most 79%, Low at most 49%.
LEVEL_CAP = {"high": 1.0, "medium": 0.79, "low": 0.49}

# 2026-11-23 (user): a Low page of these Final page types (their family) makes the chart Low, and
# they count twice in its score.
CRITICAL_PAGE_TYPES = ("Discharge Summary", "Operative Note", "Procedure Note")
CHART_WEIGHTS = {"high": 1.0, "medium": 0.6, "low": 0.0}
CRITICAL_WEIGHT = 2.0

# 2026-11-23 (user): a member field with no confidence (not found) reads this; 0.90 since
# 2026-12-01 (user), as every Not Found (a DOS with none too).
NOT_FOUND = 0.9
MEMBER_NOT_FOUND = NOT_FOUND
# 2026-12-01 (user): 5 points off the page's average for each feature below 75%.
PENALTY_BELOW = 0.75
PENALTY_EACH = 0.05
# 2026-12-02 (user): Blank / Junk is penalised from below 95% (not 75%).
PENALTY_BELOW_FEATURE = {"blank_junk": 0.95}
# 2026-12-02 (user): never High -- a short page, or a DOS below 75% -- the page reads at most Medium.
MEDIUM_CAP = 0.79
DOS_CAP_BELOW = 0.75
SHORT_PAGE = "short_page"
FEATURES = ["member", "dos", "blank_junk", "page_type", "codability", "provider", "orientation"]
BLANK_JUNK_FEATURES = {"blank_junk", "codability"}


def band(value: float) -> str:
    return "high" if value >= HIGH_AT else "medium" if value >= LOW_BELOW else "low"


# Per-feature cuts (High at, Low below), as the frontend: Orientation High from 90%, Low under 60%
# (2026-11-25, user; was 95% / 75%); DOS High from 75%; Blank / Junk and Provider Signature High from 99% (2026-11-24,
# user; was 95%), Low under 75%. Others: 80% / 50%.
FEATURE_CUTS = {"blank_junk": (0.99, 0.75), "provider": (0.99, 0.75), "orientation": (0.90, 0.60),
                "dos": (0.75, 0.50)}


def band_for(key: str, value: float) -> str:
    """A feature's level by its own cuts (FEATURE_CUTS), else the usual 80% / 50%."""
    high_at, low_below = FEATURE_CUTS.get(key, (HIGH_AT, LOW_BELOW))
    return "high" if value >= high_at else "medium" if value >= low_below else "low"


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


def is_discharge_summary(page_type: Any) -> bool:
    return str(page_type or "").split(" (")[0].strip().lower() == "discharge summary"


def page_level(confidences: Any, blank_junk_or_duplicate: bool,
               measured: Any = None, page_type: Any = None,
               calibration: Optional[dict[str, Any]] = None,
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
            if key in (calibration or {}):
                # 2026-11-24 (user): Page Type / Codability through their fitted curve, as the frontend.
                from app.services.confidence_calibration import apply

                values[key] = apply(calibration[key], values[key])
            # 2026-11-30 (user): the Discharge Summary Codability cap (49%) is undone, as the frontend.
    if not values:
        return None
    # 2026-11-30 (user): the Page Score (the features' average) is the value; its band the level.
    # 2026-12-01 (user): less 5 points for each feature below 75%.
    # 2026-12-02 (user): Blank / Junk from below 95%.
    low = sum(1 for k, v in values.items() if v < PENALTY_BELOW_FEATURE.get(k, PENALTY_BELOW))
    score = round(max(FLOOR, sum(values.values()) / len(values) - PENALTY_EACH * low), 4)
    # 2026-12-02 (user): a short page, or a DOS below 75%, is never High.
    short = isinstance(review_fields, list) and SHORT_PAGE in review_fields
    if short or (values.get("dos") is not None and values["dos"] < DOS_CAP_BELOW):
        score = min(score, MEDIUM_CAP)
    return band(score), score, is_critical(page_type)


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
        counts[level] += 1
        w = CRITICAL_WEIGHT if critical else 1.0
        # 2026-11-30 (user): the page's score (was its level's weight, CHART_WEIGHTS).
        total += float(page[1]) * w
        weight += w
    n = sum(counts.values())
    if not n:
        return {"level": None, "value": None, "reason": None, "counts": counts}
    value = round(max(FLOOR, total / weight), 4)  # rounded first: 80% exactly is High
    # 2026-11-23 (user): the level is the score's band, no guardrails.
    level, reason = ("high" if value >= HIGH_AT else "medium" if value >= LOW_BELOW else "low"), ""
    return {"level": level, "value": round(value, 4), "reason": reason, "counts": counts}


_PAGES_SQL = """
SELECT c.chart_name, to_jsonb(f) -> 'confidences', b.blank_junk_flag, q.quality_detail -> 'confidences',
       f.page_type, to_jsonb(f) -> 'review_fields'
  FROM chart_list c
  JOIN page_list p ON p.chart_id = c.id
  LEFT JOIN imaging_final f ON f.page_id = p.id
  LEFT JOIN ocr_quality_results q ON q.page_id = p.id
  LEFT JOIN v_page_blank_junk_final b ON b.page_id = p.id
 WHERE c.chart_name = ANY(%s)
"""

_BLANK_JUNK_FLAGS = {"blank", "junk", "duplicate"}


def for_charts_postgres(database_url: str, db_schema: str, names: list[str]) -> dict[str, dict[str, Any]]:
    from app.services.db import connection

    from app.services import confidence_calibration

    calibration = confidence_calibration.load(database_url, db_schema)
    pages: dict[str, list[Optional[tuple]]] = {name: [] for name in names}
    with connection(database_url, db_schema) as conn, conn.cursor() as cur:
        cur.execute(_PAGES_SQL, (names,))
        for chart, confidences, flag, measured, page_type, review in cur.fetchall():
            bj = str(flag or "").strip().lower() in _BLANK_JUNK_FLAGS
            # 2026-12-02 (user): a Junk / Invoice page counts every feature, as any other page.
            if bj and str(flag or "").strip().lower() == "junk" and str(page_type or "").strip().lower().startswith("invoice"):
                bj = False
            pages.setdefault(str(chart), []).append(
                page_level(confidences, bj, measured, page_type, calibration, review))
    return {name: chart_level(found) for name, found in pages.items()}


def for_charts_cosmos(names: list[str]) -> dict[str, dict[str, Any]]:
    from app.core.config import get_settings
    from app.services import backend, confidence_calibration
    from app.store.cosmos import summaries

    # The Page Type / Codability curves, as the Postgres twin applies them (2026-11-25).
    settings = get_settings()
    calibration = confidence_calibration.load(settings.database_url, settings.db_schema)

    found = summaries.current(backend.cosmos(), names)
    out: dict[str, dict[str, Any]] = {}
    for name in names:
        summary = found.get(name)
        if summary is None:
            out[name] = chart_level([])
            continue
        document = summaries.document(summary)
        out[name] = chart_level(
            page_level(page.finalConfidences or {},
                       page.isDuplicate is True or (str(page.blankOrJunk or "").strip().lower().startswith("yes")
                                                    and not str(page.finalPageType or page.pageType or "").strip().lower().startswith("invoice")),
                       page.measuredConfidences or {}, page.finalPageType, calibration, page.reviewFields)
            for page in document.pages
        )
    return out
