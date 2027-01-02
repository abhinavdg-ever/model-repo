"""2027-01-02 (user: a lab banner's 'DOB: MM DD YY' not read, not even by the LLM): labelled spaced dates and
two-digit years never in the future, in the Extraction drop's date reader. Made-up values."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "core-pipeline"))

from modules.extraction.util.dates import canonical_date, find_dates  # noqa: E402
from modules.llm_assist import cases  # noqa: E402

BANNER = "ACCT#: X0000 DOB: 03 14 58 AGE SEX:66 F REG: 07 02 25\nCollection Date: 07 02 25 Received Date: 07 03 25"


def _found(text, ocr=False):
    return [m.group(1) for m in find_dates(text, ocr=ocr)]


def test_a_labelled_spaced_date_is_read_with_offsets_kept():
    for ocr in (False, True):
        assert _found(BANNER, ocr) == ["03/14/58", "07/02/25", "07/02/25", "07/03/25"]
    match = find_dates(BANNER)[0]
    assert BANNER[match.start(1):match.end(1)] == "03 14 58"


def test_bare_number_runs_are_no_date():
    assert _found("LOC: 12 34 56 and 3 4 5 apples; room 4 12 2024 5") == []
    assert _found("Total 3 14 58") == []
    assert _found("DOB: 13 14 58") == []  # no month 13


def test_two_digit_years_are_never_in_the_future():
    assert canonical_date("03/14/58") == "1958-03-14"
    assert canonical_date("03 14 58") == "1958-03-14"
    assert canonical_date("01/05/26") == "2026-01-05"
    assert cases.iso("03/14/58") == "1958-03-14"
    assert cases.date_on_page("1958-03-14", BANNER)


# A footer strip 'Last, First M (MM/DD/YYYY) Page 2/7': the person model splits the comma form into two weak spans, so
# a name is also tried in speaking order. A stand-in model that reads only 'First Last' names.
def _speaking_order_model(text, labels, *a, **k):
    import re

    found = re.fullmatch(r"(Paul|Jane)(?: [A-Z])? ([A-Z][a-z]+)", text.strip())  # first names it knows
    return [{"text": text.strip(), "label": "person", "score": 0.9, "start": 0, "end": len(text.strip())}] if found else []


def test_a_last_first_name_reads_as_a_person(monkeypatch):
    from modules.extraction.member_name import extract as names

    monkeypatch.setattr(names, "predict", _speaking_order_model)
    assert names._reads_as_person("Roe, Paul C") and names._reads_as_person("Paul Roe")
    assert not names._reads_as_person("Eye, Care") and not names._reads_as_person("Collected, By")


def test_a_last_first_name_beside_a_date_marks_it_a_birth_date(monkeypatch):
    from modules.extraction.member_dob import extract as dob

    monkeypatch.setattr(dob, "predict", _speaking_order_model)
    assert dob._last_first_touches("Roe, Paul C (", at_end=True)
    assert dob._last_first_touches(") Roe, Paul", at_end=False)
    assert not dob._last_first_touches("Roe, Paul C seen today (", at_end=True)


def test_loc_is_never_part_of_a_name():
    from modules.extraction.util.names import not_name_words

    assert "loc" in not_name_words()
