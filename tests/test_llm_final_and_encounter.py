"""Overhaul phase 4 (2026-12-12, user; doc stages 8-9): llm_final -- one call per page in doubt holding the
held cart and the final checks, at most 50% of the chart's pages (DOS pages always) -- and llm_encounter,
one text call per chart for page types that break their encounter."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "core-pipeline"))

from modules.llm_assist import encounter_stage, final_stage  # noqa: E402

PN = "Progress Note"


def final(**kw):
    row = {"page_type": PN, "page_subtype": "Assessment and Plan", "codability": "Codable", "signature_present": False,
           "dos_from": "2024-03-14", "dos_to": "2024-03-14", "confidences": {"dos": 0.9, "provider": 0.8, "member": 0.9}}
    row.update(kw)
    return row


def test_the_stages_run_last_in_order():
    from apps.worker import runner

    names = [s[0] for s in runner.STAGE_CHAIN]
    assert names[-4:] == ["imaging_final", "llm_final", "llm_encounter", "member_decision"]  # sequencing before continuity (2026-12-19)


def test_questions_signature_dos_member():
    cont = {1: {"document_seq": 1, "pn_section": "note"}, 2: {"document_seq": 1, "pn_section": "note", "is_note_end": True}}
    # Signed mid-note (page 1 is not the note end, page 2 is still Note).
    q = final_stage.questions(1, final(signature_present=True), cont, [1, 2], {}, {"date_of_service_from": "2024-03-14"})
    assert q == {"signature": ["signature mid-note"]}
    # The note end unsigned; Final DOS differs from Extracted; a member flag in the cart.
    q = final_stage.questions(2, final(), cont, [1, 2], {"member": [{"code": "M1"}]}, {"date_of_service_from": "2024-03-01"})
    assert q["signature"] == ["last page of the note unsigned"]
    assert q["dos"] == ["Final differs from Extracted"] and q["member"] == ["M1"]
    # A signature on a Non-Codable page.
    q = final_stage.questions(3, final(signature_present=True, codability="Non-Codable"), {}, [3], {}, None)
    assert q == {"signature": ["signature on a non-codable page"]}
    # Nothing in doubt: no call.
    assert final_stage.questions(4, final(), {}, [4], {}, {"date_of_service_from": "2024-03-14"}) == {}


def test_member_match_needs_the_name_and_one_person():
    member = {"provided_name": "Jane Smith", "provided_dob": "1950-01-02"}
    text = "Patient: Jane Smith\nDOB: 01/02/1950\nJohn Doe"
    ok = final_stage.check_member({"names": [{"value": "Jane Smith"}], "dobs": [{"value": "1950-01-02"}],
                                   "matches_member": True, "confidence": 0.95}, final(), member, text)
    assert ok["match"] is True and ok["confidence"] == 0.9  # min(0.90 + 0.25, 0.95, 0.90) (2026-12-14)
    two = final_stage.check_member({"names": [{"value": "Jane Smith"}, {"value": "John Doe"}],
                                    "dobs": [{"value": "1950-01-02"}], "matches_member": True}, final(), member, text)
    assert two["match"] is False and two["two_people"]
    # 2026-12-13 (user): a page naming the member with no DOB on it matches on the name; a DOB printed
    # must be the member's.
    no_dob = final_stage.check_member({"names": [{"value": "Jane Smith"}], "dobs": [], "matches_member": True},
                                      final(), member, text)
    assert no_dob["match"] is True
    wrong_dob = final_stage.check_member({"names": [{"value": "Jane Smith"}], "dobs": [{"value": "1960-01-01"}],
                                          "matches_member": True}, final(), member, text + "\n01/01/1960")
    # 2026-12-13 (user: "doesn't matter DOB or ID"): the match is the name's alone.
    assert wrong_dob["match"] is True and wrong_dob["dob"] == "1960-01-01"


def test_a_signature_on_a_non_codable_page_is_no():
    text = "Lab report\nElectronically signed by Dr A Jones MD"
    got = final_stage.check_signature({"signed": "yes", "provider_name": "A Jones", "confidence": 0.9},
                                      final(signature_present=True, codability="Non-Codable", provider_name="A Jones"), text)
    assert got["signed"] is False and got["method"] == "non_codable"


def test_encounter_parts_split_at_encounter_boundaries():
    encounters = [[1] * 200, [2] * 150, [3] * 40, [4] * 400]
    packed = encounter_stage.parts(encounters, 300)
    assert [sum(map(len, p)) for p in packed] == [200, 190, 400]


def test_encounter_changes_stay_in_the_family_and_the_taxonomy():
    finals = {10: final(page_type="Lab Report (Lab Result)", page_subtype="Hematology Report"), 11: final()}
    fam = {10: "Progress Note", 11: "Progress Note"}
    kept, refused = encounter_stage.check(
        [{"page": 5, "to": "Progress Note > Lab and Imaging Results", "reason": "a lab table inside the note"},
         {"page": 6, "to": "Operative Note > Others"},
         {"page": 6, "to": "Made Up"},
         {"page": 99, "to": "Progress Note > Vitals"}],
        {5: 10, 6: 11}, finals, fam)
    assert kept[10]["to"] == "Progress Note > Lab and Imaging Results"
    assert {r["why"] for r in refused} >= {"not a leaf of the taxonomy", "not a page of the list"}
    assert 11 not in kept


def test_member_legal_name_placeholder_and_manifest_spelling():
    """2026-12-14 (user; 52745170_48221115 page 9): a legal name is the same patient; a placeholder names
    nobody; the member's name is shown as the manifest has it."""
    member = {"provided_name": "Jane Smith", "provided_dob": "1950-01-02"}
    text = "Smith Jane (Legal name: Mary Roe) | (Id #1, dob: 01/02/1950)"
    alias = final_stage.check_member({"names": [{"value": "Smith Jane"}, {"value": "Mary Roe"}],
                                      "matches_member": False}, final(), member, text)
    assert alias["match"] is True and alias["name"] == "Jane Smith" and not alias["other_names"]
    bare = final_stage.check_member({"names": [{"value": "Smith Jane"}], "matches_member": False}, final(),
                                    member, text)
    assert bare["match"] is True


