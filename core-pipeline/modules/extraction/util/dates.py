"""Shared date finders for DOB, DOS and electronic-signature extraction.

Supports numeric dates (also with spaced slashes, '05 / 20 / 2025'), dates that mix
numbers with short/full month names, and date ranges ("05/10/2024 - 05/10/2024", "1/4/2024 to 1/6/2024").
"""

from __future__ import annotations

import re
from datetime import date, datetime

_CLEAN = re.compile(r"\s+")

_MONTH = (
    r"(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|"
    r"Jul(?:y)?|Aug(?:ust)?|Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)"
)

_DATE_BODY = (
    r"\d{4}-\d{2}-\d{2}(?:[T ]\d{2}:\d{2}:\d{2}(?:\.\d+)?Z?)?"
    r"|"
    r"\d{1,2}[/-]\d{1,2}[/-]\d{2,4}"
    r"|"
    # A printed form's spaced slashes: '05 / 20 / 2025'. Only around '/': ' - ' is a range.
    r"\d{1,2} ?/ ?\d{1,2} ?/ ?\d{2,4}"
    r"|"
    # Dots for slashes, four-digit year only ('Date of Service 1.10.2025'; 2026-12-31, user): a version
    # number or a decimal ('10.2.3', '1.10.25') is no date, nor a longer dotted run ('1.1.10.2025').
    r"(?<![\d.])\d{1,2}\.\d{1,2}\.(?:19|20)\d{2}(?!\.\d)"
    r"|"
    # OCR form seen in dob.csv: 26.Nov.1953 / 28.Feb.2024
    rf"\d{{1,2}}\.{_MONTH}\.\d{{2,4}}"
    r"|"
    # Year first, as a print stamp writes it: '2025 June 09 11:42', '2026 Mar 05 16:03'.
    rf"(?:19|20)\d{{2}}\s+{_MONTH}\.?\s+\d{{1,2}}(?!\d|:\d)"
    r"|"
    # A two-digit 'year' that is a clock's hour is no year: 'June 09 11:42'.
    rf"{_MONTH}\.?\s+\d{{1,2}}(?:st|nd|rd|th)?,?\s+(?:\d{{4}}|\d{{2}}(?!:\d))"
    r"|"
    rf"\d{{1,2}}(?:st|nd|rd|th)?\s+{_MONTH}\.?,?\s+\d{{2,4}}"
    r"|"
    rf"\d{{1,2}}[/-]{_MONTH}[/-]\d{{2,4}}"
    r"|"
    rf"{_MONTH}[/-]\d{{1,2}}[/-]\d{{2,4}}"
)

# A date ends at a word boundary, where OCR glued the next label onto its last digit
# ('DOB: 01/02/1970Encounter Date: 11/14/2024'), or where a four-digit year runs into a clock
# time ('01/13/202514:30'). Any other digit after it still blocks ('01/02/19701').
_END = r"(?:\b|(?<=\d)(?=[A-Za-z])|(?<=\d{4})(?=\d{1,2}:\d{2}))"

# OCR reads the comma after the day as a dot, with a space before the four-digit year ('Encounter
# Date:July 13. 2025.'). Only for readers that ask for OCR tolerance (find_dates(ocr=True)).
_OCR_BODY = _DATE_BODY + rf"|{_MONTH}\.?\s+\d{{1,2}}\.\s+\d{{4}}"

# Capture group 1 is always the full date text.
_DATE = re.compile(rf"\b({_DATE_BODY}){_END}", flags=re.IGNORECASE)
_DATE_OCR = re.compile(rf"\b({_OCR_BODY}){_END}", flags=re.IGNORECASE)

# Groups 1 and 2 are the two ends of the range.
_RANGE = re.compile(
    rf"\b({_DATE_BODY})\s*(?:-|–|—|to|thru|through)\s*({_DATE_BODY}){_END}",
    flags=re.IGNORECASE,
)
_RANGE_OCR = re.compile(
    rf"\b({_OCR_BODY})\s*(?:-|–|—|to|thru|through)\s*({_OCR_BODY}){_END}",
    flags=re.IGNORECASE,
)

_YEAR_TAIL = re.compile(r"(\d{2,4})\s*$")
_ISO_YEAR = re.compile(r"^(\d{4})-")
_YEAR_FIRST = re.compile(r"^((?:19|20)\d{2})\s+[A-Za-z]")


