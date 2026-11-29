"""2026-11-29 (user): over half of an encounter duplicated (pages matching at over 95%) -> the whole
encounter is a duplicate; the date-of-service logic wins: then none of it is a duplicate."""
from __future__ import annotations

from types import SimpleNamespace as P

from modules.continuity import duplicates as d


def _chart(copy_kinds, *, dates_a=("2025-02-14",), dates_b=("2025-02-14",), page_type="Progress Note"):
    """Pages 1-4: encounter A (document 1). Pages 5-8: its copy; kinds per copy page ("dup" or
    "main"); a main copy page forms document 2."""
    pages, rows = [], []
    for n in range(1, 5):
        pages.append(P(page_id=n, kind="main", duplicate_of=None, page_type=page_type))
        rows.append({"segment_kind": "main", "document_seq": 1,
                     "final_dos_from": dates_a[0], "final_dos_to": dates_a[-1]})
    for k, kind in enumerate(copy_kinds):
        n = 5 + k
        if kind == "dup":
            pages.append(P(page_id=n, kind="duplicate", duplicate_of=n - 4, page_type=page_type))
            rows.append({"segment_kind": "main", "document_seq": 1})
        else:
            pages.append(P(page_id=n, kind="main", duplicate_of=None, page_type=page_type))
            rows.append({"segment_kind": "main", "document_seq": 2,
                         "final_dos_from": dates_b[0], "final_dos_to": dates_b[-1]})
    return pages, rows


def test_three_of_four_copied_duplicates_the_whole_encounter():
    pages, rows = _chart(["dup", "dup", "main", "dup"])
    (found,) = d.encounter_copies(pages, rows, closest={7: (3, 0.80)}, dos_blocked=set())
    assert found["action"] == "duplicate" and found["targets"] == {7: 3}  # same position in A
    assert found["copied"] == 3 and found["pages"] == 4


def test_a_page_matching_over_95_counts():
    # Two duplicates + one page at 97% of 4: 3 of 4 copied.
    pages, rows = _chart(["dup", "main", "main", "dup"])
    out = d.encounter_copies(pages, rows, closest={6: (2, 0.97), 7: (3, 0.50)}, dos_blocked=set())
    assert out[0]["action"] == "duplicate" and out[0]["targets"] == {6: 2, 7: 3}


def test_half_or_less_is_not_an_encounter_copy():
    pages, rows = _chart(["dup", "main", "main", "dup"])
    assert d.encounter_copies(pages, rows, closest={6: (2, 0.90)}, dos_blocked=set()) == []


def test_the_date_of_service_logic_keeps_the_whole_encounter():
    # A Progress Note encounter with another date: none of the copy is a duplicate.
    pages, rows = _chart(["dup", "dup", "main", "dup"], dates_b=("2025-03-01",))
    (found,) = d.encounter_copies(pages, rows, closest={}, dos_blocked=set())
    assert found["action"] == "keep" and found["pages"] == [5, 6, 8]
    # A page the DOS block stopped does the same.
    pages, rows = _chart(["dup", "dup", "main", "dup"])
    (found,) = d.encounter_copies(pages, rows, closest={}, dos_blocked={7})
    assert found["action"] == "keep"
    # Not a Progress Note: other dates do not stop it.
    pages, rows = _chart(["dup", "dup", "main", "dup"], dates_b=("2025-03-01",), page_type="Lab Report")
    assert d.encounter_copies(pages, rows, closest={}, dos_blocked=set())[0]["action"] == "duplicate"
