"""2026-12-15 (user; a plan's "Urgent Request for RADV Medical Records" letter): a medical records request
letter is Junk / Record Request/Transmittal. Made-up text."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "core-pipeline"))

from modules.blank_junk import method  # noqa: E402

LETTER = ("Urgent Request for RADV Medical Records\nDear Physician or Office Administrator:\n"
          "We are still awaiting the required medical records from your office. We are following up regarding "
          "our previous request for medical records for the Risk Adjustment and Data Validation Audit.\n"
          "You may submit charts online through our portal, or fax the records to our secure line.\nSincerely,")


def test_a_records_request_letter_is_found():
    assert method.record_request_letter(LETTER)


def test_a_note_mentioning_records_once_is_not():
    assert method.record_request_letter("Assessment: will send records to cardiology. Plan: follow up.") is None
    assert method.record_request_letter(LETTER + "\nE11.9 Type 2 diabetes") is None


def test_the_vendor_word_is_junk_but_not_in_a_fax_header():
    """2026-12-15 (user: "word advantmed is a junk word")."""
    assert method.record_request_letter("Advantmed\nMember details for your reference") == "Advantmed"
    assert method.record_request_letter("From: Advantmed FAX  Fax: 000  Page 2 of 3\nProgress Note\nAssessment") is None


def test_a_note_not_downloaded_placeholder_is_found_even_signed():
    """2026-12-15 (user: "Note not downloaded in short page with electronic signature is also junk")."""
    assert method.note_not_here("Office Visit\nNote not downloaded\nElectronically signed by Placeholder MD")
    assert method.note_not_here("Lab results not available at time of visit. BP 120/80") is None


def test_an_invoice_for_the_records_is_the_invoice_not_the_request():
    """2026-12-21 (user: an MRO invoice for the records sent was junked as a request). Made-up text."""
    invoice = ("Invoice\nInvoice Date: 01/01/2026\nRecords Department\nMedical record review for risk adjustment\n"
               "We received your request for medical records and have sent the records.\n"
               "| Description | Amount |\n| Basic fee | $15.00 |\n| Total | $15.00 |\nBalance Due $15.00\n")
    assert method.record_request_letter(invoice)
    verdict = method.decide(method.PageInputs(text=invoice, pass_no=2, final1_text=invoice))
    assert verdict.code == method.CODE_MAIN and method.INVOICE_MARK in verdict.reason
    letter = method.decide(method.PageInputs(text=LETTER, pass_no=2))
    assert letter.code != method.CODE_MAIN and "request letter" in letter.reason


def test_a_junked_page_with_invoice_wording_is_not_a_blank_junk_question():
    """2026-12-21 (user: "No double check please!"): bj_invoice is off."""
    from modules.blank_junk import llm_cases

    text = "ChartRequest\nInvoice\nInvoice Date 01/01/2026\nAmount Due $0.00\nSubtotal $29.37\n"
    row = {"flag": "junk", "subtype": "Others", "confidence": 0.95, "reason": "R4b", "votes": {"stats": {}}}
    case = llm_cases.detect(row, text=text, layout=None, previous_row=None, previous_layout=None, next_row=None, headers=())
    assert case is None or case.task != "bj_invoice"
    assert llm_cases.checked("bj_invoice", {"verdict": "invoice", "confidence": 0.95})["flag"] == "not_blank_junk"
    assert llm_cases.checked("bj_invoice", {"verdict": "invoice", "confidence": 0.95})["invoice"] is True
    junk = llm_cases.checked("bj_invoice", {"verdict": "junk", "junk_subtype": "Instructions", "confidence": 0.95})
    assert junk["flag"] == "junk" and junk["junk_subtype"] == "Instructions" and junk["invoice"] is False
    assert llm_cases.checked("bj_invoice", {"verdict": "main", "confidence": 0.95})["flag"] == "not_blank_junk"
    # 2026-12-21 (user: "For page classification it should be the check"): a kept page and an O2 page are not blank /
    # junk questions -- they go to the page type LLM (T3).
    kept = {"flag": "not_blank_junk", "subtype": None, "confidence": 0.9, "reason": "model", "votes": {"stats": {}}}
    assert llm_cases.detect(kept, text=text, layout=None, previous_row=None, previous_layout=None, next_row=None,
                            headers=()) is None
    marked = {**kept, "votes": {"rule": "O2", "stats": {}}}
    assert llm_cases.detect(marked, text="", layout=None, previous_row=None, previous_layout=None, next_row=None,
                            headers=()) is None
    assert method.invoice_signs("Progress Note\nAssessment: copay collected today.") is None


def test_there_is_no_junk_invoice_and_a_terms_page_is_not_asked():
    """2026-12-21 (user: a VitalChart "Payment Terms and Conditions" page; "make them either Junk with category or
    Main"). Made-up text."""
    from modules.blank_junk import llm_cases
    from modules.blank_junk.stage import SUBTYPE_DB

    assert SUBTYPE_DB["invoice"] == "Others" and "Invoice" not in llm_cases.SUBTYPES
    terms = ("IMPORTANT NOTICE!\nPayment Terms and Conditions\nPayment is expected upon receipt of this invoice.\n"
             "Please remit to the address listed above. Amount due within 30 days. A $25 Cancellation Fee applies.\n"
             "Invoice Date: see above\n")
    row = {"flag": "junk", "subtype": "Others", "confidence": 0.95, "reason": "model", "votes": {"stats": {}}}
    # 2026-12-23 (user: "any potential invoice keyword(s) can be checked for invoice"): a junked page with invoice
    # wording goes to the LLM's invoice question; one without stays unasked.
    case = llm_cases.detect(row, text=terms, layout=None, previous_row=None, previous_layout=None, next_row=None,
                            headers=())
    assert case is not None and case.values.get("junk_invoice")
    assert llm_cases.detect(row, text="IMPORTANT NOTICE!\nPlease read the terms below.\n", layout=None,
                            previous_row=None, previous_layout=None, next_row=None, headers=()) is None


def test_only_blank_junk_makes_a_page_invoice():
    """2026-12-21 (user: "main can't make a page Invoice. It can do Billing and Invoices but not Invoice")."""
    from apps.worker.stages._support import not_invoice
    from modules.imaging_final.stage import carry_short_pages

    assert not_invoice("Invoice", "Invoice Page") == ("Administrative", "Billing & Invoices")
    assert not_invoice("Progress Note", "Summary") == ("Progress Note", "Summary")
    rows = {1: {"page_type": "Invoice", "page_subtype": "Invoice Page", "codability": "Non-Codable", "document_seq": 1},
            2: {"page_type": "Others", "page_subtype": "Others", "codability": "Non-Codable", "document_seq": 1}}
    pages = [{"id": 1, "page_name": "1.png", "page_number": 1}, {"id": 2, "page_name": "2.png", "page_number": 2}]
    # 2026-12-21 (user: "Invoice pages have no continue logic"): nothing is carried from an Invoice page.
    assert carry_short_pages(rows, pages, {"2.png"}, {}) == 0 and rows[2]["page_type"] == "Others"


def test_invoice_pages_and_invoice_wording_go_to_the_page_type_llm():
    """2026-12-21 (user: "For page classification it should be the check ... if we get invoice related keywords or
    where the final type is invoice"; "It can make a page junk also!")."""
    from modules.llm_assist import final_stage
    from modules.llm_assist.page_type_stage import INVOICE_LEAF, invoice_note
    from modules.page_classify.stage import invoice_flag

    assert invoice_flag({"page_type": "Invoice", "confidence": 0.3}, False)[0]["code"] == "T3"
    assert invoice_flag({"page_type": "Progress Note", "confidence": 0.9}, False) == []
    assert invoice_note([{"code": "T3", "invoice_typed": True}]).startswith("the rules typed") and INVOICE_LEAF in invoice_note(
        [{"code": "T3"}])
    assert invoice_note([{"code": "T1"}]) == "none"
    groups = ({}, {}, {})
    values, entry = final_stage.page_type_change(1, {"page_type": "Invoice"}, {"page_type": "Others", "junk": "Others",
                                                 "invoice_check": True}, "not_blank_junk", {}, groups)
    assert values["blank_junk_flag"] == "junk" and values["page_type"] == "Others" and entry["junk"] == "Others"
    values, _ = final_stage.page_type_change(1, {"page_type": "Invoice"}, {"page_type": "Lab Report",
                                             "page_subtype": "Diagnostic Study", "invoice_check": True}, "not_blank_junk", {}, groups)
    assert values["page_type"] == "Lab Report" and "blank_junk_flag" not in values


def test_a_page_junked_as_an_invoice_goes_to_the_junk_question():
    """2026-12-21 (user: "a page junked by Junk - subtype invoice ... pass to Blank Junk LLM for check for junk")."""
    from modules.blank_junk import llm_cases
    from modules.blank_junk.classify import CODE_INVOICE

    row = {"flag": "junk", "subtype": "Others", "code": CODE_INVOICE, "confidence": 0.9, "reason": "model",
           "votes": {"stats": {}}}
    case = llm_cases.detect(row, text="Patient demographics", layout=None, previous_row=None, previous_layout=None,
                            next_row=None, headers=())
    assert case is not None and case.task == "bj_low_confidence" and case.values["junk_invoice"] is True


def test_a_one_page_encounter_retyped_to_a_non_visit_page_loses_its_encounter_type():
    """2026-12-21 (user: "encounter not changing"): Discharge Summary -> Consent: no encounter type."""
    from modules.llm_assist import final_stage

    groups = ({1: 1}, {1: {"Discharge Summary"}}, {1: ["Discharge Summary"]})
    cont = {7: {"document_seq": 1, "position": "single"}}
    row = {"page_type": "Discharge Summary", "encounter_type": "inpatient"}
    pt = {"page_type": "Consent and Authorization", "page_subtype": "HIPAA Notice & Consent"}
    values, _ = final_stage.page_type_change(7, row, pt, "not_blank_junk", cont, groups)
    assert values["page_type"] == "Consent and Authorization" and values["encounter_type"] is None
    values, _ = final_stage.page_type_change(7, row, {"page_type": "Progress Note", "page_subtype": "Summary"},
                                             "not_blank_junk", cont, groups)
    assert "encounter_type" not in values
