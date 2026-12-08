"""B2: a blank / junk verdict under 80% confidence goes to the LLM (2026-12-08, user; was 50%)."""
from __future__ import annotations

import inspect
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "core-pipeline"))

from common.llm_flags import threshold  # noqa: E402
from modules.blank_junk import stage  # noqa: E402


def test_canon_threshold_is_080():
    assert float(threshold("B2", "confidence_below", None)) == 0.80


def test_stage_default_matches_canon():
    assert 'threshold("B2", "confidence_below", 0.80)' in inspect.getsource(stage)


def test_boundary():
    cut = float(threshold("B2", "confidence_below", 0.80))
    assert 0.79 < cut
    assert not 0.80 < cut
