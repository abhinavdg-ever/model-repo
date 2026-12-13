"""Progress Note sections (Note / Additional, the note-end page) and the duplicate check after
continuity (2026-12-05, user)."""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

REPO = Path(__file__).resolve().parents[1]

SIGNED = "Electronically signed by Jane Roe, MD on 03/14/2024 10:02"


@pytest.fixture(autouse=True)
def _rules_only(tmp_path, monkeypatch):
    """These tests pin the rules: no note-end model (the trained one is not in git)."""
    from common import config
    from modules.continuity.ml import note_end

    monkeypatch.setattr(config, "NOTE_END_MODEL_DIR", str(tmp_path / "no_note_end_model"))
    monkeypatch.setattr(note_end, "_loaded", None)
    monkeypatch.setattr(note_end, "_failed", None)


def page(n, text="", *, signed=False, kind="main", dos="", page_type="Progress Note", printed=None, headers=()):
    from modules.continuity.engine import PageInput

    return PageInput(page_id=n, page_name=f"{n}.jpg", page_number=n, text=text, kind=kind,
                     page_type=page_type, dos_from=dos, dos_to=dos, signed=signed, signed_in_tail=signed,
                     printed=printed, section_headers=list(headers))


def rows_for(pages, doc=1, final_type="Progress Note"):
    return [{"page_id": p.page_id, "segment_kind": "main", "document_seq": doc, "final_page_type": final_type,
             "final_dos_from": None, "final_dos_to": None, "evidence": "", "review_required": False}
            for p in pages]


class TestNoteEnd:
    def test_signed_page_after_plan_ends_the_note_and_the_rest_is_additional(self):
        from modules.continuity import pn_sections

        pages = [page(1, "Chief Complaint: cough\nHPI: three days"),
                 page(2, "Assessment and Plan:\n1. Bronchitis\n" + SIGNED, signed=True, dos="2024-03-14"),
                 page(3, "Lab Results\nCBC normal"), page(4, "Patient Instructions\nRest")]
        rows = rows_for(pages)
        summary = pn_sections.apply(rows, pages)
        assert [r["pn_section"] for r in rows] == ["note", "note", "additional", "additional"]
        assert [r["is_note_end"] for r in rows] == [False, True, False, False]
        assert rows[1]["note_end_reason"] == "signature_after_plan" and rows[1]["note_end_confidence"] == 0.95
        assert all(r["in_progress_note"] for r in rows)
        # The document's Final DOS from its Note pages.
        assert {r["final_dos_from"] for r in rows} == {"2024-03-14"}
        (doc,) = summary["documents"]
        assert doc["note_pages"] == 2 and doc["additional_pages"] == 2

    def test_an_operative_note_ends_on_the_surgeons_signature_after_the_operative_body(self):
        """2026-12-07 (user): Main / Additional for Operative Notes too; the operative body is its plan."""
        from modules.continuity import pn_sections

        pages = [page(1, "OPERATIVE REPORT\nPre-operative diagnosis: cholelithiasis", page_type="Operative Note"),
                 page(2, "Procedure performed: laparoscopic cholecystectomy\nFindings: inflamed gallbladder\n"
                         "Estimated blood loss: 10 mL\n" + SIGNED, signed=True, page_type="Operative Note"),
                 page(3, "Pathology Report\nGallbladder, chronic cholecystitis", page_type="Operative Note")]
        rows = rows_for(pages, final_type="Operative Note")
        pn_sections.apply(rows, pages)
        assert [r["pn_section"] for r in rows] == ["note", "note", "additional"]
        assert rows[1]["is_note_end"] and rows[1]["note_end_reason"] == "signature_after_plan"
        # Without the operative body the same signature is only tier 2.
        assert pn_sections.note_end(pages)[1] == "signature"
        assert pn_sections.note_end(pages, "Operative Note")[1] == "signature_after_plan"

    def test_the_canon_adds_operative_notes_to_the_sections_not_to_the_run_on_rule(self):
        from modules.continuity.engine import load_rules

        rules = load_rules()
        assert set(rules.note_section_families) == {"Progress Note", "Operative Note"}
        assert rules.progress_note_families == ("Progress Note",)

    def test_no_signature_falls_back_to_the_last_page_and_flags_review(self):
        from modules.continuity import pn_sections

        pages = [page(1, "Chief Complaint: cough"), page(2, "Plan: rest")]
        rows = rows_for(pages)
        pn_sections.apply(rows, pages)
        assert [r["pn_section"] for r in rows] == ["note", "note"]
        assert rows[1]["is_note_end"] and rows[1]["note_end_reason"] == "fallback_last_page"
        assert rows[1]["note_end_confidence"] == 0.5 and rows[1]["review_required"]
        assert "unsigned note" in rows[1]["evidence"]

    def test_a_signature_before_the_plan_loses_to_a_signature_after_it(self):
        from modules.continuity import pn_sections

        pages = [page(1, "Intake\n" + SIGNED, signed=True), page(2, "Assessment:\nstable\n" + SIGNED, signed=True),
                 page(3, "Orders Placed")]
        k, reason = pn_sections.note_end(pages)
        assert (k, reason) == (1, "signature_after_plan")

    def test_a_patient_signature_does_not_end_the_note(self):
        from modules.continuity import pn_sections

        assert pn_sections.other_signer_only("Consent\nPatient signature: ____\nDate")
        assert not pn_sections.other_signer_only("Plan\n" + SIGNED)
        pages = [page(1, "Assessment: ok\nPatient signature: ____", signed=True), page(2, "more")]
        k, reason = pn_sections.note_end(pages)
        assert reason == "fallback_last_page" and k == 1

    def test_printed_page_n_of_n_is_a_weak_end(self):
        from modules.continuity import pn_sections

        pages = [page(1, "note", printed=(1, 2)), page(2, "note end", printed=(2, 2)), page(3, "attachment")]
        assert pn_sections.note_end(pages) == (1, "page_n_of_n")

    def test_other_documents_have_no_section(self):
        from modules.continuity import pn_sections

        pages = [page(1, "Lab Report", page_type="Lab Report")]
        rows = rows_for(pages, final_type="Lab Report")
        pn_sections.apply(rows, pages)
        assert rows[0]["pn_section"] is None and rows[0]["is_note_end"] is False


