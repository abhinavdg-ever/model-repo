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


def test_a_junked_page_with_invoice_wording_goes_to_the_llm():
    """2026-12-21 (user: "Invoice related also can it be sent to LLM?")."""
    from modules.blank_junk import llm_cases

    text = "ChartRequest\nInvoice\nInvoice Date 01/01/2026\nAmount Due $0.00\nSubtotal $29.37\n"
    row = {"flag": "junk", "subtype": "Others", "confidence": 0.95, "reason": "R4b", "votes": {"stats": {}}}
    case = llm_cases.detect(row, text=text, layout=None, previous_row=None, previous_layout=None, next_row=None, headers=())
    assert case is not None and case.task == "bj_invoice"
    assert llm_cases.checked("bj_invoice", {"verdict": "invoice", "confidence": 0.95})["flag"] == "not_blank_junk"
    assert llm_cases.checked("bj_invoice", {"verdict": "not_invoice", "confidence": 0.95})["flag"] == "junk"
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
    assert llm_cases.detect(row, text=terms, layout=None, previous_row=None, previous_layout=None, next_row=None,
                            headers=()) is None
