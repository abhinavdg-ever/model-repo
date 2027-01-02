"""Read one DOB value from the sentence inside a key's overlay box.

Improvements from Data/examp/dob.csv:
  - Extra keys / OCR spellings (DOB#, Date of Birthe, BirthDate, PATIENT DOB, …)
  - Dotted month dates (26.Nov.1953) via Util.dates
  - Value must normalize to a real calendar date (noise like names/page labels rejected)
  - Keyless DOB in header/footer (of the image or the text's extent) only for a date at least
    two years older than the page's other dates, so visit / print dates are not read as a DOB
  - A birth label the key search missed or spells otherwise ('Date Of Birth', 'BIRCH' over a
    table column), and a date printed without breaks beside it ('010270'), on a page whose keys gave
    no DOB (extract_label_dates)
  - A patient line that says the birth date in words ('John Smith - 79 y.o. Male; born Jan. 02,
    1945') anywhere on a page that gave no other DOB (extract_born_dates)
  - Similar-key matching comes from Util.keys OCR fuzzy (all fields)
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date
from math import hypot

from ..util.dates import _MONTH, canonical_date, find_dates, normalize_date
from ..util.keys import KeyHit
from ..util.geometry import (
    Box,
    Word,
    edge_band,
    group_lines,
    is_edge_region,
    region_priority,
    union_boxes,
)
from ..util.model import predict
from ..util.tokens import edit_distance, spaced

LABELS = ["date", "date of birth"]
_CLEAN = re.compile(r"\s+")
_HAS_DIGIT = re.compile(r"\d")
_TIME_AFTER = re.compile(r"\s+\d{1,2}:\d{2}\b")
_MIN_AGE_DAYS = 2 * 365
_LONE_MIN_AGE_DAYS = 10 * 365
_FUZZY_DOB = re.compile(r"(?i)d[o0][bg]")
# Patient details that sit beside a keyless birth date on its row.
_SEX = frozenset({"m", "f", "male", "female"})
_ID_LABELS = frozenset({"mrn", "acct", "account", "chart", "fin", "mr", "ssn"})
_ID_VALUE = re.compile(r"[A-Z]{0,5}\d{6,}")
_AGE = re.compile(r"(?i)\b\d{1,3}\s*(?:y|yo|y/o|y\.o\.?|yr|yrs|years?)\b|[(<]\s*\d{1,3}\s*\)|\bage\b")
_PHONE = re.compile(r"\(?\d{3}\)?[\s.-]*\d{3}-\d{4}")
_PERSON_MIN = 0.5
# Reject obvious non-DOB phrases that sometimes sit near dates.
_NOISE = re.compile(
    r"(?i)\b("
    r"page|pg|pago|of\s+\d+|visit|encounter|appointment|dos\b|printed"
    r")\b"
)


@dataclass
class DobHit:
    key: str
    region: str
    sentence: str
    ner_text: str = ""
    value: str = ""
    score: float = 0.0
    accepted: bool = False
    selected: bool = False
    source: str = "ner"
    key_hit: KeyHit | None = field(default=None, repr=False, compare=False)
    # The date was read with nothing missing in its print.
    whole: bool = field(default=True, repr=False, compare=False)


def is_dob_value(text: str) -> bool:
    """True when text is (or contains) a normalizable calendar date, not page/name noise."""
    return bool(accept_dob_value(text))


def accept_dob_value(text: str) -> str:
    cleaned = _CLEAN.sub(" ", (text or "")).strip(" #.,;:|")
    if not cleaned or not _HAS_DIGIT.search(cleaned):
        return ""
    if _NOISE.search(cleaned) and not find_dates(cleaned):
        return ""
    matches = find_dates(cleaned)
    if not matches:
        return ""
    # Prefer the first date span; require normalize success.
    value = normalize_date(matches[0].group(1))
    return value


def _accept(text: str) -> str:
    """Legacy NER helper — keep digit-bearing spans that contain a date."""
    cleaned = _CLEAN.sub(" ", text).strip(" #.,;:|")
    if not cleaned or not _HAS_DIGIT.search(cleaned):
        return ""
    if accept_dob_value(cleaned):
        return cleaned
    return cleaned if find_dates(cleaned) else ""


def _key_span(sentence: str, key: str) -> tuple[int, int] | None:
    found = re.search(re.escape(key), sentence, flags=re.IGNORECASE)
    if found:
        return found.start(), found.end()
    # The key printed with a dot, dash or space inside it ('B-Date' / 'B.Date' for BDate).
    letters = re.sub(r"[^A-Za-z0-9]", "", key)
    if len(letters) >= 4:
        loose = re.search(r"[\s.\-/]{0,2}".join(map(re.escape, letters)), sentence, flags=re.IGNORECASE)
        if loose:
            return loose.start(), loose.end()
    compact = re.sub(r"[^a-z0-9]", "", key.casefold())
    if compact in {"dob", "dobage", "dobagesex"} or compact.startswith("dob"):
        fuzzy = _FUZZY_DOB.search(sentence)
        if fuzzy:
            return fuzzy.start(), fuzzy.end()
    return None


def _gap(sentence: str, key_at: tuple[int, int], date_at: tuple[int, int]) -> tuple[int, int, int]:
    """Word gap, then a penalty if a time follows the date, then character gap."""
    key_start, key_end = key_at
    date_start, date_end = date_at
    if date_end <= key_start:
        middle = sentence[date_end:key_start]
        char_gap = key_start - date_end
    elif date_start >= key_end:
        middle = sentence[key_end:date_start]
        char_gap = date_start - key_end
    else:
        middle = ""
        char_gap = 0
    followed_by_time = 1 if _TIME_AFTER.match(sentence[date_end:]) else 0
    return len(middle.split()), followed_by_time, char_gap


def nearest_date(sentence: str, key: str, raws: list[dict] | None = None) -> tuple[str, float]:
    """Date closest to the key (numeric or month-name). Time after the date loses a tie."""
    text = sentence or ""
    key_at = _key_span(text, key)
    dates = find_dates(text)
    if not dates or key_at is None:
        return "", 0.0
    chosen = min(dates, key=lambda match: _gap(text, key_at, (match.start(), match.end())))
    value = normalize_date(chosen.group(1))
    if not value or not is_dob_value(value):
        return "", 0.0
    score = 0.0
    for raw in raws or []:
        span = str(raw.get("text") or "")
        if value.casefold() in span.casefold() or chosen.group(0).casefold() in span.casefold():
            score = max(score, float(raw.get("score") or 0))
    if score <= 0:
        score = max(0.55, 0.92 - 0.12 * _gap(text, key_at, (chosen.start(), chosen.end()))[0])
    return value, round(score, 4)


def extract_box(hit: KeyHit) -> DobHit:
    """One overlay box produces one row. Accepted only for real date values."""
    raws = predict(hit.value_text, LABELS)
    value, score = nearest_date(hit.value_text, hit.key, raws)
    if value and not is_dob_value(value):
        value, score = "", 0.0
    best_text = ""
    best_score = -1.0
    for raw in raws:
        ner_text = str(raw.get("text") or "").strip()
        accepted = _accept(ner_text)
        if not value or not accepted:
            continue
        if value.casefold() not in accepted.casefold() and accepted.casefold() not in value.casefold():
            continue
        raw_score = float(raw.get("score") or 0)
        if raw_score > best_score:
            best_text = ner_text
            best_score = raw_score
    if best_text and is_dob_value(value):
        return DobHit(
            key=hit.key,
            region=hit.region,
            sentence=hit.value_text,
            ner_text=best_text,
            value=value,
            score=best_score,
            accepted=True,
            source="ner",
        )
    if value and is_dob_value(value):
        return DobHit(
            key=hit.key,
            region=hit.region,
            sentence=hit.value_text,
            ner_text=value,
            value=value,
            score=score,
            accepted=True,
            source="geometry",
        )
    return DobHit(key=hit.key, region=hit.region, sentence=hit.value_text)


def _band_sentence(words: list[Word], page_h: float, *, header: bool) -> tuple[str, str]:
    if page_h <= 0 or not words:
        return "", "mid"
    text = union_boxes([word.box for word in words])
    wanted = "header" if header else "footer"
    band = [word for word in words if edge_band(word.box, page_h, text) == wanted]
    band.sort(key=lambda item: (item.box.cy, item.box.left))
    sentence = " ".join(word.content for word in band).strip()
    region = "keyless_header" if header else "keyless_footer"
    return sentence, region


def _as_date(value: str) -> date | None:
    try:
        return date.fromisoformat(canonical_date(value))
    except ValueError:
        return None


def _old_enough(born: date, page_dates: list[date]) -> bool:
    """A keyless date is a birth date only when it is years before the page's own dates
    (visit, print, signature). With no other date on the page it must be a decade old: a
    scanned record can be years old, so its visit date is often years before today."""
    others = [day for day in page_dates if day != born]
    if others:
        return (max(others) - born).days >= _MIN_AGE_DAYS
    return (date.today() - born).days >= _LONE_MIN_AGE_DAYS


def page_dates(words: list[Word]) -> list[date]:
    """Every calendar date printed on the page."""
    text = " ".join(word.content for word in words)
    return [day for day in (_as_date(match.group(1)) for match in find_dates(text)) if day]


def is_birth_date(raw: str, dates: list[date]) -> bool:
    """A date that can be a birth date by age alone: years before the page's other dates."""
    born = _as_date(normalize_date(raw))
    return born is not None and _old_enough(born, dates)


