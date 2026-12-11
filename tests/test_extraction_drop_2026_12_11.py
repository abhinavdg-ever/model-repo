"""The 2026-12-11 Extraction drop's rules, merged into our extraction package."""
from __future__ import annotations

import pandas as pd

from modules.extraction.member_id.extract import _AGE, _zip_code
from modules.extraction.page_no.extract import is_fax_counter, prefer_document_page
from modules.extraction.util.dates import find_dates, normalize_date
from modules.extraction.util.names import is_not_name


def test_ocr_dates_read_misread_months_and_a_dot_for_the_comma():
    assert [m.group(0) for m in find_dates("Seen Febrvary 23, 2026", ocr=True)] == ["February 23, 2026"]
    assert not find_dates("Seen Febrvary 23, 2026")
    assert [m.group(0) for m in find_dates("Encounter Date:July 13. 2025.", ocr=True)] == ["July 13. 2025"]
    assert normalize_date("July 13. 2025") == normalize_date("July 13, 2025")


def test_a_print_stamp_writes_the_year_first_and_a_clock_hour_is_no_year():
    assert [m.group(0) for m in find_dates("Printed 2025 June 09 11:42")] == ["2025 June 09"]
    assert not find_dates("June 09 11:42")


def test_our_spaced_slash_dates_stay():
    assert find_dates("DOS 05 / 20 / 2025")


def test_an_age_or_a_zip_code_is_not_a_member_id():
    assert _AGE.match("83Y")
    assert _zip_code("84604", "Provo, UT 84604")
    assert not _zip_code("84604", "Member 84604")


def test_a_fax_counter_gives_way_to_the_documents_own_page_label():
    assert is_fax_counter("Page: 12/45 From: Clinic Fax: 5551234567")
    assert not is_fax_counter("Page 2 of 3")
    log = pd.DataFrame(
        [
            {"record_id": "r", "file_name": "p1", "page_number": "1", "field": "page_no", "is_placeholder": "0",
             "value": "12", "sentence": "Page: 12/45 From: Clinic Fax: 5551234567",
             "model_selected": "1", "model_accepted": "1", "model_score": "0.9"},
            {"record_id": "r", "file_name": "p1", "page_number": "1", "field": "page_no", "is_placeholder": "0",
             "value": "2", "sentence": "Page 2 of 3", "model_selected": "0", "model_accepted": "1", "model_score": "0.6"},
        ]
    )
    out = prefer_document_page(log)
    assert list(out["model_selected"]) == ["0", "1"]


def test_a_garbled_long_listed_word_is_still_not_a_name():
    assert is_not_name("Transcription")
    assert is_not_name("Transcnplon")
