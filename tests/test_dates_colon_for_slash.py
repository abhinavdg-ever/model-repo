"""2026-12-30 (user: a BIRTHDATE written 'MM/DD:YYYY' missed): the OCR's colon for a date's second slash. Made-up dates."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "core-pipeline"))

from modules.extraction.util.dates import find_dates  # noqa: E402


def _found(text, ocr=False):
    return [m.group(1) for m in find_dates(text, ocr=ocr)]


def test_a_colon_for_the_second_slash_is_read_as_the_date():
    for ocr in (False, True):
        assert _found("BIRTHDATE 06/03:1950", ocr) == ["06/03/1950"]
        assert _found("Date of Service 12/04:25 10:28", ocr) == ["12/04/25"]
        assert _found("DOB 1/2;1960", ocr) == ["1/2/1960"]


def test_times_ratios_and_readings_are_not_dates():
    for text in ("Time 10:28", "Ratio 1/2:30:45", "2025/12/04:25", "BP 120/80:60 HR", "12/04:2025:11"):
        assert _found(text) == [], text


def test_offsets_are_the_original_texts():
    text = "BIRTHDATE 06/03:1950 AGE"
    (match,) = find_dates(text)
    assert text[match.start(1):match.end(1)] == "06/03:1950"
