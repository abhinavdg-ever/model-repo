"""What is left of the in-pass duplicate rules after 2026-12-23 (user: "Duplicates: logic and LLM calls" -- one
decider, the duplicates stage; tests/test_duplicates_spec.py tests it): continuity's date-of-service reasons and
the page-body boilerplate test."""
from types import SimpleNamespace

from modules.continuity import duplicates as cont


def _page(pid, kind="main", page_type="Progress Note", duplicate_of=None):
    return SimpleNamespace(page_id=pid, kind=kind, page_type=page_type, duplicate_of=duplicate_of)


def _row(dos=None):
    return {"final_dos_from": dos, "final_dos_to": dos, "segment_kind": "main" if dos else None}


class TestDateOfServiceBlock:
    def test_progress_notes_in_documents_with_different_dos_are_not_duplicates(self):
        pages = [_page(1), _page(2), _page(3), _page(4, "duplicate", duplicate_of=2)]
        rows = [_row("2024-01-01"), _row("2024-01-01"), _row("2024-05-05"), _row()]
        blocked = cont.dos_block(pages, rows, {})
        assert blocked == {4: (2, frozenset({"2024-05-05"}), frozenset({"2024-01-01"}))}

    def test_the_same_dos_or_another_page_type_stays_a_duplicate(self):
        pages = [_page(1), _page(2), _page(3), _page(4, "duplicate", duplicate_of=2)]
        rows = [_row("2024-01-01"), _row("2024-01-01"), _row("2024-01-01"), _row()]
        assert cont.dos_block(pages, rows, {}) == {}
        pages = [_page(1, page_type="Lab Report"), _page(2, page_type="Lab Report"), _page(3),
                 _page(4, "duplicate", duplicate_of=2)]
        rows = [_row("2024-01-01"), _row("2024-01-01"), _row("2024-05-05"), _row()]
        assert cont.dos_block(pages, rows, {}) == {}

    def test_a_copied_run_with_its_own_dates_uses_them(self):
        pages = [_page(1), _page(2), _page(3), _page(4, "duplicate", duplicate_of=1),
                 _page(5, "duplicate", duplicate_of=2)]
        rows = [_row("2024-01-01"), _row("2024-01-01"), _row("2024-05-05"), _row(), _row()]
        # the copied note carries its original's DOS: still a duplicate
        assert cont.dos_block(pages, rows, {4: frozenset({"2024-01-01"})}) == {}

    def test_the_reasons_round_trip(self):
        was = "duplicate_of_page_id:2 (Exact, score=1.0000, 5 pages apart)"
        reason = cont.blocked_reason(2, True, frozenset({"2024-05-05"}), frozenset({"2024-01-01"}), was)
        assert reason.startswith(cont.CONTENT_MARK + "2") and cont.DOS_NOTE in reason
        assert cont.restored_reason(reason, 2) == was


def test_page_out_of_numbering_does_not_block_a_duplicate():
    """2026-11-15 (user): "Page 8 out of 11" vs "Page 11 out of 11" is pagination, stripped."""
    from modules.blank_junk import dup_rules
    assert dup_rules.is_boilerplate("Page 8 out of 11") and dup_rules.is_boilerplate("11 out of 11")
    assert dup_rules.is_boilerplate("Page 8 of 11") and not dup_rules.is_boilerplate("Blood pressure 120 of 80")