def _is_birth_label(part: str) -> bool:
    """'dob', 'birth', 'birthday', 'dobsex', 'born' and their OCR misreads ('binth', 'oob', 'd0b')."""
    if part.startswith(("birth", "dob", "born")) or part in {"oob", "d0b", "bday"}:
        return True
    return len(part) >= 4 and edit_distance(part, "birth") <= 1


def _demographic(before: list[Word], after: list[Word]) -> int:
    """How strongly the words around a keyless date on its row mark it as the patient's birth
    date: 2 for a birth label printed before it (even misread: 'OOB:', 'Date of Binth'), 1 for
    other patient details (sex, age, phone, a chart/account label or number, a person name), 0
    for none. A problem-list or medication date ('(01/14/2014) Hyperlipidemia') has none."""
    if any(_is_birth_label(part) for word in before for part in re.findall(r"[a-z0-9]+", word.content.casefold())):
        return 2
    near = before + after
    text = " ".join(word.content for word in near)
    for word in near:
        for part in re.findall(r"[a-z0-9]+", word.content.casefold()):
            if part in _SEX or part.startswith("sex") or part in _ID_LABELS or _is_birth_label(part):
                return 1
        if _ID_VALUE.fullmatch(word.content.strip(",.;:()")):
            return 1
    if _AGE.search(text) or _PHONE.search(text):
        return 1
    return int(_person_touches(before, at_end=True) or _person_touches(after, at_end=False))


def _full_year(value: str) -> bool:
    """A birth date is printed with its four-digit year; '04/18/11' or '10/04/20' is some other date."""
    return bool(re.search(r"(?<!\d)\d{4}(?!\d)", value))


