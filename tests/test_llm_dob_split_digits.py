"""2026-12-30 (user: "DOB found but not sent back"): an LLM DOB counts when the OCR printed it broken up by spaces or
punctuation; a date one digit off or absent still does not (2026-12-15). Made-up dates."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "core-pipeline"))

from modules.llm_assist.cases import date_on_page  # noqa: E402


def test_printed_and_split_dates_count():
    for text in ("DOB: 05/14/1970", "DOB: 05/1 4/1970", "DOB: 05/14/ 1970", "DOB 5/14/70"):
        assert date_on_page("1970-05-14", text), text


def test_other_dates_and_numbers_do_not():
    for text in ("DOB: 05/14/1975", "DOB 03/11/1975", "MRN 123456789", ""):
        assert not date_on_page("1970-05-14", text), text


def test_no_llm_dob_keeps_finals_printed_dob():
    # 2026-12-30 (user: "It was extracted by algo but undone by llm").
    from modules.llm_assist.final_stage import printed_dob_kept

    res = {}
    assert printed_dob_kept(None, "1970-05-14", "Patient: A B DOB: 05/14/1970", res) == "1970-05-14" and res["dob_kept"]
    # The LLM's own DOB wins; Final's DOB not on the page is not kept (2026-12-15).
    assert printed_dob_kept("1970-05-13", "1970-05-14", "DOB: 05/14/1970", {}) == "1970-05-13"
    assert printed_dob_kept(None, "1970-05-14", "no date here", {}) is None
