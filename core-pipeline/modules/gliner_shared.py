"""One GLiNER per checkpoint folder per process (2026-12-26, user: "Remove the memory redundancies").

KV extraction (``modules/extraction/util/model.py``) and member verification
(``modules/member/extractors/ner_based/model.py``) load the same checkpoint (``MEMBER_NER_MODEL_ID``,
``models/ner/gliner_medium-v2.1``). Each used to keep its own copy, about 1 GB twice. Both now ask
here: the first caller loads it with its own loader, every later caller gets that object.

``LOCK``: one GLiNER call at a time across both users -- its tokenizer is not safe across threads
(2026-11-01), and a shared model shared between two locks would not be guarded.
"""
from __future__ import annotations

import threading
from pathlib import Path
from typing import Any, Callable

LOCK = threading.Lock()
_LOAD_LOCK = threading.Lock()
_MODELS: dict[str, Any] = {}


def _key(path: Path | str) -> str:
    try:
        return str(Path(path).resolve())
    except OSError:
        return str(path)


def get(path: Path | str, load: Callable[[], Any]) -> Any:
    """The GLiNER loaded from ``path``, loading it with ``load()`` on first use (a failed load raises and
    is not cached)."""
    key = _key(path)
    model = _MODELS.get(key)
    if model is not None:
        return model
    with _LOAD_LOCK:
        model = _MODELS.get(key)
        if model is None:
            from common.memory_profile import records_load

            model = records_load("gliner")(load)()
            _MODELS[key] = model
    return model


def loaded() -> list[str]:
    """The folders loaded in this process (for /health and the memory profile)."""
    return sorted(_MODELS)


def release() -> None:
    """Forget every loaded GLiNER (tests; a process that wants the memory back)."""
    with _LOAD_LOCK:
        _MODELS.clear()