def test_the_member_named_twice_is_one_person():
    """2026-12-14 (user; 52750469_47615993 page 2): "Anderson Stephen" in the header and the footer."""
    member = {"provided_name": "Stephen Anderson", "provided_dob": "1947-01-26"}
    text = "Orthopedic Progress Note\nAnderson Stephen 1- 1285711\nHistory\nDeceased Anderson Stephen Result type"
    got = final_stage.check_member({"names": [{"value": "Anderson Stephen"}, {"value": "Anderson Stephen"}],
                                    "matches_member": True}, final(), member, text)
    assert got["match"] is True and got["names"] == 1 and got["name"] == "Stephen Anderson"


def test_another_person_is_shown_first_name_first():
    """2026-12-14 (user; 52750469_47615993 page 7): "Stephen R Hart rather than Hart, Stephen D"."""
    from modules.llm_assist import cases
    assert cases.first_last("Hart, Stephen R") == "Stephen R Hart"
    assert cases.first_last("Hart Stephen R") == "Stephen R Hart"
    assert cases.first_last("Hart Stephen", "Ordered by: Hart, Stephen MD") == "Stephen Hart"
    assert cases.first_last("Stephen R Hart") == "Stephen R Hart"
    assert cases.first_last("Mary Ann Smith") == "Mary Ann Smith"
    member = {"provided_name": "Stephen Anderson"}
    text = "Anderson Stephen 1- 1285711\nPatient: Hart, Stephen R"
    got = final_stage.check_member({"names": [{"value": "Anderson Stephen"}, {"value": "Hart, Stephen R"}]},
                                   final(), member, text)
    assert got["other_names"] == ["Stephen R Hart"] and got["match"] is False


