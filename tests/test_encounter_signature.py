"""One signature per encounter in Final (2026-12-09, user: "final has to choose only 1 signature to
survive - either the last page or note end one whichever is later or if not found the first one top
one")."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "core-pipeline"))

from modules.imaging_final import encounter_signature  # noqa: E402


def _rows(signed_pages, pages=(1, 2, 3, 4)):
    return {pid: {"blank_junk_flag": "not_blank_junk", "page_type": "Progress Note", "page_subtype": "Others",
                  "signature_present": pid in signed_pages, "provider_name": "A B" if pid in signed_pages else None}
            for pid in pages}


def _kept(signed_pages, note_end=None):
    rows = _rows(signed_pages)
    continuity = {note_end: {"is_note_end": True}} if note_end else {}
    encounter_signature.apply(rows, {1: [1, 2, 3, 4]}, continuity)
    return [pid for pid, row in rows.items() if row["signature_present"]]


def test_the_last_page_wins_when_it_is_later_than_the_note_end():
    assert _kept({1, 2, 3, 4}, note_end=3) == [4]


def test_the_note_end_when_the_last_page_is_unsigned():
    assert _kept({1, 2, 3}, note_end=3) == [3]


def test_the_first_page_when_neither_end_is_signed():
    assert _kept({1, 2}, note_end=3) == [1]


def test_a_middle_page_never_survives():
    assert _kept({2}, note_end=3) == []
    assert _kept({2, 3}) == []  # no note end: the last page (4) unsigned, the first (1) unsigned