class TestDownstream:
    def test_encounter_additional_pages_do_not_vote(self):
        from modules.continuity import encounter

        pages = [{"page_id": 1, "names": ["Progress Note"], "votes": True, "model": {"class": "Outpatient (F2F)", "p": 0.45}},
                 {"page_id": 2, "names": ["Progress Note"], "votes": False, "model": {"class": "Inpatient", "p": 0.99}}]
        assert encounter.decide(pages, "Progress Note")["encounter_type"] == "outpatient_f2f"
        pages[1]["votes"] = True
        assert encounter.decide(pages, "Progress Note")["encounter_type"] == "inpatient"

    def test_sequencing_fences_note_and_additional_apart(self):
        from modules.sequencing.stage import _fence

        assert _fence({"document_seq": 3}) == 3
        assert _fence({"document_seq": 3, "pn_section": "note"}) == "3:note"
        assert _fence({"document_seq": 3, "pn_section": "additional"}) == "3:additional"
        assert _fence({}) is None

    def test_final_signature_is_anchored_on_the_note_end(self):
        from modules.imaging_final.stage import MIDDLE_SIGNATURE_FACTOR, progress_note_signatures

        verdict = SimpleNamespace(page_type="Progress Note", page_subtype="Progress Note")
        sigs = {pid: {"provider_confidence": 0.9} for pid in (1, 2, 3, 4)}
        sections = {1: {"pn_section": "note"}, 2: {"pn_section": "note"},
                    3: {"pn_section": "note", "is_note_end": True}, 4: {"pn_section": "additional"}}
        out = progress_note_signatures(sigs, {1: [1, 2, 3, 4]}, {1: verdict}, sections=sections)
        assert out[1]["provider_confidence"] == 0.9 and out[3]["provider_confidence"] == 0.9
        assert out[2]["provider_confidence"] == round(0.9 * MIDDLE_SIGNATURE_FACTOR, 4)
        assert out[4]["provider_confidence"] == 0.9  # an attachment keeps its own
        # Without sections: the old rule (the last page keeps its signature).
        old = progress_note_signatures(sigs, {1: [1, 2, 3, 4]}, {1: verdict})
        assert old[4]["provider_confidence"] == 0.9 and old[3]["provider_confidence"] < 0.9


