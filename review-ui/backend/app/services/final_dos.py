"""The Final DOS review-ui shows and scores (2026-12-03/04, user).

1. Final = the page's Extracted DOS, a date or Not Found. The pipeline's own Final (the
   continuity rule: the document's date carried to its pages) is not shown.
2. On a non-first page of a document (Continue / Last), when the Extracted DOS is Key/Value
   Extract's accepted + selected date and its rule score x model score is under 0.30: Not Found,
   confidence 1 - (score x model score), at most 0.80.
3. The accepted + selected date kept: its model score.
4. Where the pipeline's Final differs from the Extracted DOS: that confidence x 0.90, at most 0.90
   (not on rule 2's Not Found).

The page then carries ``finalDosDerived``. The frontend is unchanged: it shows the Final DOS, or the
Extracted one when the Final is empty, so a page with no Extracted DOS gets an empty Final (it
shows Not Found) and rule 2's Not Found is sent as the text "Not Found".
"""
from __future__ import annotations

import re
from datetime import date
from typing import Any, Optional

WEAK_CONTINUATION_BELOW = 0.30
WEAK_NOT_FOUND_CAP = 0.80
PIPELINE_DIFFERS_FACTOR = 0.90
PIPELINE_DIFFERS_MAX = 0.90
NOT_FOUND_CONFIDENCE = 0.90
NOT_FOUND = "Not Found"

_MONTHS = {m: i for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], start=1)}


def iso_date(value: Any) -> Optional[str]:
    """A date as YYYY-MM-DD: ISO, M/D/Y (2- or 4-digit year) or '12 Feb 2026' / 'Feb 12, 2026'.
    None when it is no date (empty, Not Found, a 2222 placeholder)."""
    if value is None:
        return None
    if isinstance(value, date):
        return value.isoformat()[:10]
    text = str(value).strip()
    if not text or text.startswith("2222"):
        return None
    hit = re.match(r"(\d{4})-(\d{1,2})-(\d{1,2})", text)
    if hit:
        y, m, d = (int(g) for g in hit.groups())
    elif hit := re.search(r"\b(\d{1,2})[/.-](\d{1,2})[/.-](\d{2,4})\b", text):
        m, d, y = (int(g) for g in hit.groups())
        y += 2000 if y < 100 else 0
    elif hit := re.search(r"\b([A-Za-z]{3})[a-z]*\.?\s+(\d{1,2}),?\s+(\d{4})\b", text):
        m, d, y = _MONTHS.get(hit.group(1).lower(), 0), int(hit.group(2)), int(hit.group(3))
    elif hit := re.search(r"\b(\d{1,2})\s+([A-Za-z]{3})[a-z]*\.?,?\s+(\d{4})\b", text):
        d, m, y = int(hit.group(1)), _MONTHS.get(hit.group(2).lower(), 0), int(hit.group(3))
    else:
        return None
    try:
        return date(y, m, d).isoformat()
    except ValueError:
        return None


def _number(value: Any) -> Optional[float]:
    try:
        return float(value) if value not in (None, "") and not isinstance(value, bool) else None
    except (TypeError, ValueError):
        return None


def selected_kv_dos(rows: Any) -> Optional[dict[str, Any]]:
    """Key/Value Extract's DOS row it accepted and selected: its date, rule score and model score."""
    for row in rows if isinstance(rows, list) else []:
        if not (isinstance(row, dict) and row.get("accepted") and row.get("selected")):
            continue
        value = str(row.get("dos_from") or row.get("value") or "").strip()
        if value:
            return {"date": value, "score": _number(row.get("score")),
                    "modelScore": _number(row.get("model_score"))}
    return None


def _product(kv: dict[str, Any]) -> Optional[float]:
    score, model = _number(kv.get("score")), _number(kv.get("modelScore"))
    if score is not None and model is not None:
        return score * model
    return model if model is not None else score


def derive_final_dos(page: dict[str, Any]) -> dict[str, Any]:
    """The Final DOS fields for a page (camelCase, as ImagingPageResult): reads dosFrom, dosTo,
    dosConfidence, finalDosFrom, finalDosTo, finalConfidences, documentPosition, dosKvSelected."""
    own_from, own_to = iso_date(page.get("dosFrom")), iso_date(page.get("dosTo"))
    own_to = own_to or own_from
    pipe_from, pipe_to = iso_date(page.get("finalDosFrom")), iso_date(page.get("finalDosTo"))
    pipe_to = pipe_to or pipe_from
    final_from, final_to = own_from, own_to
    weak_not_found = False
    if own_from:
        confidence = _number(page.get("dosConfidence"))
        kv = page.get("dosKvSelected")
        if isinstance(kv, dict) and iso_date(kv.get("date")) == own_from:
            product = _product(kv)
            position = str(page.get("documentPosition") or "").strip().lower()
            if position in ("continue", "last") and product is not None and product < WEAK_CONTINUATION_BELOW:
                final_from = final_to = NOT_FOUND
                confidence = min(WEAK_NOT_FOUND_CAP, 1 - product)
                weak_not_found = True
            elif _number(kv.get("modelScore")) is not None:
                confidence = _number(kv.get("modelScore"))
    else:
        confidence = NOT_FOUND_CONFIDENCE
    if (not weak_not_found and confidence is not None and pipe_from
            and (pipe_from, pipe_to) != (own_from, own_to)):
        confidence = min(PIPELINE_DIFFERS_MAX, confidence * PIPELINE_DIFFERS_FACTOR)
    confidences = page.get("finalConfidences")
    if isinstance(confidences, dict):
        confidences = dict(confidences)
        if confidence is not None:
            confidences["dos"] = round(confidence, 4)
    return {
        "finalDosFrom": final_from,
        "finalDosTo": final_to,
        "finalConfidences": confidences,
        "finalDosDerived": True,
    }


# The inputs a page view row already has, read for the accuracy report and Manual Review.
INPUTS_SQL = """
SELECT c.chart_name, p.page_name, d.confidence,
       a.extraction_fields -> 'fields' -> 'dos',
       to_jsonb(k) ->> 'position'
  FROM chart_list c
  JOIN page_list p ON p.chart_id = c.id
  LEFT JOIN dos_extraction_results d ON d.page_id = p.id
  LEFT JOIN additional_page_details a ON a.page_id = p.id
  LEFT JOIN page_continuity_results k ON k.page_id = p.id
 WHERE c.chart_name = ANY(%s)
"""


def read_inputs(cur: Any, chart_names: list[str]) -> dict[tuple[str, str], dict[str, Any]]:
    """(chart, page_name) -> the extra inputs (dosConfidence, dosKvSelected, documentPosition)."""
    cur.execute(INPUTS_SQL, (chart_names,))
    out: dict[tuple[str, str], dict[str, Any]] = {}
    for chart, page_name, confidence, kv_rows, position in cur.fetchall():
        out[(str(chart), str(page_name))] = {
            "dosConfidence": _number(confidence),
            "dosKvSelected": selected_kv_dos(kv_rows),
            "documentPosition": position,
        }
    return out


def apply(page: Any, extra: Optional[dict[str, Any]] = None) -> Any:
    """An ImagingPageResult with its Final DOS derived (``extra``: inputs it lacks)."""
    values = page.model_dump()
    updates = {k: v for k, v in (extra or {}).items() if values.get(k) is None and v is not None}
    values.update(updates)
    return page.model_copy(update={**updates, **derive_final_dos(values)})