def _person_touches(words: list[Word], *, at_end: bool) -> bool:
    """A person name of two words or more that ends right before the date ('JohnSmith 01/02/1970')
    or starts right after it ('01/02/1970 Smith, John'). A name further off on the row is
    someone else's ('Name: Jane. Marital Status: Married., 10/31/2022')."""
    text = spaced(" ".join(word.content for word in words))
    if not text:
        return False
    for raw in predict(text, ["person"]):
        start, end = raw.get("start"), raw.get("end")
        if float(raw.get("score") or 0) < _PERSON_MIN or not isinstance(start, int) or not isinstance(end, int):
            continue
        # Two printed words, each capitalized ('Weli-balanced' is one word, not a name).
        if len(re.findall(r"(?:^|[\s,])[A-Z][A-Za-z'.]+(?=$|[\s,])", text[start:end])) < 2:
            continue
        rest = text[end:] if at_end else text[:start]
        if not re.search(r"[A-Za-z0-9]", rest):
            return True
    return _last_first_touches(text, at_end=at_end)


# 'Last, First' / 'Last, First M' right at the date's side ('Roe, Jane A (01/02/1950)').
_LAST_FIRST_END = re.compile(r"(?<![A-Za-z])([A-Z][A-Za-z'-]+)\s*,\s*([A-Z][A-Za-z'-]+(?:\s+[A-Z]\.?)?)[\s(,.:;-]*$")
_LAST_FIRST_START = re.compile(r"^[\s),.:;-]*([A-Z][A-Za-z'-]+)\s*,\s*([A-Z][A-Za-z'-]+(?:\s+[A-Z]\.?)?)(?![A-Za-z])")


def _last_first_touches(text: str, *, at_end: bool) -> bool:
    """2027-01-02 (user: a footer strip 'Last, First M (MM/DD/YYYY) Page 2/7' not read): the person model splits a
    'Last, First' name into two weak spans, so the name touching the date is also tried in speaking order."""
    found = (_LAST_FIRST_END if at_end else _LAST_FIRST_START).search(text)
    if not found:
        return False
    spoken = f"{found.group(2)} {found.group(1)}"
    letters = len(re.sub(r"[^A-Za-z]", "", spoken))
    return any(
        float(raw.get("score") or 0) >= _PERSON_MIN and len(re.sub(r"[^A-Za-z]", "", str(raw.get("text") or ""))) >= 0.6 * letters
        for raw in predict(spoken, ["person"])
    )


def extract_keyless_edge_dates(words: list[Word], page_h: float) -> list[DobHit]:
    """Keyless DOB: a header/footer date years older than the page's other dates, with patient
    details beside it on its row (see _demographic), a four-digit year, and no clock time after it
    (a visit or print stamp). A date after a birth label comes first, then the oldest, so that is
    the one selected."""
    found: list[tuple[int, date, DobHit]] = []
    seen: set[str] = set()
    dates_on_page = page_dates(words)
    text_box = union_boxes([word.box for word in words]) if words else None
    for header in (True, False):
        sentence, region = _band_sentence(words, page_h, header=header)
        wanted = "header" if header else "footer"
        band = [word for word in words if page_h > 0 and edge_band(word.box, page_h, text_box) == wanted]
        for row in group_lines(band):
            row_text, starts = "", []
            for word in row:
                starts.append(len(row_text) + (1 if row_text else 0))
                row_text = f"{row_text} {word.content}" if row_text else word.content
            for match in find_dates(row_text):
                value = normalize_date(match.group(1))
                if not value or not is_dob_value(value) or value.casefold() in seen or not _full_year(value):
                    continue
                born = _as_date(value)
                if born is None or not _old_enough(born, dates_on_page):
                    continue
                if _TIME_AFTER.match(row_text[match.end():]):
                    continue
                first = max(at for at, start in enumerate(starts) if start <= match.start())
                last = max(at for at, start in enumerate(starts) if start < match.end())
                strength = _demographic(row[max(0, first - 4) : first], row[last + 1 : last + 4])
                if not strength:
                    continue
                seen.add(value.casefold())
                found.append(
                    (
                        -strength,
                        born,
                        DobHit(
                            key="No Key Header" if header else "No Key Footer",
                            region=region,
                            sentence=sentence,
                            ner_text=match.group(0),
                            value=value,
                            score=0.7,
                            accepted=True,
                            source="keyless_edge",
                        ),
                    )
                )
    found.sort(key=lambda item: (item[0], item[1]))
    return [row for _, _, row in found]


BORN_SOURCE = "born_line"
# The word 'born', also glued to the sex before it ('Maleborn'); never 'newborn' or 'stillborn'.
# A place or a clock time may stand before 'on' ('born at Avon Hospital on', 'born in Ohio on', 'born at
# 5:30 PM on'): capitalized words only, so 'born at home and seen on 03/04/1990' is not read.
_BORN_PLACE = r"\s*(?i:at|in)\s+(?:\d{1,2}:\d{2}\s*(?i:[ap]\.?m\.?)?|(?:(?:[A-Z][\w.'&-]*|of|the),?\s+){1,6}?)\s*(?i:on)"
_BORN = re.compile(
    r"(?:(?<![A-Za-z])|(?<=[Mm]ale)|(?<=MALE))(?i:born)(?:" + _BORN_PLACE + r"|\s*(?i:on|at))?[\s:;,.(-]*"
)
# A month-name date whose spaces or comma OCR dropped or misread ('Nov.27,1945', 'Nov. 27. 1945').
_BORN_MONTH_DATE = re.compile(rf"(?i)({_MONTH})(\.?)[\s,]*(\d{{1,2}})(?:st|nd|rd|th)?[\s.,]*(\d{{4}})(?!\d)")
# Someone else's birth told on the patient's page ('Her daughter Mary was born 03/04/1990').
_RELATIVE = re.compile(
    r"(?i)\b(?:baby|babies|infant|newborn|child|children|kids?|sons?|daughters?|twins?|mother|father|mom|dad|maternal|paternal|"
    r"parents?|wife|husband|spouse|partner|brothers?|sisters?|siblings?|grand\w+|aunt|uncle|cousin|niece|nephew)\b"
)
_BORN_CONTEXT = 12


