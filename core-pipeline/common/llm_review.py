"""Each page's and each chart's LLM review as JSON (2026-12-27, user), from staging/llm_checks.csv.

Page (the page document's ``llm_review_required``), one entry per check the chart's stages ran:
    {"readability": {"stage": "ocr_final2", "llm_required": "yes", "case": "Q2", "sent": "yes",
                     "not_sent_why": "", "extracted": "...", "llm_answer": "...", "llm_confidence": 0.9,
                     "kept": "...", "confidence": 0.9, "agrees": "no", "error": "", "model": "...",
                     "prompt_version": "...", "input_tokens": 812, "output_tokens": 40, "cost": 0.00021},
     "dos": {"llm_required": "no"}}
Chart (the chart document's ``llm_review_required``, and the run's usage document), per check and in total:
    {"readability": {"pages_flagged": 3, "sent": 3, "not_sent": 0, "answered": 3, "agrees": 2, "changed": 1,
                     "failed": 0, "agree_rate": 0.6667, "input_tokens": 2400, "output_tokens": 120, "cost": 0.0006},
     "total": {...}}
Cosmos only: the SQL store keeps no column for either (chart_llm_cost holds the chart's cost there).
"""
from __future__ import annotations

import logging
from typing import Any, Iterable, Optional

logger = logging.getLogger(__name__)

TEXT = ("stage", "case", "sent", "not_sent_why", "extracted", "llm_answer", "kept", "agrees", "error", "model",
        "prompt_version")
NUMBERS = ("llm_confidence", "confidence")
TOKENS = ("input_tokens", "output_tokens")


def _number(value: Any) -> Optional[float]:
    try:
        return None if value in (None, "") else float(value)
    except (TypeError, ValueError):
        return None


def _int(value: Any) -> int:
    number = _number(value)
    return int(number) if number is not None else 0


def _cost(row: dict[str, Any]) -> Optional[float]:
    if not _int(row.get("input_tokens")) and not _int(row.get("output_tokens")):
        return None
    try:
        from common import llm_usage

        return llm_usage.cost({"in": _int(row.get("input_tokens")), "out": _int(row.get("output_tokens"))},
                              str(row.get("model") or ""))
    except Exception:  # noqa: BLE001 - no price, no cost
        return None


def entry(row: dict[str, Any]) -> dict[str, Any]:
    """One llm_checks.csv row as the page's entry for its check."""
    out: dict[str, Any] = {"llm_required": "yes"}
    out.update({k: row.get(k) or "" for k in TEXT})
    out.update({k: _number(row.get(k)) for k in NUMBERS})
    out.update({k: _int(row.get(k)) for k in TOKENS})
    out["cost"] = _cost(row)
    return out


def page_reviews(rows: Iterable[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """{page number (str): {check: entry}}; a page with no row for a check the chart ran gets {"llm_required": "no"}."""
    rows = [r for r in rows if str(r.get("page") or "").strip() and r.get("check")]
    checks = sorted({str(r["check"]) for r in rows})
    out: dict[str, dict[str, Any]] = {}
    for r in rows:
        out.setdefault(str(r["page"]).strip(), {})[str(r["check"])] = entry(r)
    for page in out.values():
        for check in checks:
            page.setdefault(check, {"llm_required": "no"})
    return out


def _summary(rows: list[dict[str, Any]]) -> dict[str, Any]:
    sent = [r for r in rows if r.get("sent") == "yes"]
    answered = [r for r in sent if r.get("agrees") in ("yes", "no")]
    agrees = sum(1 for r in answered if r.get("agrees") == "yes")
    costs = [c for c in (_cost(r) for r in rows) if c is not None]
    return {
        "pages_flagged": len({str(r.get("page")) for r in rows}), "sent": len(sent), "not_sent": len(rows) - len(sent),
        "answered": len(answered), "agrees": agrees, "changed": len(answered) - agrees,
        "failed": sum(1 for r in sent if r.get("error")),
        "agree_rate": round(agrees / len(answered), 4) if answered else None,
        "input_tokens": sum(_int(r.get("input_tokens")) for r in rows),
        "output_tokens": sum(_int(r.get("output_tokens")) for r in rows),
        "cost": round(sum(costs), 6) if costs else None,
    }


def chart_review(rows: Iterable[dict[str, Any]]) -> dict[str, Any]:
    """Per check, then "total"; {} when no stage had an LLM case."""
    rows = [r for r in rows if r.get("check")]
    if not rows:
        return {}
    out = {check: _summary([r for r in rows if r.get("check") == check])
           for check in sorted({str(r["check"]) for r in rows})}
    out["total"] = _summary(rows)
    return out


def read_rows(chart_name: str) -> list[dict[str, Any]]:
    from common import llm_checks
    from common.csv_file import read_rows as read_csv

    return read_csv(llm_checks.path_for(chart_name))


def sync(chart_id: int, chart_name: str) -> Optional[dict[str, Any]]:
    """Write every page's and the chart's review from llm_checks.csv; returns the chart's (None on failure).
    Never raises."""
    try:
        from common.db import connect, list_pages, set_chart_llm_review, set_llm_review_required

        rows = read_rows(chart_name)
        pages = page_reviews(rows)
        chart = chart_review(rows)
        with connect() as conn:
            for page in list_pages(conn, chart_id):
                review = pages.get(str(page.get("page_number")), {})
                set_llm_review_required(conn, chart_id=chart_id, page_id=int(page["id"]), value=review)
            set_chart_llm_review(conn, chart_id=chart_id, value=chart)
        return chart
    except Exception as exc:  # noqa: BLE001 - a record for people, never a reason to fail a run
        logger.warning("LLM review not written for %s: %s", chart_name, exc)
        return None
