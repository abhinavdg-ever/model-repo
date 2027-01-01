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


# 2026-12-12: the tests never reach a real database, queue, storage or LLM. Importing the orchestrator
# API (apps/orchestrator_api/main.py) loads core-pipeline/.env (override=True until 2027-01-01), which put the
# developer's DATABASE_URL and Azure keys into the test process; a test that missed the in-memory store
# then wrote to the dev database. Here every connection setting points nowhere, and the repo's own .env
# files are never loaded (a test's own .env in tmp_path still is).
import os  # noqa: E402

_DEAD = {
    "DATABASE_URL": "postgresql://tests:tests@127.0.0.1:1/no_database_in_tests",
    "DB_BACKEND": "postgres",
    "DB_CONNECT_TIMEOUT_SEC": "1",
}
_BLANK = (
    "COSMOS_ENDPOINT", "COSMOS_KEY", "COSMOS_CLIENT_SECRET",
    "AZURE_STORAGE_ACCOUNT_KEY", "AZURE_STORAGE_CONNECTION_STRING", "AZURE_CLIENT_SECRET",
    "AZURE_DOCUMENT_INTELLIGENCE_ENDPOINT", "AZURE_DOCUMENT_INTELLIGENCE_KEY",
    "AZURE_OPENAI_ENDPOINT", "AZURE_OPENAI_KEY", "AZURE_OPENAI_API_KEY",
    "SERVICEBUS_CONNECTION_STRING", "SERVICEBUS_CONNECTION_STRING_LARGE", "SERVICEBUS_CONNECTION_STRING_URGENT", "ORCHESTRATOR_API_KEY",
)
os.environ.update(_DEAD)
os.environ.update({key: "" for key in _BLANK})

_REPO_ENV_FILES = {(REPO_ROOT / d / ".env").resolve() for d in ("core-pipeline", "review-ui", "review-ui/backend")}
try:
    import dotenv  # noqa: E402

    _load_dotenv = dotenv.load_dotenv

    def _guarded_load_dotenv(dotenv_path=None, *args, **kwargs):
        if dotenv_path is not None and Path(dotenv_path).resolve() in _REPO_ENV_FILES:
            return False
        return _load_dotenv(dotenv_path, *args, **kwargs)

    dotenv.load_dotenv = _guarded_load_dotenv
    import dotenv.main as _dotenv_main  # noqa: E402

    _dotenv_main.load_dotenv = _guarded_load_dotenv
except ImportError:
    pass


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
