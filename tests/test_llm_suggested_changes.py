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
    assert canon["flags"]["B1"]["unsure_min"] == 0.35 and canon["flags"]["B1"]["confidence_below"] == 0.70
    assert canon["flags"]["B2"]["enabled"] is False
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


def test_a_rejected_dos_answer_is_not_found_unless_extracted_is_above_80():
    # 2026-12-09 (user: "Rejected in low confidence - make it not found; above 80 retain")
    from modules.llm_assist import values

    base = {"llm_dos_from": "2022-08-29", "llm_dos_to": "2022-08-29", "llm_method": "extracted"}
    low = stage._rejected_dos(dict(base, llm_confidence=0.3), 0.3, {}, "no proof")
    assert low["llm_method"] == "rejected" and low["llm_dos_from"] is None and low["llm_confidence"] == 0.9
    detail: dict = {}
    high = stage._rejected_dos(dict(base, llm_confidence=0.85), 0.85, detail, "no proof")
    assert high["llm_dos_from"] == "2022-08-29" and high["llm_confidence"] == 0.85 and "Extracted kept" in detail["error"]
    assert stage._rejected_dos(dict(base, llm_confidence=0.8), 0.8, {}, "x")["llm_dos_from"] is None  # 80% itself

    rows = {1: {**low, "date_of_service_from": "2022-08-29", "date_of_service_to": "2022-08-29", "confidence": 0.3,
                "llm_detail": {"based_on": {"from": "2022-08-29", "to": "2022-08-29"}}}}
    assert values.apply_to_dos(rows) == {1} and rows[1]["date_of_service_from"] is None


def test_a_failed_call_is_never_a_rejection():
    # 2026-12-09 (user: "rejection shouldn't be rate limit rejection or something")
    import inspect

    source = inspect.getsource(stage.run)
    assert 'detail["review"] = "the LLM call failed: Extracted kept"' in source
    assert 'if checked is None and "error" in got:' in source


def test_dos_prompt_never_takes_a_medication_or_order_date():
    dos = PROMPTS["blocks"]["dos"]
    assert "a medication or order date" in dos and "discontinued, refill" in dos and '"medication_or_order_date"' in dos


def test_a_medication_end_date_may_be_removed():
    line = "End date: 9/25/2024 Refill: 1 refill by 6/19/2025 Discontinued on: 9/25/2024"
    assert stage.dos_removal_refused("2024-09-25", line) is None


def test_agreeing_with_an_unsure_pick_does_not_raise_it_to_high():
    # 2026-12-09 (user: page 19, Extracted 0.30, LLM agreed at 0.88 -> 0.916)
    assert stage.combined_confidence(0.88, 0.30, True) == 0.5  # agreed_low_max 0.70, then +0.20 over 0.30
    assert stage.combined_confidence(0.60, 0.30, True) == 0.5  # +0.20 at most (2026-12-11)
    assert stage.combined_confidence(0.80, 0.75, True) == 0.9  # a sure pick still compounds, to 0.90 at most (2026-12-11)


def test_the_admission_header_is_proof():
    body = "\n".join(f"Discharge Medications line {n}" for n in range(30))
    page = "MRN 00743254\nAdm: 8/14/2024, D/C: 8/14/2024\n" + body
    found = {"proof": {"key": "Adm", "line": "Adm: 8/14/2024, D/C: 8/14/2024"}}
    assert stage.dos_proof_missing(found, "2024-08-14", None, page) is None
    found = {"proof": {"key": "Date", "line": "Printed Date 8/14/2024"}}
    assert stage.dos_proof_missing(found, "2024-08-14", None, "Printed Date 8/14/2024\n" + body) is not None
    assert "Adm: 8/14/2024, D/C: 8/14/2024" in PROMPTS["blocks"]["dos"]


