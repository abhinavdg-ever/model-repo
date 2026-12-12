"""What each stage's own LLM checks did (2026-12-12, user; overhaul doc): ``staging/llm_checks.csv``,
one row per page and check -- the stage, the check (rotation, readability, bj_spill_over, page_type,
continuity, final_dos ...), its case, whether it was sent (or why not), what the stage had, the LLM's
answer and reason, the value kept, its method and confidence, the model, the prompt version and the
call's tokens. No page text. Each stage replaces its own rows, so a re-run never keeps stale ones.
"""
from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any, Iterable, Optional

logger = logging.getLogger(__name__)

FILE = "llm_checks.csv"
COLUMNS = ("stage", "page", "page_name", "check", "case", "sent", "not_sent_why", "extracted", "llm_answer",
           "llm_reason", "kept", "method", "confidence", "agrees", "error", "model", "prompt_version",
           "input_tokens", "output_tokens")


def path_for(chart_name: str) -> Path:
    from common.config import staging_dir

    return staging_dir(chart_name) / FILE


def _text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, dict):
        return "; ".join(f"{k}={v}" for k, v in value.items() if v not in (None, "", [], {}))
    if isinstance(value, (list, tuple)):
        return json.dumps(value, default=str, ensure_ascii=False)
    return str(value)


def row(stage: str, page: dict[str, Any], check: str, *, case: str = "", sent: bool, not_sent_why: str = "",
        extracted: Any = None, answer: Optional[dict[str, Any]] = None, kept: Any = None,
        method: Optional[str] = None, confidence: Optional[float] = None, agrees: Optional[bool] = None,
        error: Optional[str] = None) -> dict[str, Any]:
    """One row. ``answer``: what caller.ask returned (its JSON, model, prompt version, tokens)."""
    answer = answer or {}
    found = answer.get("json") if isinstance(answer.get("json"), dict) else {}
    tokens = answer.get("tokens") or {}
    return {
        "stage": stage, "page": page.get("page_number"), "page_name": page.get("page_name"), "check": check,
        "case": case, "sent": "yes" if sent else "no", "not_sent_why": not_sent_why,
        "extracted": _text(extracted),
        "llm_answer": _text({k: v for k, v in (found or {}).items() if k != "reason"}),
        "llm_reason": str((found or {}).get("reason") or "")[:200],
        "kept": _text(kept), "method": method or "",
        "confidence": "" if confidence is None else round(float(confidence), 4),
        "agrees": "" if agrees is None else ("yes" if agrees else "no"),
        "error": error or answer.get("error") or "",
        "model": answer.get("model") or "", "prompt_version": answer.get("prompt_version") or "",
        "input_tokens": tokens.get("in", ""), "output_tokens": tokens.get("out", ""),
    }


def record(chart_name: str, stage: str, rows: Iterable[dict[str, Any]]) -> Optional[Path]:
    """Replace ``stage``'s rows in the chart's llm_checks.csv. Never raises."""
    from common.csv_file import read_rows, write_rows

    try:
        path = path_for(chart_name)
        kept = [r for r in read_rows(path) if r.get("stage") != stage]
        ordered = sorted(kept + list(rows), key=lambda r: (_page_key(r.get("page")), str(r.get("stage")), str(r.get("check"))))
        write_rows(path, COLUMNS, ordered)
        return path
    except Exception as exc:  # noqa: BLE001 - the file is for people, not the run
        logger.warning("llm_checks.csv not written for %s: %s", chart_name, exc)
        return None


def _page_key(value: Any) -> tuple[int, str]:
    try:
        return int(value), ""
    except (TypeError, ValueError):
        return 10 ** 9, str(value or "")


def usage_rows(rows: Iterable[dict[str, Any]], module: str, step: str) -> list[dict[str, Any]]:
    """llm_usage.csv rows for the sent checks (common/llm_usage.py)."""
    from common import llm_usage

    out = []
    for r in rows:
        if r.get("sent") != "yes" or r.get("input_tokens") in ("", None):
            continue
        tokens = {"in": int(r.get("input_tokens") or 0), "out": int(r.get("output_tokens") or 0)}
        out.append(llm_usage.row(r.get("page") or r.get("page_name"), module, step, str(r.get("model") or ""), tokens,
                                 modules=str(r.get("check") or "")))
    return out
