"""2026-12-16 (user: "Progress Note in Extracted can't become Demographics.. it will retain")."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "core-pipeline"))

from modules.page_classify.arbitration import progress_note_must_stay  # noqa: E402


def test_a_progress_note_never_becomes_demographics():
    assert progress_note_must_stay("Progress Note", "Visit Diagnosis", "Demographics", "Patient Information")
    assert not progress_note_must_stay("Progress Note", "Visit Diagnosis", "Progress Note", "Summary")
    assert not progress_note_must_stay("Demographics", "Patient Information", "Demographics", "Others")
    assert not progress_note_must_stay(None, None, "Demographics", "Patient Information")


def test_the_encounter_llm_is_told_final_kept_the_progress_note():
    """2026-12-16 (user: "progress note extracted dont change - go to LLM")."""
    from modules.llm_assist.encounter_stage import page_list

    finals = {1: {"page_type": "Demographics", "page_subtype": "Patient Information"},
              2: {"page_type": "Progress Note", "page_subtype": "Visit Diagnosis", "continuation_rule": "progress_note_kept"}}
    text = page_list([[1, 2]], finals, {1: {"document_seq": 1}, 2: {"document_seq": 1}}, {}, {1: 1, 2: 2})
    assert "kept by Final against its encounter" in text.splitlines()[2]