def test_member_llm_takes_full_names_only_and_raises_at_most_25():
    """2026-12-14 (user; 70088443_56513704 page 2: "Tracy has completed", 90% on a Not Found)."""
    from modules import confidence as conf
    from modules.llm_assist import cases
    from modules.member.stage import is_full_name
    assert cases.full_name_on_page("Tracy", "Tracy has completed the program") == "Tracy"
    assert cases.full_name_on_page("King", "King Robert B - 1076160") == "King Robert B"
    assert is_full_name("Tracy Jones") and is_full_name("Hart Stephen R")
    assert not is_full_name("Tracy") and not is_full_name("J Smith")
    member = {"provided_name": "Tracy Jones"}
    got = final_stage.check_member({"names": [{"value": "Tracy"}], "matches_member": False, "confidence": 0.9},
                                   final(), member, "Tracy has completed the program")
    assert got["names"] == 0 and got["match"] is False and got["other_names"] == []
    assert conf.after_llm(None, 0.9) <= 0.30 and conf.after_llm(0.5, 0.9) == 0.75


def test_a_medication_instruction_is_not_a_name():
    """2026-12-14 (user; 70088443_56513704: the LLM gave "MOUTH EVERY DAY")."""
    from modules.member.stage import is_full_name
    assert not is_full_name("MOUTH EVERY DAY") and is_full_name("Tracy Jones")
    member = {"provided_name": "Tracy Jones"}
    got = final_stage.check_member({"names": [{"value": "MOUTH EVERY DAY"}], "matches_member": False},
                                   final(), member, "TAKE 1 TABLET BY MOUTH EVERY DAY FOR MOOD")
    assert got["names"] == 0 and got["other_names"] == []


def test_a_suffix_name_inside_the_members_and_a_place_are_not_another_patient():
    """2026-12-14 (user; 70097908_56517826: "Barbara Sr contained so should be 1 name.. and post falls")."""
    from modules.member.engine import names_conflict
    from modules.member.stage import is_person_name, with_contenders
    assert not names_conflict("Jane Sr.", "Jane Doe") and names_conflict("Mary Roe", "Jane Doe")
    assert not is_person_name("Post Falls") and is_person_name("Jane Park")
    assert with_contenders(["Jane Sr.", "Post Falls", "Mary Roe"], None, None, "Jane Doe", None, None) == ["Mary Roe"]


def test_handwritten_name_looks_like_the_manifest():
    """2027-01-02 (user: "atleast the algo can say whether it looks like the name in manifest or not")."""
    member = {"provided_name": "Jane Smith", "provided_dob": "1950-01-02"}
    ask = lambda names, looks: final_stage.check_member(  # noqa: E731
        {"names": names, "dobs": [], "looks_like_member": looks, "confidence": 0.6}, final(), member, "",
        read_from_image=True)
    yes = ask(["J?n? Sm?th"], "yes")
    assert yes["match"] is True and yes["name"] == "Jane Smith"
    unreadable = ask(["D??? R?y"], "unreadable")
    assert unreadable["names"] == 0  # Not Found, not No
    no = ask([], "no")
    assert no["match"] is False and no["names"] == 1 and no["name"] == "Illegible" and no["illegible_dob"]
    partly = ask(["D??? R?y"], "no")  # read only in part, not the member: Illegible (No)
    assert partly["match"] is False and partly["name"] == "Illegible"
    other = ask(["Paul Roe"], "no")
    assert other["match"] is False


def test_an_llm_member_answer_sets_final_llm_member_confidence():
    """2027-01-02 (user: LLM 30%, Final (LLM) Not Found, confidence stayed 90%)."""
    got = final_stage.answered_confidences({"member": {"method": "llm", "confidence": 0.3},
                                            "dos": {"method": "rejected", "confidence": 0.9}})
    assert got == {"member_name": 0.3, "member_dob": 0.3, "member_llm": 0.3}


def test_chart_confidence_reads_the_member_llm_confidence():
    from app.services.accuracy_scoring import confidence as c

    page = {"finalConfidences": {"member_llm": 0.3, "dos": 0.9}, "memberName": None, "memberDob": None}
    assert c._field_value(page, "member", True, None) == 0.3


