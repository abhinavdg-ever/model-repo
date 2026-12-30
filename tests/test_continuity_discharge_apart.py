"""The Discharge Summary / Progress Note split rule (engine._apart_families_rule, 2026-12-17) and its 2026-12-30
narrowing: when either page's model also had the other page's family in its top 5, the type is in doubt and the
rule leaves the decision to the rules and the clue model."""
from __future__ import annotations

import sys
from pathlib import Path

CORE = Path(__file__).resolve().parents[1] / "core-pipeline"
if str(CORE) not in sys.path:
    sys.path.insert(0, str(CORE))

from modules.continuity.engine import Gap, PageInput, _apart_families_rule, load_rules  # noqa: E402

RULES = load_rules()


def _gap(a: PageInput, b: PageInput) -> Gap:
    gap = Gap(before=0, after=1)
    _apart_families_rule(gap, a, b, RULES)
    return gap


def test_a_sure_progress_note_after_a_discharge_summary_still_splits():
    a = PageInput(page_id=1, page_type="Discharge Summary", top5_l1=("Discharge Summary", "Consultation"))
    b = PageInput(page_id=2, page_type="Progress Note", top5_l1=("Progress Note", "Consultation"))
    gap = _gap(a, b)
    assert gap.is_break and gap.decided_by == "decisive" and "discharge_apart" in gap.evidence


def test_either_order_and_procedure_notes_split_too():
    a = PageInput(page_id=1, page_type="Procedure Note", top5_l1=("Procedure Note",))
    b = PageInput(page_id=2, page_type="Discharge Summary", top5_l1=("Discharge Summary",))
    assert _gap(a, b).is_break


def test_no_top5_keeps_the_rule():
    # Older runs (no model_top stored): the rule fires as before.
    a = PageInput(page_id=1, page_type="Discharge Summary")
    b = PageInput(page_id=2, page_type="Progress Note")
    assert _gap(a, b).is_break


def test_a_progress_note_page_whose_model_also_saw_a_discharge_summary_is_left_to_the_model():
    # Page 13 of the 2026-12-30 chart: a Discharge Summary's Hospital Course / Physical Exam page typed Progress Note.
    a = PageInput(page_id=1, page_type="Discharge Summary", top5_l1=("Discharge Summary",))
    b = PageInput(page_id=2, page_type="Progress Note", top5_l1=("Progress Note", "Discharge Summary"))
    gap = _gap(a, b)
    assert not gap.is_break and "discharge_apart" not in gap.evidence
    assert "discharge_apart_skipped" in gap.evidence


def test_the_doubt_counts_from_either_side():
    a = PageInput(page_id=1, page_type="Discharge Summary", top5_l1=("Discharge Summary", "Progress Note"))
    b = PageInput(page_id=2, page_type="Progress Note", top5_l1=("Progress Note",))
    assert not _gap(a, b).is_break


def test_other_families_are_untouched():
    a = PageInput(page_id=1, page_type="Lab Report", top5_l1=("Lab Report",))
    b = PageInput(page_id=2, page_type="Progress Note", top5_l1=("Progress Note",))
    gap = _gap(a, b)
    assert not gap.is_break and not gap.evidence