def _born_date(rest: str) -> tuple[str, int]:
    """The date that starts right at the beginning of the text after 'born', and where it ends."""
    month = _BORN_MONTH_DATE.match(rest)
    if month:
        name, dot, day, year = month.groups()
        return f"{name}{dot} {day}, {year}", month.end()
    first = next(iter(find_dates(rest)), None)
    if first is None or first.start(1) != 0:
        return "", 0
    return normalize_date(first.group(1)), first.end(1)


def _adjoining(upper: list[Word], lower: list[Word]) -> bool:
    """Two rows printed as consecutive lines of one block (no blank line between)."""
    height = max(max(word.box.height() for word in upper + lower), 1.0)
    return union_boxes([word.box for word in lower]).cy - union_boxes([word.box for word in upper]).cy <= 2.0 * height


def _has_person(text: str) -> bool:
    """The text holds a person name of two capitalized words or more."""
    for raw in predict(text, ["person"]):
        name = text[raw["start"] : raw["end"]] if isinstance(raw.get("start"), int) and isinstance(raw.get("end"), int) else ""
        if float(raw.get("score") or 0) >= _PERSON_MIN and len(re.findall(r"(?:^|[\s,])[A-Z][A-Za-z'.]+(?=$|[\s,])", name)) >= 2:
            return True
    return False


def _names_member(before: list[Word], names: list[str]) -> bool:
    """The words before 'born' name the member: the page's own member name when one was read, else
    any person name. An age or a sex alone is not enough, nor is a relative's line."""
    text = spaced(" ".join(word.content for word in before))
    if not text or _RELATIVE.search(text):
        return False
    if names:
        return any(_same_person(name, text) for name in names)
    return _has_person(text)


def extract_born_dates(words: list[Word], page_h: float, names: list[str]) -> list[DobHit]:
    """Birth dates told by the word 'born' beside the member's name, anywhere on the page: the name
    before 'born' on its line or on the line right above, and a full date right after it. The line
    may wrap just after 'born'. The date must be years older than the page's other dates."""
    found: list[DobHit] = []
    seen: set[str] = set()
    if not any("born" in word.content.casefold() for word in words):
        return found
    dates_on_page = page_dates(words)
    text_box = union_boxes([word.box for word in words])
    rows = group_lines(words)
    for at, row in enumerate(rows):
        if not any("born" in word.content.casefold() for word in row):
            continue
        above = rows[at - 1] if at and _adjoining(rows[at - 1], row) else []
        below = rows[at + 1] if at + 1 < len(rows) and _adjoining(row, rows[at + 1]) else []
        line, starts = "", []
        for word in row + below:
            starts.append(len(line) + (1 if line else 0))
            line = f"{line} {word.content}" if line else word.content
        row_end = starts[len(row)] if below else len(line) + 1
        for match in _BORN.finditer(line):
            if match.start() >= row_end:
                break
            value, length = _born_date(line[match.end():])
            born = _as_date(value) if value else None
            # The date is on the row of 'born', or starts the next row when 'born' ends this one.
            if born is None or not _full_year(value) or not _old_enough(born, dates_on_page):
                continue
            marker = canonical_date(value)
            first = max(i for i, start in enumerate(starts) if start <= match.start())
            before = row[max(0, first - _BORN_CONTEXT) : first]
            # 'Male;born' is one OCR word: the part before 'born' still describes the patient.
            glued = line[starts[first] : match.start()]
            if glued:
                before = [*before, Word(index=row[first].index, content=glued, box=row[first].box)]
            if marker in seen or _RELATIVE.search(" ".join(word.content for word in before)):
                continue
            if not _names_member(before, names):
                before = [*above[-_BORN_CONTEXT:], *before]
                if not above or not _names_member(before, names):
                    continue
            seen.add(marker)
            date_start, date_end = match.end(), match.end() + length
            used = [
                word for word, start in zip(row + below, starts)
                if start < date_end and start + len(word.content) > date_start
            ]
            band = edge_band(union_boxes([word.box for word in used]), page_h, text_box)
            hit = DobHit(
                key="Born",
                region=f"keyless_{band}" if band else "mid",
                sentence=" ".join(word.content for word in [*before, *used]),
                ner_text=value,
                value=value,
                score=0.8,
                accepted=True,
                source=BORN_SOURCE,
            )
            hit.value_at = used
            found.append(hit)
    return found


