"""LLM Assist suggested changes (2026-12-09, user): budget, blank / junk prompt, DOS Not Found, scanned signature mark."""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "core-pipeline"))

from modules.llm_assist import stage  # noqa: E402

PROMPTS = json.loads((Path(__file__).resolve().parents[1] / "core-pipeline/resources/canon/llm_prompts.json")
                     .read_text(encoding="utf-8"))


# --- DOS: a wrong Extracted date becomes Not Found -------------------------------------------------

def test_dob_only_date_is_removed_as_not_found():
    page = "Patient: Jane Roe\nDOB: 03/14/1950\nAssessment: stable\nPlan: continue"
    got = stage.dos_answer({"dos_from": None, "not_found": True, "wrong_because": "dob", "confidence": 0.9},
                           "1950-03-14", None, 0.4, [], page)
    assert got["not_found"] and got["from"] is None and got["wrong_because"] == "dob" and got["confidence"] == 0.9


def test_print_stamp_and_next_visit_dates_are_removable():
    page = "Printed on 07/10/2025\nFindings normal\nNext visit: 08/01/2025"
    assert stage.dos_answer({"dos_from": None, "not_found": True, "confidence": 0.99}, "2025-07-10", None, 0.4, [], page)["not_found"]
    assert stage.dos_answer({"dos_from": None, "not_found": True, "confidence": 0.8}, "2025-08-01", None, 0.4, [], page)["not_found"]
    assert stage.dos_answer({"dos_from": None, "not_found": True, "confidence": 0.99}, "2025-07-10", None, 0.4, [], page)["confidence"] == 0.95


def test_a_keyed_date_on_the_page_is_never_removed():
    page = "Progress Note\nDate of Service: 07/04/2024\nAssessment: stable"
    got = stage.dos_answer({"dos_from": None, "not_found": True, "confidence": 0.9}, "2024-07-04", None, 0.4, [], page)
    assert "refused" in got
    # a bare null with no not_found is a removal too, and is checked the same way
    assert "refused" in stage.dos_answer({"dos_from": None, "confidence": 0.9}, "2024-07-04", None, 0.4, [], page)


def test_date_not_on_the_page_is_removable():
    got = stage.dos_answer({"dos_from": None, "not_found": True, "wrong_because": "not_on_page", "confidence": 0.7},
                           "2024-01-02", None, 0.4, [], "Plan: continue meds")
    assert got["not_found"]


def test_no_extracted_dos_and_null_answer_agrees():
    got = stage.dos_answer({"dos_from": None, "not_found": False, "confidence": 0.8}, None, None, 0.4, [], "text")
    assert got["from"] is None and got["agrees"] and not got.get("not_found")


def test_dos_prompt_checks_the_extracted_date_first():
    dos = PROMPTS["blocks"]["dos"]
    assert "First check the Extracted DOS" in dos and '"not_found": true | false' in dos and "wrong_because" in dos
    assert "Never fill a missing DOS from the PREVIOUS or NEXT page" in dos


def test_final_applies_a_not_found_dos():
    from modules.llm_assist import values

    rows = {1: {"llm_method": "not_found", "llm_dos_from": None, "llm_dos_to": None, "llm_confidence": 0.9,
                "date_of_service_from": "1950-03-14", "date_of_service_to": "1950-03-14", "confidence": 0.4,
                "llm_detail": {"based_on": {"from": "1950-03-14", "to": "1950-03-14"}}}}
    assert values.apply_to_dos(rows) == {1}
    assert rows[1]["date_of_service_from"] is None and rows[1]["confidence"] == 0.9


# --- provider: a scanned / handwritten mark at the end counts ---------------------------------------

PAGE = "Assessment: stable\nPlan: follow up 3 months\nProvider Signature: ____"


def test_scanned_mark_with_detector_ink_is_signed():
    found = {"signed": True, "provider_name": None, "position": "end", "mark": "image", "confidence": 0.7}
    got = stage.provider_answer(found, "Assessment: stable\nPlan: continue", False, None, 0.4, ink_at_end=True)
    assert got["signed"] and got["mark"] == "image" and got["name"] is None


def test_scanned_mark_sure_answer_without_detector_is_signed():
    found = {"signed": True, "position": "end", "mark": "image", "confidence": 0.9}
    assert stage.provider_answer(found, "Plan: continue", False, None, 0.4)["signed"]


def test_unsure_mark_without_detector_is_refused():
    found = {"signed": True, "position": "end", "mark": "image", "confidence": 0.7}
    assert stage.provider_answer(found, "Plan: continue", False, None, 0.4) is None


def test_mark_in_the_middle_or_text_mark_without_words_is_not_signed():
    mid = {"signed": True, "position": "middle", "mark": "image", "confidence": 0.95}
    assert stage.provider_answer(mid, "Plan: continue", False, None, 0.4)["signed"] is False
    text = {"signed": True, "position": "end", "mark": "text", "confidence": 0.95}
    assert stage.provider_answer(text, "Plan: continue", False, None, 0.4) is None


def test_provider_prompt_mentions_marks_and_patient_signatures():
    provider = PROMPTS["blocks"]["provider"]
    assert '"mark": "text" | "image" | null' in provider and "scanned, stamped or handwritten" in provider
    assert "patient, guardian, parent, witness" in provider


# --- blank / junk prompt -------------------------------------------------------------------------

def test_blank_junk_prompt_ordered_checks():
    bj = PROMPTS["blocks"]["blank_junk"]
    for needle in ("Work in this order", "Forms are main", "index page", "mostly links", "own_content",
                   "however few words -> main", "provider's own signing of the note"):
        assert needle in bj, needle
    assert "8 of them" not in bj and "words_not_on_previous_or_next_page" not in bj


def test_canon_flags():
    canon = json.loads((Path(__file__).resolve().parents[1] / "core-pipeline/resources/canon/llm_canon.json")
                       .read_text(encoding="utf-8"))
    assert canon["flags"]["B1"] == {"every_short_page": True} and canon["flags"]["B2"]["confidence_below"] == 0.90
    assert "blank_junk_main_min_new_words" not in canon


def test_provider_prompt_defines_end_and_middle():
    provider = PROMPTS["blocks"]["provider"]
    assert '"middle": another note or section with its own clinical content STARTS below it' in provider
    assert 'When unsure, "end"' in provider and "a cc / copy-to list" in provider
    assert "A provider's letter about a visit" in provider


def test_llm_stage_clears_answers_not_sent_this_run():
    import inspect
    source = inspect.getsource(stage.run)
    assert "if \"page_type\" not in sent_now" in source and "if \"blank_junk\" not in sent_now" in source


def test_provider_prompt_a_running_footer_is_not_a_signature():
    provider = PROMPTS["blocks"]["provider"]
    assert "a running footer or header that repeats the note title with the provider's name" in provider
