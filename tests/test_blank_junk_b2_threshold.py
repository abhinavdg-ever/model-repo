"""B1 / B2 (2026-12-09, user): every short page (B1) and every blank / junk verdict under 90% (B2) go to
the LLM (B2 was 80% since 2026-12-08, 50% before)."""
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


def test_b1_is_every_short_page():
    source = inspect.getsource(stage)
    assert "if page_inputs.short_verdict:\n            found.append(flag(\"B1\"" in source
    assert 'threshold("B1", "p_junk_min"' not in source and "rule_flips_model(verdict.code" not in source