LABEL_SOURCE = "birth_label"
LABEL_KEY = "Birth Label"
_MONTH_NUMBER = {name: at for at, name in enumerate(
    ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"), 1
)}
# DOB misread by a letter in a label printed in capitals. Real words and codes (SOB, FOB, COB, LOB)
# stay out, and one of these counts only beside other patient details.
_DOB_MISREAD = frozenset({"JOB", "XOB", "DQB", "0OB", "OOB", "DO8", "D08"})
# 'D O B', 'D/O/B': the letters printed apart.
_DOB_APART = re.compile(r"(?<![A-Za-z])[Dd]\s?[./ ]\s?[Oo0]\s?[./ ]\s?[Bb](?![A-Za-z])")
# 'Date of' before a birth word in lower case, OCR misreads included ('Dato of barth', 'Date o2 bith').
_DATE_OF = re.compile(r"(?:^|[^A-Za-z])[A-Z][A-Za-z]{3}\s+[Oo0]\w\s+$")
# The rest of the label after its birth word: 'Date', 'Dt', '/Age', '/Sex', a format hint '(mm/dd/yyyy)'.
_LABEL_DATE = re.compile(r"(?i)\W{0,2}(?:date|day|dt)(?![a-z])")
_LABEL_REST = re.compile(
    r"(?i)(?:\W{0,2}(?:age|sex|gender)(?![a-z]))*(?:\W{0,3}mm\W?dd\W?yy(?:yy)?(?![a-z]))?[\s:;.,#()|=*\-–/]*"
)
# Whose birth date a label names when it is not the patient's.
_OTHER_PERSON = re.compile(r"(?i)\b(?:sub\w{0,2}cr\w+|insured|guarantor|holder|dependent|beneficiary)")
# How a birth date can be printed beside its label, besides the forms Util.dates reads: without
# breaks, with dots or spaces, with the age run into the year, with a slash dropped or read as a digit.
_YEAR4 = r"(?:19|20)\d{2}"
_LABEL_FORMS = tuple(
    re.compile(form) for form in (
        rf"(?P<m>\d{{1,2}})[/.-](?P<d>\d{{1,2}})[/.-](?P<y>{_YEAR4})(?=\d{{1,3}}\s*(?i:y))",
        rf"(?P<m>\d{{1,2}})\s?[/. -]\s?(?P<d>\d{{1,2}})\s?[/. -]\s?(?P<y>{_YEAR4})(?!\d)",
        r"(?P<m>\d{1,2})[/.-](?P<d>\d{1,2})[/.-](?P<y>\d{2})(?![\d/.-]\d|\d)",
        rf"(?P<m>\d{{2}})/(?P<d>\d{{2}})[1-9]?(?P<y>{_YEAR4})(?!\d)",
        rf"(?P<m>\d{{2}})(?P<d>\d{{2}})/(?P<y>{_YEAR4})(?!\d)",
        rf"(?P<m>\d{{2}})(?P<d>\d{{2}})(?P<y>{_YEAR4})(?![\d/]|-\d)",
        rf"(?P<y>{_YEAR4})(?P<m>\d{{2}})(?P<d>\d{{2}})(?![\d/]|-\d)",
        r"(?P<m>\d{2})(?P<d>\d{2})(?P<y>\d{2})(?![\d/]|-\d)",
        rf"(?P<d>\d{{1,2}})[\s./-]?(?P<mon>(?i:{_MONTH}))[\s.,/-]*(?P<y>{_YEAR4}|\d{{2}})(?![\d:])",
        rf"(?P<mon>(?i:{_MONTH}))[\s./-]*(?P<d>\d{{1,2}})[\s.,/-]*(?P<y>{_YEAR4})(?!\d)",
    )
)
# A date read with one slash missing ('0102/1970'): the print was hard to read, so its digits can be
# wrong too, and it gives way to a date read whole.
_SLASH_LOST = re.compile(r"\d+/\d+")


def person_cover(raws: list[dict], start: int, end: int) -> float:
    """Share of text[start:end] the person model reads as a person. A 'Last, First' name often comes
    back as two spans, one on each side of the comma, so spans are added up."""
    covered: set[int] = set()
    for raw in raws:
        left, right = raw.get("start"), raw.get("end")
        if isinstance(left, int) and isinstance(right, int) and float(raw.get("score") or 0) >= _PERSON_MIN:
            covered.update(range(max(start, left), min(end, right)))
    return len(covered) / (end - start) if end > start else 0.0


def _name_right_before(words: list[Word]) -> bool:
    """The words end with a 'Last, First' name ('Smith, John JOB 01/02/1970')."""
    text = spaced(" ".join(word.content for word in words))
    name = re.search(r"[A-Z][A-Za-z'-]+[,.]\s*[A-Z][A-Za-z'-]+(?:\s+[A-Z]\.?)?\s*$", text)
    return name is not None and person_cover(predict(text, ["person"]), name.start(), len(text.rstrip())) >= 0.7


def _birth_year(year: str, month: int, day: int, dates: list[date], numbers: set[int]) -> date | None:
    """The birth date for a printed year. A two-digit year is in the 2000s when that is not after the
    page's own dates, else in the 1900s. A person a hundred years old needs the age printed beside it:
    '090424' on a 2024 page is a visit date, not a birth in 1924."""
    def made(full: int) -> date | None:
        try:
            return date(full, month, day)
        except ValueError:
            return None

    if len(year) == 4:
        return made(int(year))
    latest = max([day_ for day_ in dates if day_ <= date.today()], default=date.today())
    recent, past = made(2000 + int(year)), made(1900 + int(year))

    def age(born: date) -> int:
        return latest.year - born.year - ((latest.month, latest.day) < (born.month, born.day))

    def printed(born: date | None) -> bool:
        return born is not None and any(abs(age(born) - number) <= 1 for number in numbers)

    if recent is None or recent > latest or (printed(past) and not printed(recent)):
        return past
    return recent


def _possible_birth(born: date | None, dates: list[date]) -> bool:
    return born is not None and born.year >= 1900 and _old_enough(born, dates)


def _label_date(text: str, dates: list[date], numbers: set[int]) -> tuple[str, int, int]:
    """The birth date printed right at the start of the text after a label, as MM/DD/YYYY (as
    printed when Util.dates reads it whole), and where it starts and ends in the text."""
    first = next(iter(find_dates(text)), None)
    if first is not None and first.start(1) == 0 and _full_year(first.group(1)):
        value = normalize_date(first.group(1))
        born = _as_date(value)
        return (value, 0, first.end(1)) if _possible_birth(born, dates) else ("", 0, 0)
    for form in _LABEL_FORMS:
        found = form.match(text)
        if found is None:
            continue
        parts = found.groupdict()
        month = _MONTH_NUMBER[parts["mon"][:3].casefold()] if parts.get("mon") else int(parts["m"])
        born = _birth_year(parts["y"], month, int(parts["d"]), dates, numbers)
        if not _possible_birth(born, dates):
            continue
        # A bare number before the date itself is an id ('DOB 123456 01/02/1970').
        if found.group(0).isdigit():
            rest = text[found.end():]
            after = next(iter(find_dates(rest.lstrip())), None)
            if after is not None and after.start(1) == 0 and is_birth_date(after.group(1), dates) and _full_year(after.group(1)):
                shift = found.end() + len(rest) - len(rest.lstrip())
                return normalize_date(after.group(1)), shift, shift + after.end(1)
        return born.strftime("%m/%d/%Y"), 0, found.end()
    return "", 0, 0