class TestDuplicateCheckPlace:
    def test_default_is_after_continuity(self):
        from common import config
        from modules.blank_junk.stage import duplicate_check_here
        from modules.continuity import dup_check

        assert config.DUPLICATE_CHECK_AT == "continuity"
        assert dup_check.enabled() and not duplicate_check_here()

    def test_blank_junk_compares_nothing_when_duplicates_are_left_to_continuity(self):
        from modules.blank_junk.stage import _classify

        text = " ".join(f"word{i}" for i in range(60))
        pages = [{"id": 1, "page_name": "1.jpg", "page_number": 1}, {"id": 2, "page_name": "2.jpg", "page_number": 2}]
        texts = {1: text, 2: text}
        on = _classify(pages, texts, set(), prior_main_ids={1, 2}, exact_near=True, find_duplicates=False)
        off = _classify(pages, texts, set(), prior_main_ids={1, 2}, exact_near=True, find_duplicates=False,
                        duplicates=False)
        assert any(r["flag"] == "duplicate" for r in on)
        assert not any(r["flag"] == "duplicate" for r in off)

    def test_find_takes_the_callers_hard_block(self):
        import sys

        sys.path.insert(0, str(REPO / "core-pipeline" / "modules" / "blank_junk"))
        import dup_rules

        text = " ".join(f"word{i}" for i in range(60))
        pages = [dup_rules.Page(page_id=i, position=i, text=text) for i in (1, 2)]
        assert dup_rules.find(pages)[2].is_duplicate
        out = dup_rules.find(pages, extra_block=lambda a, b: dup_rules.BLOCK_DOS)
        assert not out[2].is_duplicate and out[2].label == "copy" and out[2].blocked_by == dup_rules.BLOCK_DOS

    def test_dos_block_reads_the_documents_final_dos(self):
        from modules.continuity import dup_check

        inputs = [page(1), page(2), page(3, page_type="Lab Report")]
        rows = [{"final_dos_from": "2024-01-01"}, {"final_dos_from": "2024-02-02"}, {"final_dos_from": "2024-02-02"}]
        block = dup_check.dos_block(inputs, rows)
        assert block(1, 2) == "date of service"
        assert block(1, 3) == ""  # not both Progress Notes
        rows[1]["final_dos_from"] = "2024-01-01"
        assert dup_check.dos_block(inputs, rows)(1, 2) == ""


class TestSchema:
    def test_continuity_table_and_migration_carry_the_note_columns(self):
        schema = (REPO / "schema/schema.sql").read_text(encoding="utf-8")
        migration = (REPO / "schema/migrations/2026-12-06.sql").read_text(encoding="utf-8")
        for column in ("pn_section", "is_note_end", "note_end_reason", "note_end_confidence"):
            assert column in schema and f"ADD COLUMN IF NOT EXISTS {column}" in migration

    def test_reasons_fit_the_column(self):
        from modules.continuity import pn_sections

        assert all(len(reason) <= 40 for reason in pn_sections.CONFIDENCE)


