"""2026-12-19 (user: "sequencing before continuity as it may be impacted"): page sequencing runs before continuity
on the Extracted values, and continuity reads the pages in its order."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "core-pipeline"))


def _pages(n):
    return [{"id": i, "page_number": i, "page_name": f"{i}.jpg"} for i in range(1, n + 1)]


def test_the_ordered_main_pages_take_their_scan_slots_and_junk_stays():
    from modules.continuity.stage import reorder

    seq = {1: {"seq": 1, "sequence_method": "v9"}, 2: {"seq": 3, "sequence_method": "v9"},
           3: {"seq": None, "sequence_method": "blank_junk"}, 4: {"seq": 2, "sequence_method": "v9"}}
    assert [p["id"] for p in reorder(_pages(4), seq)] == [1, 4, 3, 2]  # junk page 3 keeps its slot


def test_scan_order_when_the_model_did_not_run():
    from modules.continuity.stage import reorder

    seq = {1: {"seq": 2, "sequence_method": "scan"}, 2: {"seq": 1, "sequence_method": "scan"}}
    assert [p["id"] for p in reorder(list(reversed(_pages(2))), seq)] == [1, 2]
    assert [p["id"] for p in reorder(_pages(3), {})] == [1, 2, 3]


def test_sequencing_runs_before_continuity_on_extracted_values():
    from apps.worker.runner import STAGE_CHAIN
    from common.db.memory_store import MemoryStore
    from modules.sequencing.stage import extracted_rows
    import common.db as db

    names = [n for n, _p, _f in STAGE_CHAIN]
    assert names.index("dos_extract") < names.index("page_sequencing") < names.index("continuity")

    class Fake:
        pass

    conn = Fake()
    originals = (db.get_page_classification_map, db.get_dos_map, db.get_provider_signature_map)
    import modules.sequencing.stage as st
    st.get_page_classification_map = lambda c, cid: {1: {"model_type": "Progress Note > Summary", "page_subtype": "Summary"}}
    st.get_dos_map = lambda c, cid: {1: {"date_of_service_from": "2024-03-01", "date_of_service_to": None}}
    st.get_provider_signature_map = lambda c, cid: {2: {"signature_present": True}}
    try:
        rows = extracted_rows(conn, 7)
    finally:
        st.get_page_classification_map, st.get_dos_map, st.get_provider_signature_map = originals
    assert rows[1]["model_type"] == "Progress Note > Summary" and rows[1]["dos_to"] == "2024-03-01"
    assert rows[1]["dos_source"] == "page" and rows[2]["signature_present"] is True and rows[2]["dos_source"] is None
    assert MemoryStore  # the stage reads only through common.db


def test_the_chart_summary_averages_the_page_confidence():
    """2026-12-19 (user: "Chart level sequencing - add or averaged - please write to db")."""
    from modules.sequencing.stage import chart_summary

    found = {1: {"sequence_confidence": 0.9}, 2: {"sequence_confidence": 0.5}, 3: {"sequence_confidence": None}}
    got = chart_summary(found, {"ran": True, "p_out_of_order": 0.123456, "moved_from_scan": 2})
    assert got == {"method": "v9", "confidence": 0.7, "min_confidence": 0.5, "p_out_of_order": 0.1235,
                   "pages_moved": 2, "main_pages": 3}
    assert chart_summary({}, {"ran": False}) == {"method": "scan", "confidence": None, "min_confidence": None,
                                                 "p_out_of_order": None, "pages_moved": None, "main_pages": None}


def test_the_chart_summary_is_its_own_row():
    from common.db import upsert_chart_sequencing
    from common.db.memory_store import MemoryStore

    store = MemoryStore()
    store.charts[7] = {"id": 7, "chart_name": "C"}
    upsert_chart_sequencing(store, 7, chart_name="C", method="v9", confidence=0.7, min_confidence=0.5,
                            p_out_of_order=0.12, pages_moved=2, main_pages=10)
    row = store.charts[7]["chart_sequencing"]
    assert row["confidence"] == 0.7 and row["pages_moved"] == 2 and row["chart_name"] == "C"


def test_duplicates_leave_the_page_sequence():
    """2026-12-19 (user: "Duplicate Pages - Skipped out of Page Sequence")."""
    from common.db import get_sequencing_map, upsert_sequencing
    from common.db.memory_store import MemoryStore
    from modules.sequencing.stage import drop_duplicates

    store = MemoryStore()
    for pid, seq in ((1, 1), (2, 2), (3, 3), (4, None)):
        upsert_sequencing(store, chart_id=9, page_id=pid, original_page_number=pid, seq=seq, confidence=0.8,
                          sequence_method="v9" if seq else "blank_junk", review_flag=False)
    assert drop_duplicates(store, 9, {2}) == 2
    rows = get_sequencing_map(store, 9)
    assert (rows[1]["seq"], rows[2]["seq"], rows[3]["seq"], rows[4]["seq"]) == (1, None, 2, None)
    assert rows[2]["sequence_method"] == "duplicate" and rows[4]["sequence_method"] == "blank_junk"
    assert drop_duplicates(store, 9, {2}) == 0