def _birth_labels(line: str) -> list[tuple[int, int, bool]]:
    """Birth labels printed in a line: where each starts and ends, and whether it is a DOB misread
    that needs other patient details beside it."""
    found: list[tuple[int, int, bool]] = [(match.start(), match.end(), False) for match in _DOB_APART.finditer(line)]
    for match in re.finditer(r"[A-Za-z0-9]+", line):
        part = match.group(0).casefold()
        # A label starts with a capital, or follows 'Date of'; 'birth' in a sentence, 'Dobson' and
        # 'born' (read by extract_born_dates) are not labels.
        if match.group(0) in _DOB_MISREAD:
            found.append((match.start(), match.end(), True))
        elif part.startswith("born") or part == "girth":
            continue
        elif not match.group(0)[0].isupper() and not _DATE_OF.search(line[: match.start()]):
            continue
        elif part.startswith("dob") and not re.fullmatch(r"dob(?:age|sex|birth|irth|date|dt|\d+)*", part):
            continue
        elif _is_birth_label(part) or part.endswith(("ofbirth", "birthdate", "birthdt")) or part == "nacimiento":
            end = match.start() + 3 if re.fullmatch(r"dob\d+", part) else match.end()
            found.append((match.start(), end, False))
    return sorted(set(found))


def _line_text(row: list[Word]) -> tuple[str, list[int]]:
    """A row as one text, and where each word starts in it."""
    line, starts = "", []
    for word in row:
        starts.append(len(line) + (1 if line else 0))
        line = f"{line} {word.content}" if line else word.content
    return line, starts


def _under_label(label: Box, row: list[Word], below: list[list[Word]]) -> tuple[list[Word], int] | None:
    """The row right under a column heading, and the word of it that stands under that heading and
    under no other one nearer ('BIRTH ADMIT' over '010270 090424')."""
    height = max(label.height(), 1.0)
    for lower in below:
        gap = union_boxes([word.box for word in lower]).cy - label.cy
        if gap > 2.5 * height:
            return None
        column = [at for at, word in enumerate(lower) if word.box.right > label.left and word.box.left < label.right]
        if not column:
            continue
        at = min(column, key=lambda index: abs(lower[index].box.cx - label.cx))
        reach = abs(lower[at].box.cx - label.cx)
        others = [word for word in row if word.box.right <= label.left or word.box.left >= label.right]
        if any(abs(word.box.cx - lower[at].box.cx) < reach for word in others):
            return None
        return lower, at
    return None


def extract_label_dates(words: list[Word], page_h: float) -> list[DobHit]:
    """The date a birth label names, anywhere on the page, for labels and date forms the catalog keys
    do not read: right after the label on its line, or under it when it heads a table column. The
    label is matched by its birth word as printed, OCR misreads included, so a spelling missing from
    the catalog still counts. The date must be years older than the page's other dates, and a label
    naming someone else's birth (a relative, the subscriber) is skipped. Dates with a slash missing
    are returned only when no label's date was read whole."""
    found: list[DobHit] = []
    seen: dict[str, DobHit] = {}
    if not words:
        return found
    dates = page_dates(words)
    text_box = union_boxes([word.box for word in words])
    rows = group_lines(words)
    for at, row in enumerate(rows):
        line, starts = _line_text(row)
        for start, end, weak in _birth_labels(line):
            first = max(i for i, offset in enumerate(starts) if offset <= start)
            last = max(i for i, offset in enumerate(starts) if offset < end)
            before = row[max(0, first - 4) : first]
            whose = " ".join(word.content for word in before)
            if _RELATIVE.search(whose) or _OTHER_PERSON.search(whose):
                continue
            numbers = {int(n) for word in row for n in re.findall(r"(?<!\d)\d{1,3}(?!\d)", word.content)}
            # A tilted page can put two printed lines in one row: a word that starts before the label
            # ends is on the other line.
            edge = row[last].box.right - 0.5 * max(row[last].box.height(), 1.0)
            line_words = row[: last + 1] + [word for word in row[last + 1 :] if word.box.left >= edge]
            own, line_starts = _line_text(line_words)
            named = own[start:end].casefold()
            rest = end + (match.end() if not named.startswith("dob") and (match := _LABEL_DATE.match(own[end:])) else 0)
            rest += _LABEL_REST.match(own[rest:]).end()
            value, date_at, date_end = _label_date(own[rest:], dates, numbers)
            under = None
            if value:
                date_at, date_end = rest + date_at, rest + date_end
            elif not weak:
                label = union_boxes([word.box for word in row[first : last + 1]])
                under = _under_label(label, row, rows[at + 1 : at + 3])
                if under is None:
                    continue
                line_words, position = under
                lower, line_starts = _line_text(line_words)
                numbers |= {int(n) for n in re.findall(r"(?<!\d)\d{1,3}(?!\d)", lower)}
                offset = line_starts[position]
                value, date_at, date_end = _label_date(lower[offset:], dates, numbers)
                date_at, date_end = offset + date_at, offset + date_end
            if not value:
                continue
            printed = (own if under is None else lower)[date_at:date_end]
            whole = _SLASH_LOST.fullmatch(printed) is None
            if canonical_date(value) in seen:
                seen[canonical_date(value)].whole |= whole
                continue
            used = [
                word for word, offset in zip(line_words, line_starts)
                if offset < date_end and offset + len(word.content) > date_at
            ]
            after = [word for word in row[last + 1 :] if word not in used][:3]
            if weak and not _demographic(before, after) and not _name_right_before(before):
                continue
            band = edge_band(union_boxes([word.box for word in used]), page_h, text_box)
            hit = DobHit(
                key=LABEL_KEY,
                region=f"keyless_{band}" if band else "mid",
                sentence=line if under is None else f"{line} | {_line_text(line_words)[0]}",
                ner_text=" ".join(word.content for word in used),
                value=value,
                score=0.8,
                accepted=True,
                source=LABEL_SOURCE,
            )
            hit.value_at = used
            hit.label_at = {word.index for word in row[first : last + 1]}
            hit.whole = whole
            seen[canonical_date(value)] = hit
            found.append(hit)
    return [hit for hit in found if hit.whole] or found


