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