def test_a_handwritten_page_loses_ten_points_on_every_confidence():
    """2027-01-02 (user: "Handwritten pages - confidence can never be above 90% for any metric"; "penalize by 10pp")."""
    from modules.confidence import penalise_handwritten

    row = {"printed_or_handwritten": "Handwritten", "confidences": {"dos": 1.0, "page_type": 0.6, "x": None},
           "readability_confidence": 0.95, "provider_confidence": None}
    penalise_handwritten(row)
    assert row["confidences"] == {"dos": 0.9, "page_type": 0.5, "x": None} and row["readability_confidence"] == 0.85
    printed = {"printed_or_handwritten": "Mixed", "confidences": {"dos": 1.0}}
    penalise_handwritten(printed)
    assert printed["confidences"] == {"dos": 1.0}


def test_a_print_stamp_name_always_counts():
    """2027-01-02 (user: a footer patient "should come even from footer")."""
    member = {"provided_name": "Jane Smith", "provided_dob": "1950-01-02"}
    text = "Patient: Smith Jane DOB 01/02/1950\nRoe, Paul C Printed at 11/6/2025 10:41 AM"
    # Asked low_name first and print_stamp second: the stamp's name joins the first answer.
    joined = final_stage.stamp_joined({"names": ["Jane Smith"], "dobs": []}, ["mem.print_stamp"],
                                      {"mem.print_stamp": {"json": {"stamp_name": "Roe, Paul C"}}})
    assert joined["stamp_name"] == "Roe, Paul C"
    res = final_stage.check_member({**joined, "confidence": 0.9}, final(), member, text, print_stamp=True)
    assert res["match"] is False and res["names"] == 2
    # The stamp naming the member: still Yes.
    same = final_stage.check_member({"names": ["Jane Smith"], "dobs": [], "stamp_name": "Smith, Jane",
                                     "confidence": 0.9}, final(), member, text.replace("Roe, Paul C", "Smith, Jane"),
                                    print_stamp=True)
    assert same["match"] is True


def test_member_llm_confidence_guardrails():
    """2027-01-02 (user: "LLM confidence - have like guardrails")."""
    full = {"member_name": "Jane Smith", "member_dob": "1950-01-02"}
    got = final_stage.answered_confidences({"member": {"method": "llm", "confidence": 0.9, "agrees": True}}, full)
    assert got["member_llm"] == 0.9
    partial = final_stage.answered_confidences({"member": {"method": "llm", "confidence": 0.9}},
                                               {"member_name": "Jane Smith", "member_dob": None})
    assert partial["member_llm"] == 0.79
    differs = final_stage.answered_confidences({"member": {"method": "llm", "confidence": 0.9, "agrees": False}}, full)
    assert differs["member_llm"] == 0.75


def test_member_confidence_with_one_field_not_found_is_capped():
    from app.services.accuracy_scoring import confidence as c

    page = {"finalConfidences": {"member_name": 0.99, "dos": 0.9}, "memberName": "Jane Smith", "memberDob": None}
    assert c._field_value(page, "member", True, None) == 0.79


def test_llm_page_type_never_retypes_an_invoice_or_billing_page():
    """2027-01-02 (user: "A Bill or anything ... shouldn't be undone")."""
    groups = ({1: 2}, {1: {"Clinical Summary"}}, {1: ["Clinical Summary", "Clinical Summary"]})
    cont = {10: {"document_seq": 1}}
    answer = {"method": "llm", "page_type": "Clinical Summary", "page_subtype": "Summary", "confidence": 0.9}
    for row in ({"page_type": "Invoice", "page_subtype": "Invoice Page"},
                {"page_type": "Administrative", "page_subtype": "Billing & Invoices"},
                {"page_type": "Administrative", "page_subtype": "Superbill"}):
        values, entry = final_stage.page_type_change(10, row, answer, "not_blank_junk", cont, groups)
        assert values == {} and entry["method"] == "rejected"
    assert not final_stage.is_billing_page({"page_type": "Administrative", "page_subtype": "Appointment Record"})
