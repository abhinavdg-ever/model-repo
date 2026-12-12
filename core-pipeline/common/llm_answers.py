"""In-stage LLM answers waiting for Final (LLM) (2026-12-12, user: "Extracted do the tables. Final ->
imaging_final, Final_LLM -> imaging_final_llm").

The blank / junk stage and llm_page_type still ask the LLM in their stage, but no LLM answer is
written to a stage table or changes Final. Each usable answer is kept here,
``staging/llm_answers.json`` -- {stage: {page_id: value}} -- and llm_final copies it onto the page's
imaging_final_llm row. Each stage replaces its own entry, so a re-run never keeps stale answers.
The file lives as long as the chart folder (the run, then the 7-day purge).
"""
from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any, Optional

logger = logging.getLogger(__name__)

FILE = "llm_answers.json"


def path_for(chart_name: str) -> Path:
    from common.config import staging_dir

    return staging_dir(chart_name) / FILE


def _load(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        logger.warning("%s not read: %s", path.name, exc)
        return {}
    return data if isinstance(data, dict) else {}


def record(chart_name: str, stage: str, answers: dict[int, dict[str, Any]]) -> Optional[Path]:
    """Replace ``stage``'s answers (page_id -> value). Never raises."""
    try:
        path = path_for(chart_name)
        path.parent.mkdir(parents=True, exist_ok=True)
        data = _load(path)
        data[stage] = {str(int(pid)): value for pid, value in answers.items()}
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, default=str, ensure_ascii=False), encoding="utf-8")
        tmp.replace(path)
        return path
    except Exception as exc:  # noqa: BLE001 - an answer not kept only leaves Final (LLM) = Final
        logger.warning("llm answers of %s not kept for %s: %s", stage, chart_name, exc)
        return None


def read(chart_name: str, stage: str) -> dict[int, dict[str, Any]]:
    """page_id -> value for ``stage``; {} when none."""
    found = _load(path_for(chart_name)).get(stage) or {}
    out: dict[int, dict[str, Any]] = {}
    for key, value in found.items():
        try:
            out[int(key)] = value
        except (TypeError, ValueError):
            continue
    return out