def test_end_to_end_note_sections_and_a_duplicate_found_after_continuity(tmp_path, monkeypatch):
    """Continuity on the in-memory store: page 1 a signed note, page 2 another visit, page 3 an exact
    copy of page 1 (each a one-page document) -- a duplicate written as pass 3, joined to page 1's document."""
    from common import config
    from common.db import (
        connect, disable_skip_db_write, enable_skip_db_write, get_blank_junk_final, init_page_stages, list_pages,
        upsert_blank_junk, upsert_chart, upsert_dos, upsert_ocr_result, upsert_page_classification, upsert_pages,
    )
    from common import db
    from modules.continuity import dup_stage
    from modules.continuity import stage as continuity_stage
    from modules.extraction import stage as extraction_stage
    from modules.extraction import staging

    monkeypatch.setattr(config, "DATA_ROOT", tmp_path)
    monkeypatch.setattr(continuity_stage, "connect", db.connect)
    monkeypatch.setattr(dup_stage, "connect", db.connect)
    monkeypatch.setattr(extraction_stage, "ensure_staging",
                        lambda *_: staging.Staged({"version": staging.SCHEMA_VERSION, "pages": {}}))
    store = enable_skip_db_write(reset=True)
    # 2026-12-06: over 100 body words (the new duplicate limit); page 2 another visit (its own DOS).
    body = "\n".join(" ".join(f"finding{i}{j}" for j in range(6)) for i in range(20))
    other = "\n".join(" ".join(f"other{i}{j}" for j in range(6)) for i in range(20))
    note = f"Progress Note\nChief Complaint: cough\n{body}\nAssessment and Plan:\nBronchitis, rest\n{SIGNED}"
    texts = {1: note, 2: f"Progress Note\nChief Complaint: knee\n{other}\nAssessment and Plan:\nSprain\n{SIGNED}", 3: note}
    try:
        with connect() as conn:
            cid = int(upsert_chart(conn, chart_name="chart_pn", source="local")["id"])
            upsert_pages(conn, cid, [{"page_name": f"{n}.jpg", "page_number": n} for n in (1, 2, 3)])
            pages = list_pages(conn, cid)
            init_page_stages(conn, cid)
            ids = {p["page_number"]: p["id"] for p in pages}
            for n, pid in ids.items():
                upsert_ocr_result(conn, chart_id=cid, page_id=pid, ocr_type="azuredocintel", raw_text=texts[n])
                upsert_ocr_result(conn, chart_id=cid, page_id=pid, ocr_type="docling", raw_text=texts[n])
                family = "Progress Note"
                upsert_page_classification(conn, chart_id=cid, page_id=pid, page_type=family, page_subtype=family,
                                           classification_category="codeable", keyword_title_hit=True,
                                           axes={"l1": family})
                # 2026-12-10: page 2 is Blank by the stage, Main by the LLM (set below).
                upsert_blank_junk(conn, chart_id=cid, page_id=pid, blank_junk_flag="blank" if n == 2 else "not_blank_junk",
                                  pass_no=2, ocr_source="azuredocintel", confidence=0.9, reason="R5 keep")
                day = "2024-05-02" if n == 2 else "2024-03-14"
                upsert_dos(conn, chart_id=cid, page_id=pid, date_of_service_from=day,
                           date_of_service_to=day, date_of_service_from_doclevel=None,
                           date_of_service_to_doclevel=None, confidence=0.9)
            db.mark_blank_junk_final(conn, cid)

        # 2026-12-12 (overhaul 6a): continuity groups, then the duplicates stage finds the duplicate.
        assert continuity_stage.run(cid, force=True)["duplicate_check"] is None
        result = dup_stage.run(cid, force=True)
        assert result["duplicate_check"]["duplicates"] == {str(ids[3]): ids[1]}
        with connect() as conn:
            final = get_blank_junk_final(conn, cid)
        assert final[ids[3]]["blank_junk_flag"] == "duplicate" and final[ids[3]]["duplicate_of_page_id"] == ids[1]
        assert "found after continuity" in final[ids[3]]["reason"]
        assert {row["pass_no"] for (pid, _), row in store.blank_junk.items() if pid == ids[3]} == {2, 3}
        # 2026-12-12 (user): the stage's own verdict stands in Extracted (the LLM's goes to Final (LLM)).
        assert final[ids[2]]["blank_junk_flag"] == "blank"
        grouping = {r["page_id"]: r for r in store.continuity.values()}
        assert ids[3] not in grouping  # a duplicate has no continuity row
        assert grouping[ids[1]]["pn_section"] == "note" and grouping[ids[1]]["is_note_end"] is True
        assert grouping[ids[1]]["note_end_reason"] == "signature_after_plan"
        assert grouping.get(ids[2], {}).get("segment_kind", "blank_junk") != "main"  # the blank page is no document page
        scores = json.loads(Path(result["continuity_json"]).read_text(encoding="utf-8"))
        assert scores["progress_notes"][0]["note_end_reason"] == "signature_after_plan"
        assert scores["duplicate_check"]["compared"] >= 2

        # A second run starts again from blank / junk's verdicts and finds the same duplicate.
        continuity_stage.run(cid, force=True)
        again = dup_stage.run(cid, force=True)
        assert again["duplicate_check"]["duplicates"] == {str(ids[3]): ids[1]}
    finally:
        disable_skip_db_write()


