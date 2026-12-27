"""A chart's accuracy, scored on the backend and stored on Cosmos (2026-12-27, user: "metric-wise match / not match /
not scored at page and document level"). Container ``metrics``, partition ``score``, one plain-JSON document per chart
and choice on the Accuracy page::

    {id: "score-<chart>[@<kept version>]-<ground truth>-<basis>-<final>", period: "score", chart_name, deployment,
     ground_truth: "latest" | "bulk_upload", basis: "final" | "extracted", final: "final" | "final_llm" | "client",
     fingerprint, built_at,
     metrics: {member | dos | blankJunk | pageType | codeable | signature | orientation:
               {yes, maybe, no, scored, na}},          yes = Match, maybe = Partial, no = No Match, na = not scored
     overall: {yes, maybe, no, scored, na, matched: [pages per k of 7], fullOnly},
     pages: [{pageNumber, fileName, scores: {<metric>: "yes" | "maybe" | "no" | null}, overall, matches, ...}],
     ...the rest of the scorer's chart result (rates, matrices, sequencing, confidence)}

Scored by services/accuracy_scoring (the Python port of frontend accuracy.ts) from the chart summary
(summaries.py). Rebuilt when the summary's fingerprint changes (a run, a ground-truth save, a manifest change).
A page's ``values`` (the download's value columns) are not stored; the report adds them from the summary.
"""
from __future__ import annotations

import logging
import re
from datetime import datetime, timezone
from typing import Any, Optional

from app.store.cosmos import deployment

logger = logging.getLogger("review_ui.cosmos.scores")

CONTAINER = "metrics"
PERIOD = "score"


def doc_id(chart_name: str, kept: Optional[str], ground_truth: str, basis: str, final: str) -> str:
    """A Cosmos id may not hold / \\ ? #."""
    name = re.sub(r"[/\\?#]", "_", chart_name)
    if kept:
        name = deployment.archived_id(name, kept)
    return f"score-{name}-{ground_truth}-{basis}-{final}"


def scored(review: Any, summary: dict[str, Any], document: dict[str, Any], *, ground_truth: str, basis: str,
           final: str) -> dict[str, Any]:
    """The chart's scored result for this choice: the stored one while the summary's fingerprint holds, else
    scored now and saved. Page ``values`` are added from ``document``."""
    from app.services.accuracy_scoring import page_values, report_input, score_chart

    chart_name = str(summary.get("chart_name") or document.get("folder_id"))
    kept = deployment.of(summary) if deployment.is_archived(str(summary.get("id") or "")) else None
    key = doc_id(chart_name, kept, ground_truth, basis, final)
    fingerprint = summary.get("fingerprint")
    stored = review.read(CONTAINER, key, PERIOD)
    if stored and stored.get("fingerprint") == fingerprint and fingerprint:
        result = {k: v for k, v in stored.items() if k in _RESULT_KEYS}
    else:
        result = score_chart(report_input(document), chart_id=chart_name, chart_name=chart_name, mode=basis)
        doc = {"id": key, "period": PERIOD, "chart_name": chart_name, "deployment": summary.get("deployment"),
               "ground_truth": ground_truth, "basis": basis, "final": final, "fingerprint": fingerprint,
               "built_at": datetime.now(timezone.utc).isoformat(),
               **{k: v for k, v in result.items() if k != "pages"},
               "pages": [{k: v for k, v in p.items() if k != "values"} for p in result["pages"]]}
        try:
            review.c(CONTAINER).upsert_item(doc)
        except Exception as exc:  # noqa: BLE001 -- still answers this request
            logger.warning("score for %s not saved: %s", chart_name, exc)
    values = page_values(document)
    result["pages"] = [{**p, "values": values.get(str(p.get("fileName") or "").lower(), {})} for p in result["pages"]]
    return result


_RESULT_KEYS = ("chartId", "chartName", "metrics", "overall", "blankJunkRates", "orientationRates",
                "readabilityRates", "memberRates", "memberMatrix", "dosMatrix", "codableMatrix", "invoiceRates",
                "duplicateRates", "dupMatrix", "signatureRates", "dosRates", "pages", "extra", "sequencing",
                "confidence")