def test_a_procedure_label_is_not_a_signer():
    # 2026-12-09 (user): 42.jpg -- "YAG Capsulotomy" / "OD." answered as the provider signature
    from modules.names import is_not_person, trim_provider_name

    assert is_not_person("YAG Capsulotomy") and is_not_person("Cataract Extraction Surgery")
    assert not any(is_not_person(n) for n in ("Agnieszka Chrostowski", "John Ingram", "Denise Bobovnyik"))
    assert trim_provider_name("YAG Capsulotomy") is None
    page = "Assessment\nPlan: YAG Capsulotomy OD.\nsigned YAG Capsulotomy OD."
    got = stage.provider_answer({"signed": True, "provider_name": "YAG Capsulotomy", "credentials": "OD.",
                                 "position": "end", "mark": "text", "confidence": 0.65}, page, True, "YAG Capsulotomy", 0.3)
    assert got["signed"] is False and got["name"] is None and got["credentials"] is None
    assert "Capsulotomy" in PROMPTS["blocks"]["provider"] and "OD, OS, OU" in PROMPTS["blocks"]["provider"]


def test_agreeing_with_a_keyless_date_needs_a_dos_key():
    # 2026-12-09 (user): 4.jpg, a Past Medical History date "agreed" with proof "No Key Header"
    page = "\n".join(["Past Medical History:", "Diagnosis Date", "Dysuria 09/21/2023"] + [f"line {n}" for n in range(30)])
    numbered = [{"n": 2, "key": "", "tier": "keyless", "dos_from": "2023-09-21", "value": "09/21/2023"}]
    answer = {"dos_from": "2023-09-21", "candidate": 2, "not_found": False, "confidence": 0.9,
              "proof": {"key": "No Key Header", "line": "09/21/2023"}}
    got = stage.dos_answer(answer, "2023-09-21", "2023-09-21", 0.3, numbered, page)
    assert "no_proof" in got
    keyed = [{"n": 1, "key": "Encounter Date", "tier": "service", "dos_from": "2024-07-17", "value": "7/17/2024"}]
    ok = stage.dos_answer({"dos_from": "2024-07-17", "candidate": 1, "confidence": 0.9}, "2024-07-17", None, 0.87,
                          keyed, "Encounter Date: 7/17/2024\n" + page)
    assert ok["agrees"] is True
    assert "Past Medical / Surgical History" in PROMPTS["blocks"]["dos"]


def test_agreeing_with_a_keyless_date_needs_a_dos_key():
    # 2026-12-09 (user): 4.jpg, a Past Medical History date "agreed" with proof "No Key Header"
    page = "\n".join(["Past Medical History:", "Diagnosis Date", "Dysuria 09/21/2023"] + [f"line {n}" for n in range(30)])
    numbered = [{"n": 2, "key": "", "tier": "keyless", "dos_from": "2023-09-21", "value": "09/21/2023"}]
    answer = {"dos_from": "2023-09-21", "candidate": 2, "not_found": False, "confidence": 0.9,
              "proof": {"key": "No Key Header", "line": "09/21/2023"}}
    assert "no_proof" in stage.dos_answer(answer, "2023-09-21", "2023-09-21", 0.3, numbered, page)
    keyed = [{"n": 1, "key": "Encounter Date", "tier": "service", "dos_from": "2024-07-17", "value": "7/17/2024"}]
    ok = stage.dos_answer({"dos_from": "2024-07-17", "candidate": 1, "confidence": 0.9}, "2024-07-17", None, 0.87,
                          keyed, "Encounter Date: 7/17/2024\n" + page)
    assert ok["agrees"] is True
    assert "Past Medical / Surgical History" in PROMPTS["blocks"]["dos"]


def test_a_header_only_page_is_not_made_main():
    # 2026-12-10 (user): page 7 -- the banner, MRN, Admit / Discharge dates and an empty "Progress Notes"
    # title, all repeated on the next page: the LLM's main is not used. A page with its own line is.
    banner = ("y=0.05 [text] Southwest General\ny=0.10 [text] Name: Young Stephen MRN: 003081043\n"
              "y=0.14 [text] Admit Date: 5/17/2024 Discharge Date: 5/31/2024\ny=0.20 [section_header] Progress Notes\n")
    foot = "y=0.95 [text] L=Low, H=High, *=Abnormal, C=Critical\ny=0.97 [text] Print Date/Time: 5/16/2025 Page {n} of 3\n"
    page = banner + foot.format(n=2)
    following = banner + "y=0.30 [text] Assessment: stable, continue current medications\n" + foot.format(n=3)
    assert stage.only_repeated_lines(page, None, following) is True
    own = banner + "y=0.40 [text] BP 137/80 pulse 66 weight 68 kg\n" + foot.format(n=2)
    assert stage.only_repeated_lines(own, None, following) is False
    assert stage.only_repeated_lines(page, None, None) is False  # no neighbour: nothing to compare