def _impossible(value: str) -> bool:
    """A numeric date that is on no calendar ('12/97/1970', a misread '12/07/1970')."""
    return re.fullmatch(r"\d{1,2}[/-]\d{1,2}[/-]\d{2,4}", value) is not None and _as_date(value) is None


def _beside_label(row: DobHit, words: list[Word]) -> bool:
    """The row's date is printed in its key's own word or as the next word on the key's line."""
    hit = row.key_hit
    if hit is None:
        return False
    target = canonical_date(row.value)
    height = max(hit.box.height(), 1.0)
    after = sorted(
        (word for word in words if word.index not in hit.word_indexes
         and abs(word.box.cy - hit.box.cy) <= 0.6 * height and word.box.left >= hit.box.right - 0.5 * height),
        key=lambda word: word.box.left,
    )
    # Up to four words after the key: a colon of its own, and a date of three words ('Mar 5, 2025').
    near = " ".join(word.content for word in [*(word for word in words if word.index in hit.word_indexes), *after[:4]])
    return any(canonical_date(match.group(1)) == target for match in find_dates(near))


def _doubtful(row: DobHit, words: list[Word], dates: list[date]) -> bool:
    """A key's date that is no birth date by its age and is not printed beside the key: the key's own
    date was misread, and another line's date was nearest ('DOB:01/021970' over a medication started
    '5/14/25'). A newborn's date stands beside its label, so it is not doubted."""
    if _impossible(row.value):
        return True
    born = _as_date(row.value)
    return born is not None and not _old_enough(born, dates) and not _beside_label(row, words)


def _on_their_keys(rows: list[DobHit], found: list[DobHit]) -> list[DobHit]:
    """Put each label date on the key row that has the same label (the key was found, but its date
    could not be read); the rest are returned as rows of their own."""
    free: list[DobHit] = []
    for hit in found:
        row = next(
            (row for row in rows if not row.accepted and row.key_hit is not None
             and getattr(hit, "label_at", set()).intersection(row.key_hit.word_indexes)),
            None,
        )
        if row is None:
            free.append(hit)
            continue
        row.ner_text, row.value, row.score, row.source = hit.ner_text, hit.value, hit.score, hit.source
        row.accepted, row.value_at = True, hit.value_at
    return free


_DATE_KEY_FIELDS = frozenset({"dob", "dos"})


def _box_gap(left: Box, right: Box) -> float:
    """Distance between the nearest edges of two boxes (0 when they overlap)."""
    dx = max(0.0, max(left.left, right.left) - min(left.right, right.right))
    dy = max(0.0, max(left.top, right.top) - min(left.bottom, right.bottom))
    return hypot(dx, dy)


def _reaches(key: Box, value: Box) -> bool:
    """The value sits where a key's value can be: further along the key's row, or on one of the
    next two rows (anywhere across). Never above the key."""
    line_h = max(key.height(), 1.0)
    dy = value.cy - key.cy
    if dy < -0.5 * line_h or dy > 2.5 * line_h:
        return False
    return not (abs(dy) <= 0.5 * line_h and value.left < key.right)


def _nearest_below(row: DobHit, hit: KeyHit, words: list[Word], hits: list[KeyHit]) -> None:
    """A DOB key whose box holds no date: its value printed further along its row, or on the next
    two rows wherever they start ('Age: 59 Years DOB:' over '01/02/1966 Sex: Female'). The
    nearest date wins, unless another date key (DOS, a second DOB) that can reach it is nearer."""
    dates_on_page = page_dates(words)
    others = [other.box for other in hits if other is not hit and other.field in _DATE_KEY_FIELDS]
    best: tuple[float, Word, str] | None = None
    for word in words:
        if word.index in hit.word_indexes or not _reaches(hit.box, word.box):
            continue
        match = next(iter(find_dates(word.content)), None)
        value = normalize_date(match.group(1)) if match else ""
        born = _as_date(value) if value else None
        if born is None or not is_dob_value(value) or not _full_year(value) or not _old_enough(born, dates_on_page):
            continue
        if _TIME_AFTER.match(word.content[match.end():]):
            continue
        distance = _box_gap(hit.box, word.box)
        if any(_reaches(box, word.box) and _box_gap(box, word.box) < distance for box in others):
            continue
        if best is None or distance < best[0]:
            best = (distance, word, value)
    if best is None:
        return
    _, word, value = best
    row.sentence = f"{row.sentence} | {word.content}".strip(" |")
    row.ner_text, row.value, row.score = word.content, value, 0.75
    row.accepted, row.source = True, "geometry_below"


