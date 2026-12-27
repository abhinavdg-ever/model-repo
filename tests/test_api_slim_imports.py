"""The orchestrator API loads no worker packages (2026-12-27, review: its image carried OpenCV, Tesseract, NumPy and
Pandas only because it imported every stage module for the stage names)."""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

CORE = Path(__file__).resolve().parents[1] / "core-pipeline"
HEAVY = ("cv2", "pytesseract", "PIL", "numpy", "pandas", "torch", "transformers", "docling", "gliner", "sklearn")

PROBE = f"""
import importlib.abc, sys
class Block(importlib.abc.MetaPathFinder):
    def find_spec(self, name, path, target=None):
        if name.split('.')[0] in {HEAVY!r}:
            raise ImportError('worker package imported by the API: ' + name)
sys.meta_path.insert(0, Block())
import apps.orchestrator_api.main
"""


def test_the_api_imports_without_worker_packages():
    env = {**os.environ, "RUN_MODE": "queue", "LOG_TO_FILE": "false", "LOCAL_FILES": "false"}
    out = subprocess.run([sys.executable, "-c", PROBE], cwd=CORE, env=env, capture_output=True, text=True, timeout=120)
    assert out.returncode == 0, out.stderr[-2000:]


def test_the_stage_names_match_the_chain():
    from apps.worker import stage_names
    from apps.worker.runner import STAGE_CHAIN

    assert [(n, p) for n, p, _ in STAGE_CHAIN] == stage_names.STAGES


def test_the_worker_ready_file(tmp_path, monkeypatch):
    from apps.worker import queue_worker

    monkeypatch.delenv("WORKER_READY_FILE", raising=False)
    assert queue_worker.mark_ready() is None
    path = tmp_path / "probe" / "worker-ready"
    monkeypatch.setenv("WORKER_READY_FILE", str(path))
    assert queue_worker.mark_ready() == path and path.is_file()
