"""2026-12-15 (user): a short page that runs on the previous page's last box -- one line of a Care Timeline
("Trauma Documentation End") or of Visit Diagnoses -- is Main, even when its words are all on the previous
page. Made-up text."""
from __future__ import annotations

import modules.blank_junk.stage as stage
from modules.blank_junk import method

BANNER = "Doe Jane (MRN 000) DOB: 01/01/1950 Encounter Date: 09/18/2025"
FOOTER = "Doe Jane (MRN 000) Printed by Clerk at 5/14/2026 8:32 AM"


def _verdict(previous: list[str], page: list[str]):
    texts = {19: "\n".join([BANNER, *previous, FOOTER]), 20: "\n".join([BANNER, *page, FOOTER]),
             21: "\n".join(["Other Clinic", "Progress Note", "History of present illness and exam today"])}
    inputs = {i: method.PageInputs(text="", pass_no=2) for i in texts}
    inputs[19].content_bottom = inputs[21].content_bottom = 0.9
    inputs[20].content_bottom, inputs[20].body_ink = 0.2, False
    engines = {i: {"docling": t} for i, t in texts.items()}
    return stage.short_verdict(20, texts=texts, inputs=inputs, around={20: (19, 21)}, headers={},
                               signed=set(), repeated=False, words=None, engine_texts=engines)


def test_one_care_timeline_line_carried_over_is_main():
    previous = ["Clinical Impressions", "Closed head injury", "Care Timeline", "1500 Arrived",
                "1515 Trauma Documentation Start", "2047 Discharged"]
    out = _verdict(previous, ["Trauma Documentation End"])
    assert out["code"] == method.CODE_MAIN and out["rule"] == "S7", out  # S1 is shown as S7 "carries the previous section"


def test_nothing_of_its_own_is_not_carried():
    previous = ["Care Timeline", "1500 Arrived", "2047 Discharged"]
    out = _verdict(previous, [])
    assert out["rule"] != "S7"


def test_a_boxed_visit_diagnoses_header_carries_its_list_on():
    """2026-12-20 (user: 52745472_45728400 page 7, one diagnosis under page 6's boxed "Visit Diagnoses" was junked):
    the box comes through as a table cell, which is no header to header_lines -- the carry-over still sees it."""
    previous = ["Speech therapy treatment today", "| Linked Episodes |", "| 5 episodes |", "| Orders Placed |", "| None |",
                "| Medication Changes |", "| None |", "| Visit Diagnoses |"]
    out = _verdict(previous, ["| ◆ Neurocognitive disorder |"])
    assert out["code"] == method.CODE_MAIN and out["rule"] == "S7", out
    assert "Visit diagnoses" in out["why"]


def test_a_section_far_above_the_bottom_does_not_carry():
    previous = ["| Visit Diagnoses |", "| Hypertension |", "Plan reviewed with the patient today in clinic",
                "Return visit in three months for follow up", "Patient education given on diet and exercise",
                "Electronically signed by Doctor at 09/18/2025"]
    out = _verdict(previous, ["Neurocognitive disorder"])
    assert out["rule"] != "S7" or "Visit diagnoses" not in out["why"], out


def test_a_plans_records_request_letter_is_found():
    """2026-12-20 (user: 52755688_48221217 page 3, a plan's "Request for Medical Records" letter not junked). Made up."""
    text = ("Request for Medical Records\nDear Provider,\nWe review member medical records to check the diagnoses.\n"
            "Please send the requested information by mail or fax.\nSincerely,\nRevenue Reconciliation")
    assert method.record_request_letter(text)
    assert method.record_request_letter("Dear Provider, thank you for the referral.\nAssessment: hypertension") is None


def test_a_signed_page_is_never_edge_blank():
    """2026-12-20 (user: a page with only "Electronically signed on ... by ..." at the top was blanked). Made up."""
    inputs = method.PageInputs(text="", pass_no=2)
    inputs.edge_lines = {"top": 1, "bottom": 1, "body_ink": False}
    assert method.edge_line_blank(inputs, "Page header\nPage 3 of 3")
    assert method.edge_line_blank(inputs, "Electronically signed on 7/28/2025 6:18 AM by Doctor\nPage 3 of 3") is None


def test_an_emr_document_cover_is_found():
    """2026-12-20 (user: 67993561_56071806 page 37, 67994107_56072389 page 34). Made up."""
    consents = ("Community Hospital\nPatient Name: Placeholder\nMRN: 000\nConsents\nDocument Type: Consent Forms\n"
                "Service Date/Time: 5/1/2025\nResult Status: Auth (Verified)\nDocument Subject: Conditions of Admission\n"
                "*** Clinical Documentation Content on Following Page ***\nPage 6 of 34")
    assert method.emr_document_cover(consents)
    assert method.emr_document_cover("Clinic\nPatient: Placeholder\nAdmit: 4/7/2026\nScanned Documents\nPage 1 of 10")
    note = "Progress Note\nAssessment: E11.9 diabetes\nDocument Type: Office Visit\nResult Status: Final"
    assert method.emr_document_cover(note) is None  # an ICD-10 code: clinical
    assert method.emr_document_cover("Office visit\n" + "history exam plan " * 60) is None


def test_an_emr_category_bar_with_nothing_below_is_a_cover():
    """2026-12-20 (user: "They have Consents, Graph, Notes or words like that as headers")."""
    for title in ("Consents", "Graph", "Notes", "Scanned Documents"):
        page = f"Clinic\nPatient: Placeholder\nAdmit: 4/7/2026\n{title}\nReport Request ID: 0\nPage 1 of 10"
        assert method.emr_document_cover(page), title
    short_note = "Clinic\nNotes\nPatient seen today for cough\nLungs clear\nPlan rest and fluids\nPage 1 of 1"
    assert method.emr_document_cover(short_note) is None  # the bar has the note under it
