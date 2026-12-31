"""2026-12-31 (user: "for pages which have printed keywords at the bottom and only 1 member - send to llm without budget
cap and confirm"): a print stamp in the header / footer with one person among the contenders asks mem.print_stamp
(M9, always). Placeholder names and dates only."""
from __future__ import annotations

ROW = {"page_type": "Lab Report", "page_subtype": "Others", "member_name": "Jane Doe", "member_dob": "1950-01-02"}
FOOTER = "Doe Jane (MRN 0000) DOB: 01/02/1950 Lab Results\nbody line\nmore body\nPage 2 of 9\nSmith, John A Printed at 11/8/2025 10:41 AM\n0000"


def _reasons(text, blocks=None):
    from modules.llm_assist import final_stage

    return final_stage.scenario_reasons(1, ROW, blocks or {}, encounter_first=False, closes_document=False,
                                        page_text=text)


def test_a_footer_print_stamp_with_one_person_asks_the_member_llm():
    assert "mem.print_stamp" in _reasons(FOOTER).get("member", [])


def test_it_is_always_sent_and_read_from_the_image():
    from modules.llm_assist import final_stage, scenarios as sc

    s = sc.scenario("mem.print_stamp")
    assert s["cap"] == "always" and s["metric"] == "member" and sc.sendable(s)
    assert "mem.print_stamp" in final_stage.IMAGE_MEMBER_SCENARIOS


def test_not_when_two_people_already_go_or_no_stamp_at_the_edge():
    assert "mem.print_stamp" not in _reasons(FOOTER, {"member": ["M2"]}).get("member", [])
    middle = "header\n" * 6 + "the form was printed at the office on 1/2/2025\n" + "body\n" * 6
    assert "mem.print_stamp" not in str(_reasons(middle))
    assert "mem.print_stamp" not in str(_reasons("Print Name: ________\nbody\n"))


def test_stamp_spellings():
    from modules.llm_assist.final_stage import print_stamp_at_edge

    assert print_stamp_at_edge("Printed by: user\nbody")
    assert print_stamp_at_edge("body\nPrint Date: 01/02/2025")
    assert print_stamp_at_edge("body\nSmith, John Printed 1/2/2025 10:41")
    assert not print_stamp_at_edge("Please print clearly\nbody")
