"""Overhaul phase 3 (2026-12-12, user; doc stage 6): the in-page split flag, continuity's LLM check on the
least sure calls (3 per 50 pages, rounded up), and duplicates as their own stage after continuity."""
from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "core-pipeline"))

from modules.continuity import note_start  # noqa: E402


def test_duplicates_run_after_continuity_and_before_sequencing():
    from apps.worker import runner, targets

    names = [s[0] for s in runner.STAGE_CHAIN]
    assert names.index("page_sequencing") < names.index("continuity") < names.index("duplicates")  # 2026-12-19
    assert targets.CHAIN.index("continuity:1") < targets.CHAIN.index("duplicates:1")


def test_split_clues():
    page = "\n".join([
        "Assessment and Plan", "continue meds", "follow up 3 months",
        "Electronically signed by Dr A at 01/02/2024",
        "Visit Diagnoses", "Encounter Date: 03/04/2024", "Chief complaint", "cough",
    ])
    clues = note_start.split_clues(page)
    assert "second_visit_header" in clues
    two_dates = "Date of Service: 01/02/2024\nline\nline\nline\nDate of Service: 05/06/2024"
    assert note_start.split_clues(two_dates) == ["second_dos_key"]
    assert note_start.split_clues("Date of Service: 01/02/2024\nplain text") == []


def test_continuity_asks_no_llm():
    """2026-12-20 (user's LLM design: "Continuity uses no LLM")."""
    import importlib.util

    from modules.llm_assist.stage import SWITCHES

    assert importlib.util.find_spec("modules.continuity.llm_check") is None and "continuity" not in SWITCHES
