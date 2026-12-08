"""Shared test setup.

The pipeline modules are imported the way the services import them —
``core-pipeline`` on sys.path, with ``module`` for the ported libraries.
"""
from __future__ import annotations

import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
CORE = REPO_ROOT / "core-pipeline"
LIB = CORE / "modules"
REVIEW_BACKEND = REPO_ROOT / "review-ui" / "backend"

for path in (CORE, LIB, REVIEW_BACKEND):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))


# training/ lives on the developer's machine only (removed from GitHub 2026-11-10, user). A test
# that reads it is skipped when it is not there, e.g. on a fresh clone.
TRAINING = REPO_ROOT / "training"


def pytest_collection_modifyitems(config, items):
    if TRAINING.is_dir():
        return
    import inspect

    import pytest

    skip = pytest.mark.skip(reason="training/ is not in this checkout (kept on the developer's machine)")
    for item in items:
        try:
            source = inspect.getsource(item.function)
            if item.cls is not None:
                source += inspect.getsource(item.cls)
        except (OSError, TypeError):
            continue
        if '"training"' in source or "TRAINER" in source:
            item.add_marker(skip)


import pytest  # noqa: E402


@pytest.fixture(autouse=True)
def _no_llm_answer_cache(monkeypatch, tmp_path):
    """The LLM answer cache (2026-12-08) never touches outputs/ in tests: it lives in tmp_path."""
    try:
        from common import config
    except Exception:  # noqa: BLE001 - a test without core-pipeline on the path
        return
    monkeypatch.setattr(config, "OUTPUTS_ROOT", tmp_path / "outputs", raising=False)
