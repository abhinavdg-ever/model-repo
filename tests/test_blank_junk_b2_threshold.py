"""B1 / B2: since 2026-12-10 (user) only a short page that needs debate goes to the LLM (B1, never a
Blank verdict); B2 (a verdict under 90%) is off."""
from __future__ import annotations

import inspect
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "core-pipeline"))

from common.llm_flags import threshold  # noqa: E402
from modules.blank_junk import stage  # noqa: E402


def test_canon_threshold_is_090():
    assert float(threshold("B2", "confidence_below", None)) == 0.90


def test_stage_default_matches_canon():
    assert 'threshold("B2", "confidence_below", 0.90)' in inspect.getsource(stage)


def test_boundary():
    cut = float(threshold("B2", "confidence_below", 0.90))
    assert 0.89 < cut
    assert not 0.90 < cut


def test_b1_is_a_debatable_short_page_and_b2_is_off():
    # 2026-12-10 (user: "I just want short pages that need more debate")
    source = inspect.getsource(stage)
    assert "if page_inputs.short_verdict and verdict.code != CODE_BLANK:" in source
    assert threshold("B2", "enabled", None) is False
    assert threshold("B1", "confidence_below", None) == 0.70