_FULL_MONTHS = (
    "january", "february", "march", "april", "may", "june", "july", "august", "september",
    "october", "november", "december",
)
# A long month name OCR misread by a letter or two ('Febrvary', 'fanuary', 'Sabruary'), right
# before a day number. Only names of 6+ letters: shorter words are too easily another word.
_MISREAD_MONTH = re.compile(r"(?<![A-Za-z])([A-Za-z]{6,9})(?=\.?\s+\d)")


def _month_for(word: str) -> str | None:
    lower = word.casefold()
    if lower in _FULL_MONTHS:
        return None
    for month in _FULL_MONTHS:
        if len(month) != len(lower) or len(month) < 6:
            continue
        misses = sum(a != b for a, b in zip(lower, month))
        if misses <= (1 if len(month) <= 7 else 2) and lower[-2:] == month[-2:]:
            return month
    return None


# A short month misread in its last letter where the date is printed month/day/year with slashes
# or dashes ('Dea/08/2023', 'Deo/07/2023' for Dec, as dot-matrix print reads). Only months whose
# first two letters are theirs alone: 'Ma' (Mar / May) and 'Ju' (Jun / Jul) stay as printed.
_MISREAD_SHORT_MONTH = re.compile(r"(?<![A-Za-z])([A-Za-z]{3})(?=[/-]\d{1,2}[/-]\d{2,4}(?!\d))")
_SHORT_MONTHS = {"ja": "Jan", "fe": "Feb", "ap": "Apr", "au": "Aug", "se": "Sep", "oc": "Oct", "no": "Nov", "de": "Dec"}
_MONTH_ABBREVIATIONS = frozenset(
    {"jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"}
)


def _short_month_for(word: str) -> str | None:
    lower = word.casefold()
    if lower in _MONTH_ABBREVIATIONS:
        return None
    return _SHORT_MONTHS.get(lower[:2])


def repair_months(text: str) -> str:
    """The text with OCR-misread month names spelled right: long names ('Febrvary') and short ones
    in a slashed date ('Dea/08/2023'). Letter for letter, so every match found in the result has
    the same offsets in the original text."""

    def fix(match: re.Match[str]) -> str:
        word = match.group(1)
        month = _month_for(word)
        return word if month is None else month.capitalize()

    def fix_short(match: re.Match[str]) -> str:
        word = match.group(1)
        month = _short_month_for(word)
        return word if month is None else month

    return _MISREAD_SHORT_MONTH.sub(fix_short, _MISREAD_MONTH.sub(fix, text or ""))


# 2026-12-30 (user; a BIRTHDATE and a Date of Service read as 'MM/DD:YYYY' and 'MM/DD:YY hh:mm'): the OCR reads a date's second slash as a
# colon or semicolon. A slash, then digits, then a colon is never a time, so 'MM/DD:YYYY' / 'MM/DD:YY' is the date.
_COLON_FOR_SLASH = re.compile(r"(?<![\d/:])(\d{1,2}/\d{1,2})[:;](?=(?:19|20)\d{2}(?![\d:])|\d{2}(?![\d:]))")


# 2027-01-02 (user: a lab banner's 'DOB: MM DD YY' not read, not even by the LLM): a date printed with spaces for
# slashes ('MM DD YY' / 'MM DD YYYY'). Only right after a date label (DOB, birth, any '... Date', DOS, REG, admit /
# discharge, collected / received / reported): bare runs of numbers are no date. Month 1-12, day 1-31.
_SPACED_DATE = re.compile(
    r"(?i)(\b(?:d\.?o\.?b\.?|birth\w*|date(?:\s+of\s+\w+)?|dos|reg|admit\w*|disch\w*|collected|received|reported)"
    r"\s*[:#]?\s*)(0?[1-9]|1[0-2]) (0?[1-9]|[12]\d|3[01]) (\d{4}|\d{2})(?![\d:])(?! \d)"
)


def repair_slashes(text: str) -> str:
    """The text with a date's colon-for-slash put right and a labelled spaced date given its slashes, one character
    for one (offsets unchanged)."""
    text = _COLON_FOR_SLASH.sub(r"\1/", text or "")
    return _SPACED_DATE.sub(r"\1\2/\3/\4", text)