def extract_page(
    hits: list[KeyHit], words: list[Word], page_w: float, page_h: float, names: list[str] | None = None
) -> list[DobHit]:
    """Keyed DOB at every DOB key. Then, each only if nothing gave a date so far: the date a birth
    label names, however label and date are printed (extract_label_dates, which also replaces keyed
    dates when all of them are _doubtful), keyless header/footer dates, a DOB key's value printed
    outside its box (_nearest_below), and the date after 'born' beside the member's name (names: the
    member names read on the page)."""
    del page_w
    from ..util.keys import extract_field_keys

    rows = extract_field_keys(hits, "dob", extract_box)
    accepted = [row for row in rows if row.accepted and row.value]
    dates = page_dates(words) if accepted else []
    if all(_doubtful(row, words, dates) for row in accepted):
        found = extract_label_dates(words, page_h)
        if found and not found[0].whole:
            # Hard to read: a date printed whole beside the name in the header or footer comes first.
            found = [hit for hit in extract_keyless_edge_dates(words, page_h) if hit.accepted and hit.value] or found
        if found:
            # Only doubtful dates were read so far: they give way to the date a label names.
            for row in rows:
                row.accepted, row.value, row.score = False, "", 0.0
        rows.extend(_on_their_keys(rows, found))
    if not any(row.accepted and row.value for row in rows):
        rows.extend(extract_keyless_edge_dates(words, page_h))
    if not any(row.accepted and row.value for row in rows):
        for row in rows:
            if not row.accepted and row.key_hit is not None:
                _nearest_below(row, row.key_hit, words, hits)
    if not any(row.accepted and row.value for row in rows):
        rows.extend(extract_born_dates(words, page_h, names or []))
    mark_selected(rows)
    return rows


def mark_selected(rows: list[DobHit]) -> None:
    """Prefer header/footer hits; only then mid. Highest score breaks a tie."""
    accepted = [row for row in rows if row.accepted and row.value and is_dob_value(row.value)]
    if not accepted:
        return
    edge = [row for row in accepted if is_edge_region(row.region)]
    pool = edge if edge else accepted
    counts: dict[str, int] = {}
    for row in pool:
        counts[row.value.casefold()] = counts.get(row.value.casefold(), 0) + 1
    best_count = max(counts.values())
    tied = [row for row in pool if counts[row.value.casefold()] == best_count]
    winner = max(tied, key=lambda row: (region_priority(row.region), row.score, -len(row.value)))
    winner.selected = True


def fill_born_after_model(log):
    """After a trained model's pick: a page where it picked no DOB takes the date the rules read beside a
    birth label or after 'born'. The model was never trained on those sources, so its low score for them
    means nothing."""
    if "model_selected" not in log.columns:
        return log
    yes = {"1", "True", "true", "1.0"}
    dob = log[(log["field"] == "dob") & (log["model_selected"].astype(str) != "")]
    born = dob["rule_source"].astype(str).isin({BORN_SOURCE, LABEL_SOURCE}) & dob["rule_selected"].astype(str).isin(yes)
    if not born.any():
        return log
    picked = dob["model_selected"].astype(str).isin(yes)
    for _, page in dob.groupby(["record_id", "file_name", "page_number"], sort=False):
        fill = page.index[born[page.index]]
        if len(fill) and not picked[page.index].any():
            log.loc[fill[:1], ["model_selected", "model_accepted"]] = "1"
    return log


def _name_parts(value: str) -> list[str]:
    return [part for part in re.findall(r"[a-z]+", value.casefold()) if len(part) >= 3]


def _same_person(left: str, right: str) -> bool:
    """Two name readings share a name word (one OCR letter apart): 'Smith John' / 'Smit, John'."""
    return any(edit_distance(a, b) <= 1 for a in _name_parts(left) for b in _name_parts(right))


def follow_patient(log):
    """After a trained model's pick, on a page that shows two people (two accepted names that share
    no name word): the page's patient is the one whose name the model is most confident of, and its
    DOB is that person's. When the model's DOB is printed nearer the other person's name ('Client:
    Jane S... DOB: 01/02/1950' in the footer, 'Legal Name: Mary J...' with her 'BirthDate'
    in the body), the accepted DOB printed nearest the chosen name is taken instead."""
    import pandas as pd

    needed = {"model_selected", "model_accepted", "value_x0", "value_y0", "value_x1", "value_y1"}
    if not needed.issubset(log.columns):
        return log
    yes = {"1", "True", "true", "1.0"}
    rows = log[
        log["field"].isin(["name", "dob"])
        & (log["is_placeholder"].astype(str) != "1")
        & (log["value"].astype(str) != "")
        & log["model_accepted"].astype(str).isin(yes)
    ]
    if rows.empty:
        return log
    box = rows[["value_x0", "value_y0", "value_x1", "value_y1"]].apply(pd.to_numeric, errors="coerce")
    aspect = pd.to_numeric(rows.get("page_h"), errors="coerce") / pd.to_numeric(rows.get("page_w"), errors="coerce")
    cx = (box["value_x0"] + box["value_x1"]) / 2.0
    cy = (box["value_y0"] + box["value_y1"]) / 2.0 * aspect.fillna(1.0)
    score = pd.to_numeric(rows["model_score"], errors="coerce").fillna(0.0)
    for _, page in rows.groupby(["record_id", "file_name", "page_number"], sort=False):
        names = page[(page["field"] == "name") & cx[page.index].notna()]
        dobs = page[(page["field"] == "dob") & cx[page.index].notna()]
        chosen = names.index[names["model_selected"].astype(str).isin(yes)]
        picked = dobs.index[dobs["model_selected"].astype(str).isin(yes)]
        if chosen.empty or picked.empty or dobs["value"].map(canonical_date).nunique() < 2:
            continue
        winner = str(names.at[chosen[0], "value"])
        if not _name_parts(winner) or all(_same_person(winner, str(value)) for value in names["value"]):
            continue

        def owner(index) -> str:
            nearest = min(names.index, key=lambda name: hypot(cx[name] - cx[index], cy[name] - cy[index]))
            return str(names.at[nearest, "value"])

        if _same_person(winner, owner(picked[0])):
            continue
        mine = [index for index in dobs.index if _same_person(winner, owner(index))]
        if not mine:
            continue
        keep = max(mine, key=lambda index: score[index])
        log.loc[dobs.index, "model_selected"] = "0"
        log.loc[keep, "model_selected"] = "1"
    return log
