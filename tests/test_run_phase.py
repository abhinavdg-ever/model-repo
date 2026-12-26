"""The chart list's run phase (2026-12-26, user: "show at the end of few stages (Stage 1/4).. dont show till 17")."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "review-ui" / "backend"))

from app.services.folder_list import RUN_PHASES, chart_summary, run_phase  # noqa: E402


def test_every_pipeline_stage_has_a_phase():
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "core-pipeline"))
    from apps.worker.runner import STAGE_CHAIN

    phased = {s for _label, stages in RUN_PHASES for s in stages}
    assert {name for name, _p, _fn in STAGE_CHAIN} <= phased


def test_phases_while_running_only():
    assert run_phase("downloading", None) == "Stage 1/4 · Images & OCR"
    assert run_phase("processing", "ocr_final2") == "Stage 1/4 · Images & OCR"
    assert run_phase("processing", "dos_extract") == "Stage 2/4 · Extraction"
    assert run_phase("processing", "continuity") == "Stage 3/4 · Documents"
    assert run_phase("processing", "llm_final") == "Stage 4/4 · Final"
    assert run_phase("completed", "llm_final") is None
    assert run_phase("processing", "something_new") is None


def test_chart_summary_carries_the_phase():
    row = chart_summary("C1", 10, "processing", None, "kv_extract", None, None)
    assert row.run_phase == "Stage 2/4 · Extraction"
    assert chart_summary("C1", 10, "completed", None, None, None, None).run_phase is None