def test_blank_junk_prompt_explains_the_pipeline_facts():
    # 2026-12-10 (user: "is the algo status not passed to LLM?")
    block = PROMPTS["blocks"]["blank_junk"]
    assert "rule_reason" in block and "model_p_junk" in block and "short_page" in block


def test_an_llm_raise_is_at_most_20_points_and_never_over_90_unless_it_was():
    # 2026-12-11 (user: "not increase the confidence by more than 20% and also not make it >90% if
    # the original wasn't"; was +0.25 and 0.95 on 2026-12-10)
    assert stage.combined_confidence(0.95, 0.40, False) == 0.6
    assert stage.combined_confidence(0.95, 0.85, True) == 0.9
    assert stage.combined_confidence(0.95, 0.90, True) == 0.9
    assert stage.combined_confidence(0.99, None, False) == 0.9  # no previous one: not over 90%
    assert stage.combined_confidence(0.95, 0.93, True) == 0.95  # already over 90%: may go to 0.95
    assert stage.combined_confidence(0.50, 0.93, False) == 0.93  # never lowered by the cap


def test_several_dos_candidates_lower_the_llm_dos_confidence_even_when_it_picks():
    # 2026-12-11 (user: "LLM if it finds multiple DOS candidates lowers the confidence even if it picks")
    one = [{"n": 1, "key": "DOS", "value": "03/01/2024", "dos_from": "2024-03-01"},
           {"n": 2, "key": "Date of Service", "value": "03/01/2024", "dos_from": "2024-03-01"}]
    two = one + [{"n": 3, "key": "Order Date", "value": "02/20/2024", "dos_from": "2024-02-20"}]
    alone = stage.dos_answer({"dos_from": "2024-03-01", "confidence": 0.9}, "2024-03-01", None, 0.6, one, "")
    several = stage.dos_answer({"dos_from": "2024-03-01", "confidence": 0.9}, "2024-03-01", None, 0.6, two, "")
    assert alone["confidence"] == 0.8 and several["confidence"] == 0.7
    assert stage.combined_confidence(0.30, 0.60, False) == 0.60  # never lowered by the cap


PAGE_58 = """Aultman Pain Management Alliance
Patient: Rodriguez Stephen V   Admit: 10/30/2024
Office Notes
What How Much When Why Instructions
methotrexate 0.5 Milliliter Every Sunday Contact prescriber if questions
omeprazole 1 cap by mouth Once a day
Pharmacy Information
GIANT EAGLE #4387
Digitally Signed by DALLARA, ROBERT W MD on 10/30/2024 02:55 PM
LAB LEGEND (c) = Corrected A = Abnormal
Report Request ID: 169089714 Page 6 of 6 Print Date/Time: 5/19/2025"""


def test_an_e_signature_with_no_new_note_below_is_kept():
    # 2026-12-10 (user: a note's last page lost its signature, so it read Additional and kept its own type)
    for said in ({"signed": False, "confidence": 0.9}, {"signed": True, "position": "middle", "confidence": 0.9}):
        got = stage.provider_answer(said, PAGE_58, True, "Dallara Robert W", 0.95)
        assert got["signed"] and got["agrees"] and got["name"] == "Dallara Robert W" and got["kept"]
        assert got["confidence"] == 0.95
    # a new note below the signature: the LLM's "middle" stands
    two = PAGE_58.replace("LAB LEGEND", "PROGRESS NOTE\nDate of Service: 11/02/2024\nChief Complaint: back pain\nHPI: worse\nLAB LEGEND")
    assert stage.e_signature_closes(PAGE_58) and not stage.e_signature_closes(two)


def test_a_non_codable_page_keeps_its_signature_until_final():
    # 2026-12-10 (user): the LLM stage no longer clears a signature by the page's own Non-Codable type
    # (continuity needs it for the note end); Final clears it by the FINAL codability.
    import inspect

    from modules.imaging_final import chart_codability

    source = inspect.getsource(stage)
    assert '"llm_method": NON_CODABLE_METHOD' not in source and 'pop("provider", None)' not in source
    rows = {1: {"codability": "Non-Codable", "signature_present": True, "provider_name": "Dr A", "confidences": {}}}
    assert chart_codability.clear_non_codable_signatures(rows) == 1 and rows[1]["signature_present"] is False
