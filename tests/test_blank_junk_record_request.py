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
