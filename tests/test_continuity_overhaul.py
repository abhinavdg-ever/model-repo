"""Overhaul phase 3 (2026-12-12, user; doc stage 6): the in-page split flag, continuity's LLM check on the
least sure calls (3 per 50 pages, rounded up), and duplicates as their own stage after continuity."""
from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "core-pipeline"))

from modules.continuity import llm_check, note_start  # noqa: E402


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


def test_three_calls_per_fifty_pages_rounded_up():
    assert llm_check.calls_for(120) == 9 and llm_check.calls_for(50) == 3 and llm_check.calls_for(51) == 6
    assert llm_check.calls_for(0) == 0


def test_candidates_least_sure_first_one_per_pair():
    mains = [SimpleNamespace(page_id=i) for i in (1, 2, 3, 4)]
    pairs = {(1, 2): {"p_break": 0.95, "break": True}, (2, 3): {"p_break": 0.45, "break": False},
             (3, 4): {"p_break": 0.10, "break": False}}
    rows = {1: {"document_seq": 1}, 2: {"document_seq": 2}, 3: {"document_seq": 2, "is_note_end": True,
                                                                "note_end_confidence": 0.40},
            4: {"document_seq": 2}}
    found = llm_check.candidates(mains, rows, pairs, {2: ["second_dos_key"]})
    assert found[0]["confidence"] == 0.40
    by_pair = {(c["a"], c["b"]): c for c in found}
    assert set(by_pair[(3, 4)]["kinds"]) == {"break", "section"} and by_pair[(3, 4)]["confidence"] == 0.40
    assert set(by_pair[(1, 2)]["kinds"]) == {"break", "split"} and by_pair[(1, 2)]["confidence"] == 0.50
    assert [c["confidence"] for c in found] == sorted(c["confidence"] for c in found)


def test_llm_answer_confidence_and_note_end_move():
    got = llm_check.checked({"break": True, "section": "main", "split_inside_b": False, "confidence": 0.95}, 0.55)
    assert got["confidence"] == 0.8 and got["break"] is True
    assert llm_check.checked({"break": "yes"}, 0.5) is None
    rows = [{"page_id": 1, "document_seq": 1, "pn_section": "note", "is_note_end": True, "note_end_reason": "model"},
            {"page_id": 2, "document_seq": 1, "pn_section": "additional", "is_note_end": False},
            {"page_id": 3, "document_seq": 1, "pn_section": "additional", "is_note_end": False}]
    assert llm_check.move_note_end(rows, 2, "main")
    assert [r["pn_section"] for r in rows] == ["note", "note", "additional"] and rows[1]["is_note_end"] and not rows[0]["is_note_end"]
    assert llm_check.move_note_end(rows, 2, "additional")
    assert [r["pn_section"] for r in rows] == ["note", "additional", "additional"] and rows[0]["is_note_end"]
    assert not llm_check.move_note_end(rows, 3, "additional")