def find_dates(text: str, ocr: bool = False) -> list[re.Match[str]]:
    """Dates in text. ocr=True also reads OCR-misread long month names ('Febrvary 23, 2026') and a
    dot for the comma after the day ('July 13. 2025'); offsets are those of the original text. Both read
    'MM/DD:YYYY' (a colon for the second slash) as the date."""
    if ocr:
        return list(_DATE_OCR.finditer(repair_months(repair_slashes(text))))
    return list(_DATE.finditer(repair_slashes(text)))


def find_date_ranges(text: str, ocr: bool = False) -> list[re.Match[str]]:
    if ocr:
        return list(_RANGE_OCR.finditer(repair_months(repair_slashes(text))))
    return list(_RANGE.finditer(repair_slashes(text)))


def normalize_date(raw: str) -> str:
    text = _CLEAN.sub(" ", (raw or "").strip()).rstrip(".,;")
    # '05 / 20 / 2025' -> '05/20/2025'
    text = re.sub(r"(?<=\d) ?/ ?(?=\d)", "/", text)
    # '01 02 60' given alone as a date (an LLM's copy of a spaced print, 2027-01-02) -> '01/02/60'
    text = re.sub(r"^(\d{1,2}) (\d{1,2}) (\d{2}|\d{4})$", r"\1/\2/\3", text)
    if not text:
        return ""
    # '1.10.2025' (dots for slashes) -> '1/10/2025'
    text = re.sub(r"^(\d{1,2})\.(\d{1,2})\.(\d{4})$", r"\1/\2/\3", text)
    # 'July 13. 2025' (an OCR dot for the comma) -> 'July 13, 2025'
    text = re.sub(r"^([A-Za-z]+\.?\s+\d{1,2})\.\s*(\d{4})$", r"\1, \2", text)
    iso = re.match(
        r"^(\d{4}-\d{2}-\d{2})(?:[T ]\d{2}:\d{2}:\d{2}(?:\.\d+)?Z?)?$",
        text,
        flags=re.IGNORECASE,
    )
    if iso:
        return iso.group(1)
    return text


_CANON_FORMATS = (
    "%m/%d/%Y", "%m/%d/%y", "%m-%d-%Y", "%m-%d-%y", "%Y-%m-%d",
    "%B %d, %Y", "%b %d, %Y", "%B %d %Y", "%b %d %Y", "%b. %d, %Y",
    "%d %B %Y", "%d %b %Y", "%d.%b.%Y", "%d-%b-%Y", "%d/%b/%Y",
    "%Y %B %d", "%Y %b %d", "%Y %b. %d",
    "%b/%d/%Y", "%b-%d-%Y",
)


def canonical_date(raw: str) -> str:
    """ISO form for comparing dates written differently ('5/3/2024' == '05/03/2024')."""
    text = re.sub(r"(\d)(?:st|nd|rd|th)\b", r"\1", normalize_date(raw), flags=re.IGNORECASE)
    text = re.sub(r"\bSept\b", "Sep", text, flags=re.IGNORECASE)
    for fmt in _CANON_FORMATS:
        try:
            found = datetime.strptime(text, fmt).date()
        except ValueError:
            continue
        # A two-digit year is never in the future (2027-01-02: 'DOB 01/02/60' read as 2060): Python's %y puts 00-68
        # in 20xx; the pivot is date_year's, next year.
        if "%y" in fmt and found.year > date.today().year + 1:
            found = found.replace(year=found.year - 100)
        return found.isoformat()
    return text.casefold()


_ISO_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def is_iso_date(value: object) -> bool:
    """A real YYYY-MM-DD date. canonical_date returns the text itself (casefolded) when it
    cannot read a date, so its length alone proves nothing: 'nov 3 2025' is 10 characters
    too (2026-11-07, a chart failed on it)."""
    text = str(value or "")
    if not _ISO_DATE.match(text):
        return False
    try:
        datetime.strptime(text, "%Y-%m-%d")
    except ValueError:
        return False
    return True


def date_year(raw: str) -> int | None:
    """Four-digit year of a matched date; two-digit years map to 20xx unless in the future."""
    text = normalize_date(raw)
    iso = _ISO_YEAR.match(text) or _YEAR_FIRST.match(text)
    if iso:
        return int(iso.group(1))
    tail = _YEAR_TAIL.search(text)
    if not tail:
        return None
    year = int(tail.group(1))
    if len(tail.group(1)) == 2:
        pivot = date.today().year % 100 + 1
        year += 2000 if year <= pivot else 1900
    return year