class TestEncounterSignature:
    """2026-12-05 (user): mid-page signatures dropped; one signature per encounter (end, else first,
    else none); the note-end page is Progress Note / Signature."""

    @staticmethod
    def row(signed=False, mid=False, subtype="Assessment and Plan", flag="not_blank_junk"):
        return {"page_type": "Progress Note", "page_subtype": subtype, "blank_junk_flag": flag,
                "signature_present": signed, "provider_name": "Dr A" if signed else None,
                "provider_credentials": "MD" if signed else None, "provider_confidence": 0.95 if signed else None,
                "signers": [{"name": "Dr A", "mid_page": True}] if mid else ([{"name": "Dr A"}] if signed else None),
                "confidences": {"provider": 0.95}}

    def test_the_end_wins_and_every_other_page_is_no(self):
        from modules.imaging_final import encounter_signature as es

        rows = {1: self.row(signed=True), 2: self.row(signed=True), 3: self.row(signed=True), 4: self.row(signed=True)}
        continuity = {3: {"is_note_end": True}}
        counts = es.apply(rows, {1: [1, 2, 3, 4]}, continuity)
        # 2026-12-09 (user): the later of the last page and the note end -- here the last page (4)
        assert [rows[p]["signature_present"] for p in (1, 2, 3, 4)] == [False, False, False, True]
        assert counts["kept_end"] == 1 and counts["encounter_dropped"] == 3
        # 2026-12-13 (user): a dropped signature takes 30 points off its own confidence (0.95 -> 0.65).
        assert rows[1]["confidences"]["provider"] == 0.65
        # 2026-12-11 (user: "every encounter should have exactly one sign"): the Sign Page follows the
        # signature that survived (4), not continuity's note end (3).
        assert rows[4]["page_subtype"] == "Signature" and rows[4]["continuation_rule"] == "note_end_signature"
        assert rows[3]["page_subtype"] != "Signature"

    def test_unsigned_end_falls_back_to_the_first_page_else_none(self):
        from modules.imaging_final import encounter_signature as es

        rows = {1: self.row(signed=True), 2: self.row(signed=True), 3: self.row()}
        es.apply(rows, {1: [1, 2, 3]}, {})
        assert [rows[p]["signature_present"] for p in (1, 2, 3)] == [True, False, False]
        rows = {1: self.row(signed=True), 2: self.row(), 3: self.row(), 4: self.row()}
        es.apply(rows, {1: [1, 2, 3, 4]}, {})
        assert [rows[p]["signature_present"] for p in (1, 2, 3, 4)] == [True, False, False, False]
        # 2026-12-13 (user): a signed page next to the unsigned last page keeps it (rule 2b).
        rows = {1: self.row(), 2: self.row(signed=True), 3: self.row()}
        counts = es.apply(rows, {1: [1, 2, 3]}, {})
        assert [rows[p]["signature_present"] for p in (1, 2, 3)] == [False, True, False] and counts["kept_near_end"] == 1
        rows = {1: self.row(), 2: self.row(), 3: self.row()}
        assert es.apply(rows, {1: [1, 2, 3]}, {})["no_signature"] == 1

    def test_a_duplicate_carries_its_originals_signature(self):
        """2026-12-09 (user: "its anchor page has Yes - copy that from anchor page too"): a duplicate
        takes its original's Final signature with the rest (2026-12-07 it did not)."""
        from modules.imaging_final.stage import take_original

        original = {**self.row(signed=True), "dos_from": "2024-01-02", "dos_to": "2024-01-02", "member_name": "X",
                    "member_dob": None, "member_id": None, "document_seq": 1, "specialty": None, "model_type": None,
                    "codability": "Codable", "classification_category": None, "continuation_rule": None,
                    "needs_review": False, "encounter_type": None, "provider_version": "v1"}
        dup = {"blank_junk_flag": "duplicate", "confidences": {"blank_junk": 0.99}}
        take_original(dup, original, 7)
        assert dup["page_subtype"] == "Assessment and Plan" and dup["dos_from"] == "2024-01-02"
        assert dup["signature_present"] is True and dup["provider_name"] == original["provider_name"]
        assert dup["confidences"]["provider"] == original["confidences"]["provider"]
        assert dup["confidences"]["blank_junk"] == 0.99
        assert original["signature_present"] is True

    def test_a_copy_page_is_never_filled_with_its_originals_signature(self):
        from modules.imaging_final.stage import fill_from_original

        original = {**self.row(signed=True), "dos_from": "2024-01-02", "dos_to": "2024-01-02", "member_name": "X",
                    "member_dob": None, "member_id": None, "document_seq": 1, "specialty": None, "model_type": None,
                    "codability": None, "classification_category": None, "continuation_rule": None,
                    "needs_review": False, "encounter_type": None, "provider_version": "v1"}
        copy = {**self.row(), "dos_from": None, "dos_to": None, "member_name": None}
        fill_from_original(copy, original, dos_blocked=False)
        assert copy["dos_from"] == "2024-01-02" and copy["member_name"] == "X"
        assert copy["signature_present"] is False and copy["provider_name"] is None
        assert copy["provider_confidence"] is None and copy.get("provider_version") is None

    def test_signature_keys_are_all_copied_values(self):
        from modules.imaging_final import encounter_signature as es
        from modules.imaging_final.stage import COPIED_FROM_REFERENCE

        assert es.SIGNATURE_KEYS <= set(COPIED_FROM_REFERENCE)

    def test_a_mid_page_signature_is_dropped(self):
        from modules.imaging_final import encounter_signature as es

        # More of the encounter follows (page 2) and page 2 is signed: dropped. On the encounter's last
        # page it closes the encounter and stays (2026-12-09, user); as the encounter's only signature it
        # stays too (2026-12-13, user, rule 2b).
        rows = {1: self.row(signed=True, mid=True), 2: self.row(signed=True)}
        counts = es.apply(rows, {1: [1, 2]}, {})
        assert rows[1]["signature_present"] is False and counts["mid_page_dropped"] == 1
        rows = {1: self.row(signed=True, mid=True), 2: self.row()}
        counts = es.apply(rows, {1: [1, 2]}, {})
        assert rows[1]["signature_present"] is True and counts["kept_near_end"] == 1
        rows = {1: self.row(signed=True, mid=True)}
        es.apply(rows, {1: [1]}, {})
        assert rows[1]["signature_present"] is True

    def test_signature_subtype_comes_from_continuity_not_the_classifier(self):
        from modules.imaging_final import encounter_signature as es

        # Six unsigned pages (not a short unsigned note): no signature survives, so the note end is
        # the Sign Page (2026-12-11).
        rows = {1: self.row(), 2: self.row(subtype="Signature"), **{p: self.row() for p in (3, 4, 5, 6)}}
        es.apply(rows, {1: [1, 2, 3, 4, 5, 6]}, {1: {"is_note_end": True}})
        assert rows[1]["page_subtype"] == "Signature"
        assert rows[2]["page_subtype"] == "Others" and rows[2]["continuation_rule"] == "signature_not_note_end"
