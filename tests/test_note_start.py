"""A new note that starts partway down a page (2026-12-09, user: "Its a new encounter"; "provider
signature is still valid, should break the encounter")."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "core-pipeline"))

from modules.continuity import note_start  # noqa: E402

PAGE_2 = """Johnson Timothy (MRN 00102270) DOB: 01/08/1964
Assessment/Plan
PLAN: Patient is s/p right patella removal of hardware.
No follow-ups on file.
Electronically signed by George Ochenjele, MD at 10/28/2024 4:03 PM
Office Visit on 10/28/2024 Note shared with patient
Visit Diagnoses
Primary: Displaced comminuted fracture of right patella
Johnson Timothy M MRN: 00102270
Arminda L Lumapas, MD Progress Notes Signed Encounter Date: 7/17/2024
Patient with osteoporosis."""
PAGE_1 = """Johnson Timothy M MRN 00102270
George Ochenjele, MD Progress Notes Signed Encounter Date: 10/28/2024
Subjective
Last Surgery Date: 2/15/2024
Chief Complaint: POV- Right knee"""


def test_finds_the_new_note_and_its_date():
    found = note_start.find(PAGE_2)
    assert found is not None and found.dos == "2024-07-17"
    assert note_start.find(PAGE_1) is None  # a note's own header at the top is no new note


def test_continuity_starts_a_new_document_there():
    from modules.continuity.engine import PageInput, assign, text_lines

    pages = [PageInput(page_id=i, page_name=f"{i}.jpg", page_number=i, text=t, lines=text_lines(t),
                       page_type="Progress Note", names=("Progress Note",))
             for i, t in ((1, PAGE_1), (2, PAGE_2))]
    rows = assign(pages, model={(1, 2): {"break": False, "p_break": 0.1, "decided_by": "model", "score": -2.0,
                                         "evidence": ""}})
    assert rows[0]["document_seq"] != rows[1]["document_seq"]


def test_the_dos_stage_takes_the_new_notes_date():
    from modules.dos.stage import note_start_dates, page_texts

    text = f"===== 1.jpg =====\n{PAGE_1}\n===== 2.jpg =====\n{PAGE_2}\n"
    assert set(page_texts(text)) == {"1.jpg", "2.jpg"}
    hits = [{"page_name": "2.jpg", "dos_from_iso": "2024-10-28", "llm_flags": [{"code": "D5"}]}]
    out = {h["page_name"]: h for h in note_start_dates(hits, page_texts(text))}
    assert out["2.jpg"]["dos_from_iso"] == "2024-07-17" and out["2.jpg"]["llm_flags"] == []
    assert "Lumapas" not in out["2.jpg"]["keyword"]


def test_the_signature_above_the_start_stays_in_final():
    from modules.imaging_final import encounter_signature as es

    def row():
        return {"blank_junk_flag": "not_blank_junk", "page_type": "Progress Note", "page_subtype": "Others",
                "signature_present": True, "provider_name": "Dr A", "signers": [{"name": "Dr A", "mid_page": True}],
                "confidences": {}}

    # Page 2 is not its encounter's last page (page 3 follows): only the note start keeps its signature.
    unsigned = {**row(), "signature_present": False, "signers": None, "provider_name": None}
    rows = {2: row(), 3: dict(unsigned)}
    es.apply(rows, {1: [2, 3]}, {}, note_starts={2})
    assert rows[2]["signature_present"] is True
    # 2026-12-13 (user): with no note start it still survives next to the unsigned last page (rule 2b);
    # further back, behind a signed last page, it is dropped.
    rows = {2: row(), 3: dict(unsigned)}
    es.apply(rows, {1: [2, 3]}, {})
    assert rows[2]["signature_present"] is True
    rows = {2: row(), 3: dict(unsigned), 4: {**row(), "signers": [{"name": "Dr A"}]}}
    es.apply(rows, {1: [2, 3, 4]}, {})
    assert rows[2]["signature_present"] is False and rows[4]["signature_present"] is True


PAGE_3 = """Johnson Timothy (MRN 00102270) DOB: 01/08/1964
Office Visit on 7/17/2024 Note shared with patient
Assessment and plan reviewed
Electronically signed by Arminda L Lumapas, MD at 7/17/2024 5:10 PM
Visit Diagnoses
Osteoporosis
Johnson Timothy M MRN: 00102270
Natalie S Evans, MD,MS Progress Notes Signed Encounter Date: 7/1/2024
Subjective
Patient here for follow up.""" + "\n" + "\n".join(f"note line {n}" for n in range(20))


def test_the_llm_cannot_prove_a_dos_with_the_ending_notes_line():
    # 2026-12-09 (user: "LLM Screwup"): page 3 -> the LLM took "Office Visit on 7/17/2024" above the start
    from modules.llm_assist import stage

    assert note_start.find(PAGE_3).dos == "2024-07-01"
    found = {"proof": {"key": "Office Visit on", "line": "Office Visit on 7/17/2024 Note shared with patient"}}
    why = stage.dos_proof_missing(found, "2024-07-17", None, PAGE_3)
    assert why and ("above the new note" in why or "not a date-of-service key" in why)
    below = {"proof": {"key": "Encounter Date",
                       "line": "Natalie S Evans, MD,MS Progress Notes Signed Encounter Date: 7/1/2024"}}
    assert stage.dos_proof_missing(below, "2024-07-01", None, PAGE_3) is None


def test_the_shared_page_is_flagged_and_ends_the_previous_encounters_signature():
    # 2026-12-09 (user: "1-2, 2-3 ... signature logic will use this ... first page sign will be removed")
    from modules.continuity.engine import PageInput, assign, text_lines
    from modules.imaging_final import encounter_signature as es

    pages = [PageInput(page_id=i, page_name=f"{i}.jpg", page_number=i, text=t, lines=text_lines(t),
                       page_type="Progress Note", names=("Progress Note",))
             for i, t in ((1, PAGE_1), (2, PAGE_2))]
    rows = assign(pages, model={(1, 2): {"break": False, "p_break": 0.1, "decided_by": "model", "score": -2.0,
                                         "evidence": ""}})
    assert [r["is_shared_start"] for r in rows] == [False, True]

    def row(signed):
        return {"blank_junk_flag": "not_blank_junk", "page_type": "Progress Note", "page_subtype": "Others",
                "signature_present": signed, "provider_name": "Dr A" if signed else None,
                "signers": [{"name": "Dr A", "mid_page": True}] if signed else None, "confidences": {}}

    continuity = {2: {"is_shared_start": True}}
    # Page 1 unsigned, page 2's signature (above the new note) ends encounter 1 and stays;
    # encounter 2 (pages 2-3) never takes page 2's as its first-page signature.
    final = {1: row(False), 2: row(True), 3: row(False)}
    counts = es.apply(final, {1: [1], 2: [2, 3]}, continuity, note_starts={2})
    assert final[2]["signature_present"] is True and counts["kept_end"] == 1 and counts["no_signature"] == 1
    # Page 1 signed too: the later end (the shared page) is encounter 1's one signature.
    final = {1: {**row(True), "signers": [{"name": "Dr A"}]}, 2: row(True), 3: row(False)}
    es.apply(final, {1: [1], 2: [2, 3]}, continuity, note_starts={2})
    assert final[1]["signature_present"] is False and final[2]["signature_present"] is True


def test_a_mid_page_signature_on_the_encounters_last_page_closes_it():
    # 2026-12-09 (user): page 6 -- signed partway down, then Additional Documentation: kept;
    # a mid-page signature with more of its encounter after it is still dropped.
    from modules.imaging_final import encounter_signature as es

    def row(signed):
        return {"blank_junk_flag": "not_blank_junk", "page_type": "Progress Note", "page_subtype": "Others",
                "signature_present": signed, "provider_name": "Dr E" if signed else None,
                "signers": [{"name": "Dr E", "mid_page": True}] if signed else None, "confidences": {}}

    final = {5: row(False), 6: row(True)}
    es.apply(final, {3: [5, 6]}, {})
    assert final[6]["signature_present"] is True
    # 2026-12-13 (user): next to the unsigned last page it is the encounter's one signature (rule 2b);
    # further back, with a signed end, it is dropped.
    final = {5: row(True), 6: row(False)}
    counts = es.apply(final, {3: [5, 6]}, {})
    assert final[5]["signature_present"] is True and counts["kept_near_end"] == 1
    final = {4: row(True), 5: row(False), 6: {**row(True), "signers": [{"name": "Dr E"}]}}
    counts = es.apply(final, {3: [4, 5, 6]}, {})
    assert final[4]["signature_present"] is False and counts["mid_page_dropped"] == 1


def test_rerun_and_cluster_requests():
    # 2026-12-09 (user): rerun by chart names only (the minimum), run a whole cluster
    from apps.orchestrator_api.schemas import ClusterBatchRequest, RerunChartsRequest

    rerun = RerunChartsRequest.model_validate({"chart_names": "A_1, B_2\nA_1"})
    # 2026-12-13 (user): the whole chain by default, every LLM call included.
    assert rerun.chart_names == ["A_1", "B_2"] and (rerun.from_stage, rerun.through) == ("rotation", "member_decision")
    assert ClusterBatchRequest.model_validate({"clusters": "C01, c01, C04"}).clusters == ["C01", "C04"]


def test_a_default_rerun_is_a_plain_skip_ocr_run_of_the_whole_chain(monkeypatch):
    # 2026-12-13 (user: "ensure rerun runs full including llm and marks complete"): no `only` -- the
    # same path as any batch run with skip_ocr, so every stage runs and the chart ends completed.
    from apps.orchestrator_api import main
    from apps.orchestrator_api.schemas import RerunChartsRequest

    seen = {}
    monkeypatch.setattr(main, "_require_db", lambda: None)

    class _Conn:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    monkeypatch.setattr(main, "connect", lambda: _Conn())
    import common.db as db

    monkeypatch.setattr(db, "charts_by", lambda conn, names=None, **k: [{"chart_name": n} for n in names])
    monkeypatch.setattr(main, "_run_recorded", lambda rows, carrier, trigger, head, bg: seen.update(carrier=carrier) or {})
    main.rerun_charts(RerunChartsRequest.model_validate({"chart_names": ["A_1"]}), None)
    assert seen["carrier"].only is None and seen["carrier"].skip_ocr is True
    main.rerun_charts(RerunChartsRequest.model_validate({"chart_names": ["A_1"], "from_stage": "dos_extract"}), None)
    assert seen["carrier"].only[0].startswith("dos_extract") and seen["carrier"].only[-1].startswith("member_decision")
