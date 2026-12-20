"""The LLM answer cache (2026-12-19, user; Desktop/f.md "Cache"): an answer is reused when the page as sent (its
text or image bytes), the scenario's prompt version and its FACTS are unchanged, so a re-run costs nothing.

One file per chart, ``staging/llm_cache.json``: {key: answer}. The answer holds the checked JSON, the prompt
version and the model -- never page text. A failed or rejected answer is never cached.
"""
from __future__ import annotations

import hashlib
import json
import logging
import threading
from pathlib import Path
from typing import Any, Optional

logger = logging.getLogger(__name__)

FILE = "llm_cache.json"
# 2026-12-20 (VM log: "WinError 32" on llm_cache.json): the rotation stage asks pages on parallel threads, each
# storing its answer; one lock per process makes load + merge + write one step, so no answer is lost either.
_LOCK = threading.Lock()


def path_for(chart_name: str) -> Path:
    from common.config import staging_dir

    return staging_dir(chart_name) / FILE


def key(version: str, content: str, facts: str) -> str:
    return hashlib.sha256(f"{version}|{content}|{facts}".encode()).hexdigest()[:32]


def load(chart_name: Optional[str]) -> dict[str, dict[str, Any]]:
    if not chart_name:
        return {}
    path = path_for(chart_name)
    try:
        found = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return found.get("answers") or {} if isinstance(found, dict) else {}


def store(chart_name: str, answers: dict[str, dict[str, Any]]) -> Optional[Path]:
    from common.staging_files import write_json

    if not answers:
        return None
    with _LOCK:
        merged = {**load(chart_name), **{k: {f: v for f, v in a.items() if f in ("json", "version", "model")}
                                          for k, a in answers.items()}}
        written = write_json(path_for(chart_name), {"version": 1, "answers": merged})
    if written is None:
        logger.warning("LLM cache for %s not written", chart_name)
    return written
