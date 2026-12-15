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
