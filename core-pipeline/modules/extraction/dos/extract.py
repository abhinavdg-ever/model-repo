"""Date of service from DOS keys, admit/discharge pairs, or header/footer dates.

Rules from Data/examp/dos.csv (keys and tiers live in DOS/keys.json):
  - Tiers per page: an admit + discharge pair > service keys > admit alone / discharge alone >
    weak keys (Date, dd, dt, Report Date, ...). The best tier with a valid date wins; weak keys
    are only a fallback. With an admit and a discharge date on the page both are selected (they
    become a range in the record summary); the discharge only ever comes from a discharge key.
    The same pairing is applied after a trained model's pick (pair_admit_discharge).
  - Among service keys, one that names the date of service itself ('DOS', 'Date of Service',
    'Service Date') wins over order / collection / encounter dates, for the rules and after a
    trained model's pick when the model accepted it (prefer_service_label).
  - Not this visit's date: a DOS key with a past / future / amended word right before it or
    inside it ('Last Visit Date', 'Will Visit Date', 'was admitted', 'Planned Admit Date',
    'Amended Date') gives no candidate, and its date is never taken by another key or the
    keyless reader; neither is a date right after 'Amended' on its line. A qualifier that is
    a word of the key itself does not count: 'Provider Initial Contact Time' (an ED note's
    time seen, date usually on the line below) is this visit, 'Initial Visit Date' is not.
  - Value: single date (6/28/2024, 9/24/24, 2024-12-02, 08-19-2024, Jul 1, 2024,
    November 6, 2024; a trailing time is dropped) or a range "date - date"
    (-, –, to, thru, through).
  - Keyed value: first date after the key on the key's line (weak keys: right after
    the key; 'Encounter Info' reads along its line, after the encounter number, place and
    type), else the column-aligned date just below the key (table headers).
    'Date/Time of Service' is a service key; 'Encounter Info' is weak, so its range only
    counts when the page has no service date.
  - Year must be 2000..next year; dates equal to the page's DOB are never used.
  - Keyless: header/footer only, only when no keyed DOS; dates followed by a clock
    time (fax/print stamps), fax/signature/print lines, prose lines and page labels
    are skipped.
  - A lab report's table of times ('ORDERED  COLLECTED  REC'D  RESULTED' over a row of dates): the
    date under the collected column, when no other key gave a visit date (_collected_rows).
  - One date read by two keys is one pair (drop_shared_values); a note-type label of
    another field followed by a date on its line ('Progress Note: <provider> 07/24/2024')
    gives that date.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date

from ..member_dob.extract import nearest_date as dob_nearest_date
from ..util.dates import (
    canonical_date,
    date_year,
    find_date_ranges,
    find_dates,
    normalize_date,
)
from ..util.geometry import FOOTER_FRAC, HEADER_FRAC, Box, Word, group_lines, is_edge_region, median_height, region_of, union_boxes
from ..util.keys import KeyHit, linked, load_key_tiers, trusted_field_hits
from ..util.tokens import Token, edit_distance, key_token_span, ordered_tokens, same_line

TIER_RANK = {"service": 0, "admit": 1, "discharge": 1, "weak": 2, "keyless": 3}
_MIN_YEAR = 2000
_MAX_GAP_WORDS = 6
_WEAK_GAP_WORDS = 1
# Weak keys whose date comes after other details on their line ('Encounter info: 12345678,
# BDWMC, Observation, 06/11/2025 - 06/18/2025'): they read as far along it as a service key.
_WEAK_LINE_KEYS = frozenset({"encounter info", "encounter information"})
_BELOW_LINES = 4.0
# Keyless header/footer dates followed by a clock time are fax/print stamps ('4/30/26. 4:51 PM').
_TIME_AFTER = re.compile(r"^[\s,.]*\d{1,2}:\d{2}")
# A filled-in date ending its line before a form's 'Date' label ('06/18/2026 Date' on a signature line).
_FORM_DATE_LABEL = re.compile(r"(?i)^[\s.,:]*date[.:]?\s*$")
# A note's title line that is only 'Progress Notes' and its date ('Progress Notes 9/10/2024'). Read
# as a line, not a key: a key would also make other labels near every 'Progress Note' title trusted.
_TITLE_DATE = re.compile(r"(?i)^progress\s+notes?\s*[:\-–]?\s*")
# 'Effective Date: 02/14/2024 20:00' in a care-facility note header: the note's date and clock
# time. An insurance or coverage 'Effective Date: 1/1/2024' has no time, so it stays out.
_EFFECTIVE_LABEL = re.compile(r"(?i)\beffective\s*date\s*[:.]?\s*")
_CLOCK_AFTER = re.compile(r"^\s*\d{1,2}[:.]\d{2}(?!\d)")
_KEYLESS_MAX_TOKENS = 8
_PAGE_LABEL = re.compile(r"(?i)\b(?:page|pago|pg|pq)\b\.?\s*#?:?\s*\d")
# A date introduced by one of these right before it, on the key's own line.
_INTRODUCED = re.compile(r"(?i)\b(?:at|on|dated)\s*$")
# Note-type labels of other fields ('Progress Note:', 'Office Visit', 'Consult Note').
_NOTE_LABEL = re.compile(r"(?i)\b(?:note|visit|consult(?:ation)?)\b")
_KEYLESS_NOISE = frozenset(
    {"from", "fax", "faxed", "sent", "signed", "electronically", "print", "printed", "received"}
)
# Words that make a DOS key, or a date, another time than this visit: checked inside the key and
# on the two words right before it on its line ('Last Visit Date', 'Will Visit Date', 'was
# admitted', 'Planned Admit Date', 'Amended Date'), and before a keyless header/footer date.
_PAST = frozenset({"last", "previous", "prior", "past", "was", "were", "been", "first", "initial"})
_FUTURE = frozenset(
    {"next", "future", "upcoming", "planned", "scheduled", "expected", "anticipated", "will",
     "tentative", "projected"}
)
_AMENDED = frozenset({"amended", "amendment", "amend"})
# Table column words before a bare 'Date' ('Onset Date', 'Resolution Date', a care team's or a
# medication's 'Start Date'): other events' dates.
_COLUMN_WORDS = frozenset({"onset", "resolution", "resolved", "start"})
# Section titles of other events printed over a key: an after-visit summary's report log, a
# scanned-documents list, another visit's details ('AVS Reports', 'All Scans', 'Previous Visit').
_OTHER_SECTION = re.compile(
    r"(?i)\b(?:avs|after\s+visit\s+summary|scans?|"
    r"(?:previous|prior|last|past|next|future|upcoming)\s+(?:visits?|encounters?|appointments?|appts?))\b"
)
_SECTION_WORDS = 4
# Keys of the day a page was printed or opened, never its visit ('Todays Date:06/11/25 09:04'
# in a report footer): no row, and their date is no other key's either.
_STAMP_KEYS = frozenset({"todaysdate"})
# One-word keys that name a date themselves: repeated down a column they still label each row.
_DATE_WORDS = frozenset({"date", "dos", "dt", "dated", "time"})
OTHER_TIME = _PAST | _FUTURE | _AMENDED
_OTHER_TIME_BEFORE = 2
# A date this many words after 'Amended' on its line is the amendment's date.
_AMENDED_REACH = 6
_MONTH_NAME = re.compile(
    r"(?i)\b(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|jul(?:y)?|"
    r"aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\b"
)


@dataclass
class DosHit:
    key: str
    region: str
    sentence: str
    tier: str
    value: str = ""
    dos_from: str = ""
    dos_to: str = ""
    score: float = 0.0
    accepted: bool = False
    selected: bool = False
    source: str = ""
    key_hit: KeyHit | None = field(default=None, repr=False, compare=False)


@dataclass
class _Span:
    start: int
    end: int
    value: str
    dos_from: str
    dos_to: str


def _plausible(raw: str) -> bool:
    year = date_year(raw)
    return year is not None and _MIN_YEAR <= year <= date.today().year + 1


def date_spans(text: str, blocked: set[str]) -> list[_Span]:
    """Ranges first, then single dates outside them; implausible / DOB dates dropped."""
    spans: list[_Span] = []
    for match in find_date_ranges(text, ocr=True):
        left, right = match.group(1), match.group(2)
        if not (_plausible(left) and _plausible(right)):
            continue
        if canonical_date(left) in blocked or canonical_date(right) in blocked:
            continue
        low, high = normalize_date(left), normalize_date(right)
        spans.append(_Span(match.start(), match.end(), f"{low} - {high}", low, high))
    for match in find_dates(text, ocr=True):
        if any(match.start() < span.end and match.end() > span.start for span in spans):
            continue
        raw = match.group(1)
        if not _plausible(raw) or canonical_date(raw) in blocked:
            continue
        value = normalize_date(raw)
        spans.append(_Span(match.start(1), match.end(1), value, value, value))
    return sorted(spans, key=lambda span: span.start)


def _span_tokens(tokens: list[Token], span: _Span) -> list[Token]:
    return [token for token in tokens if token.start < span.end and token.end > span.start]


def _confidence(word_gap: int) -> float:
    return round(max(0.55, 0.92 - 0.12 * word_gap), 4)


def _value_origin(tokens: list[Token], text: str, key_first: int, key_last: int) -> int:
    """Where the value may start. A date glued onto the key token ('DATE OF SERVICE:02/12/2024')
    starts inside that token, after the key words, not after the token."""
    start = tokens[key_first].start
    end = tokens[key_last].end
    key_text = text[start:end]
    match = re.match(r"(?i)^(?:[A-Za-z][A-Za-z.]*[\s.:/#-]*)+", key_text)
    if match and match.end() < len(key_text) and re.search(r"\d", key_text[match.end():]):
        return start + match.end()
    return end


def _pick(
    tokens: list[Token],
    text: str,
    key_first: int,
    key_last: int,
    tier: str,
    blocked: set[str],
    header_row: bool = False,
    max_gap: int | None = None,
) -> tuple[_Span, float, str] | None:
    key_start, key_end = tokens[key_first], tokens[key_last]
    if max_gap is None:
        max_gap = _WEAK_GAP_WORDS if tier == "weak" else _MAX_GAP_WORDS
    origin = _value_origin(tokens, text, key_first, key_last)
    line_h = median_height([token.word for token in tokens])
    spans = [span for span in date_spans(text, blocked) if span.start >= origin]
    for span in spans:
        covered = _span_tokens(tokens, span)
        if not covered:
            continue
        head = covered[0]
        on_line = (
            abs(head.word.box.cy - key_end.word.box.cy) <= 0.6 * line_h
            and head.word.box.left >= key_end.word.box.left
        )
        if not on_line:
            continue
        gap = len(text[key_end.end : span.start].split())
        if gap <= max_gap:
            return span, _confidence(gap), "same_line"
        # 'Encounter Note by Davis, Alfred H III, PA at 06/12/2024': introduced on the key's line.
        if tier == "service" and _INTRODUCED.search(text[key_end.end : span.start]):
            return span, 0.6, "same_line_introduced"
        break
    if tier == "service":
        before = _date_before(tokens, text, key_start, blocked, line_h)
        if before is not None:
            return before, 0.85, "same_line_before"
    # 'Collection Date -' ends its line and the date starts the next one (a header row's last
    # key has no connector: the next line is its table's values).
    between = text[key_end.end : spans[0].start] if spans else ""
    if spans and not between.strip(" -–:") and re.search(r"[-–:]", between):
        covered = _span_tokens(tokens, spans[0])
        if covered and 0 < covered[0].word.box.top - key_end.word.box.bottom + 0.3 * line_h < 2.0 * line_h:
            return spans[0], 0.85, "next_line"
    if tier == "weak":
        return _column_below(tokens, spans, key_start, key_end, line_h) if header_row else None
    # The key's own line goes on with a date OCR could not read ('Encounter Date:July 13. 2025.'):
    # its value is that date, not a table cell further down the page.
    if _unread_date_after(tokens, key_last, line_h):
        return None
    key_left = key_start.word.box.left
    key_right = key_end.word.box.right
    key_cx = (key_left + key_right) / 2.0
    reach = max(key_right - key_left, 6.0 * line_h)
    below: list[tuple[float, float, _Span]] = []
    # Every date of the window, not only those after the key in reading order: a table's value
    # row printed close under its header can be read before the header ('10/7/2025 9:45 am Date
    # of Service'); being below the key is checked on the page.
    for span in date_spans(text, blocked):
        covered = _span_tokens(tokens, span)
        if not covered:
            continue
        top = min(token.word.box.top for token in covered)
        if top <= key_end.word.box.bottom - 0.3 * line_h:
            continue
        if top - key_end.word.box.bottom > _BELOW_LINES * line_h:
            continue
        cx = (covered[0].word.box.left + covered[-1].word.box.right) / 2.0
        if abs(cx - key_cx) > reach:
            continue
        below.append((round((top - key_end.word.box.bottom) / line_h), abs(cx - key_cx), span))
    if not below:
        return None
    _, _, span = min(below, key=lambda item: (item[0], item[1]))
    return span, 0.8, "below"


def _date_before(tokens: list[Token], text: str, key_start: Token, blocked: set[str], line_h: float) -> _Span | None:
    """A date that starts the key's line and is joined to the key by a dash only: a visit
    header printed date first ('01/27/2026 - Office Visit: cc: REFILL', '11/11/2025 - Office
    Visit:'). Nothing may precede the date on its line, so a sentence's date is never taken."""
    spans = [span for span in date_spans(text, blocked) if span.end <= key_start.start]
    if not spans:
        return None
    span = max(spans, key=lambda span: span.end)
    between = text[span.end : key_start.start]
    if between.strip(" -–") or len(re.findall(r"[-–]", between)) != 1:
        return None
    covered = _span_tokens(tokens, span)
    if not covered:
        return None
    head = covered[0]
    if abs(head.word.box.cy - key_start.word.box.cy) > 0.6 * line_h:
        return None
    position = tokens.index(head)
    if position > 0 and same_line(tokens[position - 1], head, line_h):
        return None
    return span


def _unread_date_after(tokens: list[Token], key_last: int, line_h: float) -> bool:
    """One of the two tokens right after the key on its line (past a colon) starts a date: a digit
    or a month name ('Date:July 13. 2025.', or a misread month 'Date:fanuary 23. 2026')."""
    previous = tokens[key_last]
    seen = 0
    for token in tokens[key_last + 1 :]:
        if token.text.strip() in {":", "-", "–"}:
            continue
        on_line = abs(token.word.box.cy - previous.word.box.cy) <= 0.6 * line_h and (
            -0.5 * line_h <= token.word.box.left - previous.word.box.right <= 2.0 * line_h
        )
        if not on_line:
            return False
        if re.match(r"\d", token.text) or _MONTH_NAME.match(token.text):
            return True
        seen += 1
        if seen == 2:
            return False
        previous = token
    return False


def _column_below(
    tokens: list[Token], spans: list[_Span], key_start: Token, key_end: Token, line_h: float
) -> tuple[_Span, float, str] | None:
    """The date directly under a table column header ('Date  Location  PCP' over '12/19/2024 ...'):
    on the next line and overlapping the key horizontally."""
    for span in spans:
        covered = _span_tokens(tokens, span)
        if not covered:
            continue
        top = min(token.word.box.top for token in covered)
        gap = top - key_end.word.box.bottom
        if not -0.3 * line_h < gap < 1.5 * line_h:
            continue
        left, right = covered[0].word.box.left, covered[-1].word.box.right
        if min(right, key_end.word.box.right) > max(left, key_start.word.box.left):
            return span, 0.8, "column"
    return None


def _header_row(hit: KeyHit, words: list[Word]) -> bool:
    """The key's line is a row of labels: several words and no digits at all (a table header)."""
    key_words = [word for word in words if word.index in set(hit.word_indexes)]
    if not key_words:
        return False
    first = key_words[0]
    height = max(first.box.height(), 1.0)
    line = [word for word in words if abs(word.box.cy - first.box.cy) < 0.6 * height]
    others = [word for word in line if word.index not in set(hit.word_indexes)]
    return len(others) >= 2 and not any(ch.isdigit() for word in line for ch in word.content)


def _reach(hit: KeyHit, words: list[Word]) -> list[Word]:
    """The key's window plus the rest of its line and the words that follow it: the window
    scales with the key, so a short key ('Order Date') misses a tabbed or wrapped date."""
    key_words = [word for word in words if word.index in set(hit.word_indexes)]
    if not key_words:
        return hit.value_words
    if hit.stacked:
        # One of a stack of keys over a line of dates: its value is the date paired with it.
        return key_words + hit.value_words
    last = max(key_words, key=lambda word: word.index)
    height = max(last.box.height(), 1.0)
    line = [
        word for word in words
        if abs(word.box.cy - last.box.cy) < 0.6 * height and word.box.left >= last.box.left
    ]
    following = [word for word in words if last.index < word.index <= last.index + 3]
    chosen = {word.index: word for word in hit.value_words + line + following}
    return list(chosen.values())


def _overlap(box: Box, other: Box) -> float:
    """How far two boxes share the same columns of the page (negative: the gap between them)."""
    return min(box.right, other.right) - max(box.left, other.left)


def _date_under(
    label: Box, others: list[Word], below: list[list[Word]], blocked: set[str]
) -> tuple[_Span, list[Token], list[Word]] | None:
    """The date printed right under a column heading, and the row it is in: the first thing under
    that heading, and under it more than under any other heading of its row (others)."""
    height = max(label.height(), 1.0)
    for lower in below:
        if union_boxes([word.box for word in lower]).cy - label.cy > 3.0 * height:
            return None
        under = [word for word in lower if _overlap(label, word.box) > 0]
        if not under:
            continue
        first = min(under, key=lambda word: word.box.left)
        tokens, text = ordered_tokens([word for word in lower if word.box.left >= first.box.left])
        span = next((span for span in date_spans(text, blocked) if span.start == 0), None)
        covered = _span_tokens(tokens, span) if span is not None else []
        if not covered or span.dos_from != span.dos_to:
            return None
        date_box = covered[0].word.box
        if any(_overlap(date_box, other.box) >= _overlap(label, date_box) for other in others):
            return None
        return span, covered, lower
    return None


def _under_heading(
    hit: KeyHit, read: list[Token], words: list[Word], blocked: set[str]
) -> tuple[_Span, list[Token]] | None:
    """The date under a key that heads a table column, when the date read on its line (read) stands
    past other headings and belongs to one of them ('Date of Service  Status Change Date  Status
    Signed 01/03/2020' over '01/02/2020 9:45 am ...'). A key with a colon, or with anything but
    label words before the date, keeps the date on its line."""
    lines = group_lines(words)
    at = next((n for n, line in enumerate(lines) if set(hit.word_indexes) <= {word.index for word in line}), None)
    if at is None or not read:
        return None
    key_words = [word for word in lines[at] if word.index in set(hit.word_indexes)]
    others = [word for word in lines[at] if word.index not in set(hit.word_indexes)]
    label = union_boxes([word.box for word in key_words])
    height = max(label.height(), 1.0)
    end = min(token.word.box.left for token in read)
    between = [word for word in others if label.right - 0.3 * height <= word.box.left < end]
    if len(between) < 2 or any(ch.isdigit() or ch == ":" for word in key_words + between for ch in word.content):
        return None
    # Headings start with a capital; a sentence between the key and its date does not.
    if not all(word.content[:1].isupper() for word in between if word.content[:1].isalpha()):
        return None
    found = _date_under(label, others, lines[at + 1 : at + 3], blocked)
    return found[:2] if found is not None else None


def extract_box(hit: KeyHit, tier: str, blocked: set[str], words: list[Word] | None = None) -> DosHit:
    tokens, text = ordered_tokens(_reach(hit, words) if words else hit.value_words)
    blank = DosHit(key=hit.key, region=hit.region, sentence=text, tier=tier)
    positions = key_token_span(tokens, hit.word_indexes, hit.key)
    if positions is None:
        return blank
    header_row = tier == "weak" and bool(words) and _header_row(hit, words)
    max_gap = _MAX_GAP_WORDS if hit.key.strip().casefold() in _WEAK_LINE_KEYS else None
    picked = _pick(tokens, text, positions[0], positions[1], tier, blocked, header_row, max_gap)
    if picked is None:
        return blank
    span, score, source = picked
    covered = _span_tokens(tokens, span)
    if source == "same_line" and tier in _VISIT_TIERS and words:
        under = _under_heading(hit, covered, words, blocked)
        if under is not None:
            (span, covered), score, source = under, 0.8, "below"
    row = DosHit(
        key=hit.key,
        region=hit.region,
        sentence=text,
        tier=tier,
        value=span.value,
        dos_from=span.dos_from,
        dos_to=span.dos_to,
        score=score,
        accepted=True,
        source=source,
    )
    # The same date is often printed twice on a line ('(Order Date - 12/13/2023) (Collection Date - 12/13/2023)').
    row.value_at = [token.word for token in covered]
    return row


def _band_words(words: list[Word], page_h: float) -> dict[str, list[Word]]:
    bands: dict[str, list[Word]] = {"header": [], "footer": []}
    if page_h <= 0:
        return bands
    for word in words:
        frac = word.box.cy / page_h
        if frac <= HEADER_FRAC:
            bands["header"].append(word)
        elif frac >= 1.0 - FOOTER_FRAC:
            bands["footer"].append(word)
    return bands


def _segments(tokens: list[Token], line_h: float) -> list[list[Token]]:
    runs: list[list[Token]] = []
    for token in tokens:
        if runs and same_line(runs[-1][-1], token, line_h):
            runs[-1].append(token)
        else:
            runs.append([token])
    return runs


def extract_keyless(words: list[Word], page_h: float, blocked: set[str]) -> list[DosHit]:
    """Clear dates in the header/footer bands (one row per distinct date per band)."""
    line_h = median_height(words)
    rows: list[DosHit] = []
    for band, band_words in _band_words(words, page_h).items():
        tokens, text = ordered_tokens(band_words)
        seen: set[str] = set()
        for run in _segments(tokens, line_h):
            if any(token.text.strip(":,.").casefold() in _KEYLESS_NOISE for token in run):
                continue
            start, end = run[0].start, run[-1].end
            segment = text[start:end]
            # A month-name date in a banner ('Tuesday, September 24, 2024') is longer than
            # the usual header stamp, so the short-line cap does not apply to it.
            if len(run) > (24 if _MONTH_NAME.search(segment) else _KEYLESS_MAX_TOKENS):
                continue
            for span in date_spans(segment, blocked):
                if _TIME_AFTER.match(segment[span.end :]) or _FORM_DATE_LABEL.match(segment[span.end :]):
                    continue
                # 'Next appt 07/01/2025', 'Last seen 01/02/2024', 'Amended 07/25/2024', and
                # anywhere earlier on the line: 'Last Refill #90 tablet x4. 01/30/2026'
                if any(part in OTHER_TIME for part in _parts_of(segment[: span.start])):
                    continue
                window = segment[max(0, span.start - 14) : span.end + 14]
                if _PAGE_LABEL.search(window):
                    continue
                at = [
                    token.word for token in run
                    if token.start < start + span.end and token.end > start + span.start
                ]
                # A report's run date stacked over its page number ('March 5, 2026' over
                # 'Page 1' over 'Office Visit'): the day it was printed, on every page.
                if _page_label_below(at, words):
                    continue
                marker = canonical_date(span.dos_from) + "|" + canonical_date(span.dos_to)
                if marker in seen:
                    continue
                seen.add(marker)
                row = DosHit(
                    key="No Key Header" if band == "header" else "No Key Footer",
                    region=f"keyless_{band}",
                    sentence=segment,
                    tier="keyless",
                    value=span.value,
                    dos_from=span.dos_from,
                    dos_to=span.dos_to,
                    score=0.7,
                    accepted=True,
                    source="keyless_edge",
                )
                row.value_at = at
                rows.append(row)
    return rows


def _page_label_below(date_words: list[Word], words: list[Word]) -> bool:
    """A 'Page N' label printed on the line right under a date, across the date's width."""
    if not date_words:
        return False
    height = max(max(word.box.height() for word in date_words), 1.0)
    left = min(word.box.left for word in date_words) - 2.0 * height
    right = max(word.box.right for word in date_words) + 2.0 * height
    bottom = max(word.box.bottom for word in date_words)
    taken = {id(word) for word in date_words}
    under = [
        word for word in words
        if id(word) not in taken
        and -0.3 * height <= word.box.top - bottom <= 1.2 * height
        and word.box.right >= left and word.box.left <= right
    ]
    if not under:
        return False
    # Only the nearest line under the date ('Page 5', not 'Page 5' and 'Office Visit' mixed).
    first = min(word.box.cy for word in under)
    line = sorted((word for word in under if word.box.cy - first < 0.6 * height), key=lambda word: word.box.left)
    return bool(_PAGE_LABEL.search(" ".join(word.content for word in line)))


def _dob_values(hits: list[KeyHit]) -> set[str]:
    values: set[str] = set()
    for hit in hits:
        if hit.field != "dob" or not hit.trusted or not hit.value_text:
            continue
        value, _ = dob_nearest_date(hit.value_text, hit.key)
        if value:
            values.add(canonical_date(value))
    return values


def _best(rows: list[DosHit]) -> DosHit:
    counts: dict[str, int] = {}
    for row in rows:
        marker = canonical_date(row.dos_from)
        counts[marker] = counts.get(marker, 0) + 1
    return max(
        rows,
        key=lambda row: (counts[canonical_date(row.dos_from)], is_edge_region(row.region), row.score),
    )


def mark_selected(rows: list[DosHit]) -> list[DosHit]:
    """Pick one DOS per page. An admit and a discharge date on the page are both selected (the
    record summary makes them a range) and beat every other date; otherwise the best tier wins
    (service > admit alone > weak > keyless)."""
    accepted = [row for row in rows if row.accepted and row.value]
    if not accepted:
        return rows
    admits = [row for row in accepted if row.tier == "admit"]
    discharges = [row for row in accepted if row.tier == "discharge"]
    if admits and discharges:
        _best(admits).selected = True
        _best(discharges).selected = True
        return rows
    top = min(TIER_RANK.get(row.tier, 9) for row in accepted)
    pool = [row for row in accepted if TIER_RANK.get(row.tier, 9) == top]
    # A key that names the date of service itself beats the other service keys on the page
    # ('DOS: 11/19/2025' over lab 'Order Date' / 'Collection Date' lines, however many).
    pool = [row for row in pool if is_service_label(row.key)] or pool
    _best([row for row in pool if row.tier == "admit"] or pool).selected = True
    return rows


def is_service_label(key: str) -> bool:
    """A key that names the date of service itself: 'DOS', 'D.OS', 'Date of Service',
    'Service Date', 'Date/Time of Service', 'Admit Date/Date of Service' (not 'Service' alone)."""
    parts = _parts_of(key)
    if "".join(parts) == "dos":
        return True
    return "service" in parts and len(parts) > 1 and load_key_tiers("dos").get(key.strip().casefold()) == "service"


def prefer_service_label(log):
    """After a trained model's pick: on a page where the model accepted a row whose key names the
    date of service itself (is_service_label), the page's DOS is the best such row, not an order,
    collection or encounter date the model scored a little higher. Pages with an admit + discharge
    pair (pair_admit_discharge) keep that pair."""
    import pandas as pd

    if "model_selected" not in log.columns or "key" not in log.columns:
        return log
    dos = log[
        (log["field"] == "dos")
        & (log["model_selected"].astype(str) != "")
        & (log["is_placeholder"].astype(str) != "1")
    ]
    if dos.empty:
        return log
    yes = {"1", "True", "true", "1.0"}
    extracted = dos["rule_accepted"].astype(str).isin(yes) & (dos["value"].astype(str) != "")
    trusted = extracted & dos["model_accepted"].astype(str).isin(yes)
    labelled = dos["key"].astype(str).map(is_service_label)
    tier = dos["detail"].astype(str)
    score = pd.to_numeric(dos["model_score"], errors="coerce").fillna(0.0)
    for _, page in dos.groupby(["record_id", "file_name", "page_number"], sort=False):
        index = page.index
        if (extracted[index] & (tier[index] == "admit")).any() and (extracted[index] & (tier[index] == "discharge")).any():
            continue
        chosen = index[dos.loc[index, "model_selected"].astype(str).isin(yes)]
        if chosen.empty or labelled[chosen].any():
            continue
        candidates = index[trusted[index] & labelled[index]]
        if candidates.empty:
            continue
        keep = score[candidates].idxmax()
        log.loc[index, "model_selected"] = "0"
        log.loc[keep, "model_selected"] = "1"
    return log


EFFECTIVE_SOURCE = "effective_time"
COLLECTED_SOURCE = "collected_column"


def prefer_effective_time(log):
    """After a trained model's pick: on a page where the rules selected a note's 'Effective Date:'
    with its clock time (_effective_rows) or the date under a lab's collected column
    (_collected_rows), the model's pick gives way to it unless the model picked another service,
    admit or discharge date. The model was never trained on those rows, so a low score for them
    means nothing, while a generic 'Date' (a print footer) or a keyless date it would pick instead
    is no visit date."""
    if "model_selected" not in log.columns:
        return log
    yes = {"1", "True", "true", "1.0"}
    dos = log[(log["field"] == "dos") & (log["model_selected"].astype(str) != "")]
    effective = dos["rule_source"].astype(str).isin({EFFECTIVE_SOURCE, COLLECTED_SOURCE}) & dos["rule_selected"].astype(str).isin(yes)
    if not effective.any():
        return log
    picked = dos["model_selected"].astype(str).isin(yes)
    visit_tier = dos["detail"].astype(str).isin({"service", "admit", "discharge"}) & ~effective
    for _, page in dos.groupby(["record_id", "file_name", "page_number"], sort=False):
        index = page.index
        fill = index[effective[index]]
        if not len(fill) or (picked[index] & visit_tier[index]).any():
            continue
        log.loc[index, "model_selected"] = "0"
        log.loc[fill[:1], ["model_selected", "model_accepted"]] = "1"
    return log


def pair_admit_discharge(log):
    """After a trained model's pick: on a page with an extracted admit date and an extracted
    discharge date, the page's DOS is that pair (the model's best of each), never another date.

    The model takes one DOS per page, so without this an admit/discharge range never reaches the
    output. Pages without both keep the model's pick (a service date when there is one)."""
    import pandas as pd

    if "model_selected" not in log.columns:
        return log
    dos = log[
        (log["field"] == "dos")
        & (log["model_selected"].astype(str) != "")
        & (log["is_placeholder"].astype(str) != "1")
    ]
    if dos.empty:
        return log
    extracted = dos["rule_accepted"].astype(str).isin({"1", "True", "true"}) & (dos["value"].astype(str) != "")
    tier = dos["detail"].astype(str)
    score = pd.to_numeric(dos["model_score"], errors="coerce").fillna(0.0)
    for _, page in dos.groupby(["record_id", "file_name", "page_number"], sort=False):
        admits = page.index[extracted[page.index] & (tier[page.index] == "admit")]
        discharges = page.index[extracted[page.index] & (tier[page.index] == "discharge")]
        if admits.empty or discharges.empty:
            continue
        keep = [score[admits].idxmax(), score[discharges].idxmax()]
        log.loc[page.index, "model_selected"] = "0"
        log.loc[keep, "model_selected"] = "1"
        log.loc[keep, "model_accepted"] = "1"
    return log


def _note_label_rows(hits: list[KeyHit], words: list[Word], blocked: set[str]) -> list[DosHit]:
    """A note-type label of another field followed on its line by a date: the date of that
    note ('Progress Note: Bradley R Sellers, MD 07/24/2024'). Only same-line dates count."""
    rows = []
    for hit in hits:
        if hit.field == "dos" or not hit.trusted or not _NOTE_LABEL.search(hit.key):
            continue
        if other_time(hit, words):  # 'Next Office Visit 07/01/2025'
            continue
        row = extract_box(hit, "service", blocked, words)
        if row.accepted and row.source.startswith("same_line"):
            row.key = hit.key
            rows.append(linked(row, hit))
    return rows


def _title_date_rows(words: list[Word], blocked: set[str]) -> list[DosHit]:
    """A line that is only a note's title and its date ('Progress Notes 9/10/2024'): that note's
    date, as a weak row (any keyed service date on the page wins)."""
    rows: list[DosHit] = []
    done: set[tuple[int, ...]] = set()
    for word in words:
        if not word.content.casefold().startswith("progress"):
            continue
        height = max(word.box.height(), 1.0)
        line = sorted(
            (other for other in words if abs(other.box.cy - word.box.cy) < 0.6 * height),
            key=lambda other: other.box.left,
        )
        marker = tuple(other.index for other in line)
        if marker in done or line[0] is not word:
            continue
        done.add(marker)
        tokens, text = ordered_tokens(line)
        title = _TITLE_DATE.match(text)
        if not title:
            continue
        spans = date_spans(text, blocked)
        if len(spans) != 1 or spans[0].start != title.end() or text[spans[0].end :].strip(" .,"):
            continue
        span = spans[0]
        row = DosHit(
            key="Progress Notes",
            region="mid",
            sentence=text,
            tier="weak",
            value=span.value,
            dos_from=span.dos_from,
            dos_to=span.dos_to,
            score=0.85,
            accepted=True,
            source="title_line",
        )
        row.value_at = [token.word for token in _span_tokens(tokens, span)]
        rows.append(row)
    return rows


def _effective_rows(words: list[Word], blocked: set[str], page_h: float) -> list[DosHit]:
    """'Effective Date:' with a date and a clock time right after it (_EFFECTIVE_LABEL): the note's
    date, as a service row. Without the time it is no visit date (coverage, a policy)."""
    rows: list[DosHit] = []
    done: set[tuple[int, ...]] = set()
    for word in words:
        if not word.content.casefold().startswith("effective"):
            continue
        height = max(word.box.height(), 1.0)
        line = sorted(
            (other for other in words if abs(other.box.cy - word.box.cy) < 0.6 * height),
            key=lambda other: other.box.left,
        )
        marker = tuple(other.index for other in line)
        if marker in done:
            continue
        done.add(marker)
        tokens, text = ordered_tokens(line)
        for label in _EFFECTIVE_LABEL.finditer(text):
            span = next((span for span in date_spans(text, blocked) if span.start == label.end()), None)
            if span is None or span.dos_from != span.dos_to or not _CLOCK_AFTER.match(text[span.end :]):
                continue
            value_words = [token.word for token in _span_tokens(tokens, span)]
            key_words = [token.word for token in tokens if token.start >= label.start() and token.end <= label.end()]
            key_box = union_boxes([item.box for item in key_words]) or union_boxes([item.box for item in value_words])
            row = DosHit(
                key="Effective Date",
                region=region_of(key_box, union_boxes([item.box for item in value_words]), page_h),
                sentence=text,
                tier="service",
                value=span.value,
                dos_from=span.dos_from,
                dos_to=span.dos_to,
                score=0.9,
                accepted=True,
                source="effective_time",
            )
            row.value_at = value_words
            rows.append(row)
    return rows


# The other times of a specimen, printed beside the collected column in a lab report's header row.
_SPECIMEN_TIMES = ("ordered", "received", "recd", "resulted", "reported", "verified", "accessioned", "released")
_VISIT_TIERS = frozenset({"service", "admit", "discharge"})


def _like(word: str, target: str) -> bool:
    """The word printed as a heading (with a capital), or a misread of it by one letter ('VERIFZED')."""
    letters = re.sub(r"[^A-Za-z0-9]", "", word)
    if not letters[:1].isupper():
        return False
    part = letters.casefold()
    return part == target or (len(target) >= 7 and edit_distance(part, target) <= 1)


def _collected_label(line: list[Word], at: int) -> int | None:
    """Where a collected column's label that starts at line[at] ends: 'COLLECTED', or 'Collection' /
    'Collect' with 'Date' or 'Time' after it ('Collection Method' names no time)."""
    if not (_like(line[at].content, "collected") or _like(line[at].content, "collection") or _like(line[at].content, "collect")):
        return None
    end = at
    while end + 1 < len(line) and set(_parts_of(line[end + 1].content)) <= {"date", "time", "dt"} and end < at + 3:
        end += 1
    return end if end > at or _like(line[at].content, "collected") else None


def _collected_rows(words: list[Word], blocked: set[str], page_h: float) -> list[DosHit]:
    """The date under the collected column of a lab report's row of specimen times ('ORDERED
    COLLECTED  REC'D  RESULTED' over '9/04/24 1252  9/04/24 1053 ...'), as a service row: a lab's
    date of service is the day the specimen was collected."""
    rows: list[DosHit] = []
    lines = group_lines(words)
    for number, line in enumerate(lines):
        for at in range(len(line)):
            end = _collected_label(line, at)
            if end is None or any(ch.isdigit() for word in line for ch in word.content):
                continue
            others = [word for index, word in enumerate(line) if not at <= index <= end]
            if not any(_like(word.content, target) for word in others for target in _SPECIMEN_TIMES):
                continue
            label = union_boxes([word.box for word in line[at : end + 1]])
            found = _date_under(label, others, lines[number + 1 : number + 3], blocked)
            if found is None:
                continue
            span, covered, lower = found
            row = DosHit(
                key="Collected",
                region=region_of(label, union_boxes([token.word.box for token in covered]), page_h),
                sentence=" ".join(word.content for word in [*line, *lower]),
                tier="service",
                value=span.value,
                dos_from=span.dos_from,
                dos_to=span.dos_to,
                score=0.85,
                accepted=True,
                source=COLLECTED_SOURCE,
            )
            row.value_at = [token.word for token in covered]
            rows.append(row)
    return rows


def _value_indexes(row: DosHit) -> tuple[int, ...]:
    return tuple(sorted(word.index for word in getattr(row, "value_at", []) or []))


def _parts_of(text: str) -> list[str]:
    return re.findall(r"[a-z0-9]+", text.casefold())


def other_time(hit: KeyHit, words: list[Word]) -> bool:
    """The key says another time than this visit: a past / future / amended word printed in the
    key's own words ('Last-Visit Date') or among the two words right before it on its line
    ('Last Visit Date', 'Will Visit Date', 'was admitted', 'Planned Admit Date', 'Amended Date')."""
    span = set(hit.word_indexes)
    key_words = [word for word in words if word.index in span]
    if not key_words:
        return False
    key_parts = set(_parts_of(hit.key))
    if any(part in OTHER_TIME and part not in key_parts for word in key_words for part in _parts_of(word.content)):
        return True
    # The key's leftmost word, and its first word in reading order when the key runs onto a second
    # line ('Previous Visit' over 'Date & Time': 'Date' is leftmost, 'Visit' comes first).
    firsts = {
        first.index: first
        for first in (min(key_words, key=lambda word: word.box.left), min(key_words, key=lambda word: word.index))
    }
    return any(_other_time_before(first, span, words) for first in firsts.values())


def _other_time_before(first: Word, span: set[int], words: list[Word]) -> bool:
    """A past / future word among the two words right before `first` on its line, or 'Amended'
    right before it."""
    height = max(first.box.height(), 1.0)
    left_of = sorted(
        (
            word for word in words
            if word.index not in span
            and abs(word.box.cy - first.box.cy) < 0.6 * height
            and word.box.right <= first.box.left + 0.3 * height
        ),
        key=lambda word: word.box.right,
        reverse=True,
    )
    before: list[str] = []
    edge = first.box.left
    for word in left_of[:_OTHER_TIME_BEFORE]:
        # a wide gap, or the end of the previous sentence / label ('Patient was seen. Visit Date:')
        if edge - word.box.right > 3.0 * height or re.search(r"[.:;|]$", word.content.strip()):
            break
        before.extend(reversed(_parts_of(word.content)))
        edge = word.box.left
    # 'Amended' only right before the key ('Amended Date'); 'Amendment for Date of Service' is a DOS.
    return any(part in _PAST | _FUTURE for part in before[:_OTHER_TIME_BEFORE]) or any(
        part in _AMENDED for part in before[:1]
    )


def _first_date_after(word: Word, words: list[Word], reach: int, stop: set[int]) -> set[int]:
    """Word indexes of the first date in `word` or the `reach` words to its right on its line,
    up to the first word of `stop` (another DOS key: 'Amendment for DOS 06/12/2024' is a DOS)."""
    height = max(word.box.height(), 1.0)
    line = sorted(
        (other for other in words if abs(other.box.cy - word.box.cy) < 0.6 * height and other.box.left > word.box.left),
        key=lambda other: other.box.left,
    )[:reach]
    cut = next((position for position, other in enumerate(line) if other.index in stop), len(line))
    tokens, text = ordered_tokens([word, *line[:cut]])
    for span in date_spans(text, set()):
        covered = _span_tokens(tokens, span)
        if covered:
            return {token.word.index for token in covered}
    return set()


def other_time_dates(
    hits: list[KeyHit], words: list[Word], tiers: dict[str, str], blocked: set[str], dos_keys: set[int]
) -> set[int]:
    """Word indexes of every date that is not this visit's: the date each other-time key reads,
    and the first date after 'Amended' on its line (before any other DOS key, `dos_keys`)."""
    out: set[int] = set()
    for hit in hits:
        row = extract_box(hit, tiers.get(hit.key.strip().casefold(), "weak"), blocked, words)
        if row.accepted:
            out.update(_value_indexes(row))
    for word in words:
        if word.index not in dos_keys and any(part in _AMENDED for part in _parts_of(word.content)):
            out.update(_first_date_after(word, words, _AMENDED_REACH, dos_keys))
    return out


def drop_shared_values(rows: list[DosHit]) -> list[DosHit]:
    """One date read by two keys is one pair. A key on the date's own line owns it over one
    reading it from the line below ('Admit Date/Time:' over 'Disch: 9/25/2024'); keys chained
    on one line are one label ('Admit Date/Date of Service: 06/12/2024'), kept at its start."""
    claims: dict[tuple[int, ...], list[DosHit]] = {}
    for row in rows:
        at = _value_indexes(row)
        if row.accepted and at:
            claims.setdefault(at, []).append(row)
    for claimed in claims.values():
        if len(claimed) < 2:
            continue

        def rank(row: DosHit) -> tuple[int, float]:
            hit = getattr(row, "key_hit", None)
            return (not row.source.startswith("same_line"), hit.box.left if hit is not None else 0.0)

        keep = min(claimed, key=rank)
        for row in claimed:
            if row is not keep:
                row.accepted = False
                row.selected = False
                row.source = f"{row.source}_shared"
    return rows


def _table_cell(hit: KeyHit, words: list[Word]) -> bool:
    """A one-word key printed without a colon that repeats down its column is a table value, not
    a label: a problem list's Source column ('Encounter  01/27/2015' on row after row) holds the
    dates those problems were recorded, not this visit's. 'Encounter: 06/12/2024' stays a key.
    Only a service word that is not itself a date label: 'DOS' or 'Date' repeated row after row
    labels each row's own date, and admit / discharge words keep their pairing."""
    parts = _parts_of(hit.key)
    if len(parts) != 1 or len(hit.word_indexes) != 1:
        return False
    if load_key_tiers("dos").get(hit.key.strip().casefold()) != "service" or parts[0] in _DATE_WORDS:
        return False
    word = next((word for word in words if word.index == hit.word_indexes[0]), None)
    if word is None or ":" in word.content:
        return False
    height = max(word.box.height(), 1.0)
    after = sorted(
        (other for other in words if abs(other.box.cy - word.box.cy) < 0.6 * height and other.box.left > word.box.left),
        key=lambda other: other.box.left,
    )
    if after and after[0].content.startswith(":"):
        return False
    target = parts[0]
    max_dist = 1 if len(target) >= 6 else 0
    return any(
        other.index != word.index
        and abs(other.box.left - word.box.left) <= height
        and abs(other.box.cy - word.box.cy) >= 0.6 * height
        and edit_distance("".join(_parts_of(other.content)), target) <= max_dist
        for other in words
    )


def _column_qualified(hit: KeyHit, words: list[Word]) -> bool:
    """A bare 'Date' right after a problem list's column word ('Onset Date', 'Resolution Date'):
    that column's dates are other events, not this visit."""
    if _parts_of(hit.key) != ["date"]:
        return False
    key_words = [word for word in words if word.index in set(hit.word_indexes)]
    if not key_words:
        return False
    first = min(key_words, key=lambda word: word.box.left)
    height = max(first.box.height(), 1.0)
    left = [
        word for word in words
        if word.index not in set(hit.word_indexes)
        and abs(word.box.cy - first.box.cy) < 0.6 * height
        and 0 <= first.box.left - word.box.right <= 1.5 * height
    ]
    # The word before 'Date': inside the key's own OCR word ('Onset-Date'), else the word to its left.
    own = _parts_of(" ".join(word.content for word in key_words))[:-1]
    if own:
        before = own
    elif left:
        before = _parts_of(max(left, key=lambda word: word.box.right).content)
    else:
        return False
    return bool(before) and before[-1] in _COLUMN_WORDS


def _printed_after(hit: KeyHit, words: list[Word]) -> bool:
    """A key followed on its line by 'Printed' / 'Print' ('Date/Time Printed: 06/23/2026 06:11'):
    the day the page was printed, never its visit."""
    key_words = [word for word in words if word.index in set(hit.word_indexes)]
    if not key_words:
        return False
    last = max(key_words, key=lambda word: word.box.right)
    height = max(last.box.height(), 1.0)
    after = sorted(
        (
            word for word in words
            if word.index not in set(hit.word_indexes)
            and abs(word.box.cy - last.box.cy) < 0.6 * height
            and 0 <= word.box.left - last.box.right + 0.3 * height <= 3.0 * height
        ),
        key=lambda word: word.box.left,
    )[:2]
    key_parts = set(_parts_of(hit.key))
    tail = [part for part in _parts_of(last.content) if part not in key_parts]
    return any(part in {"print", "printed"} for part in tail + [p for word in after for p in _parts_of(word.content)])


def _other_section(hit: KeyHit, words: list[Word]) -> bool:
    """A key printed right under a short section title of another event ('AVS Reports' over a
    'Date/Time' column, 'All Scans' over 'Documents — Encounter', 'Previous Visit' over 'Date &
    Time'): its dates are those reports', scans' or visits', not this visit's."""
    key_words = [word for word in words if word.index in set(hit.word_indexes)]
    if not key_words:
        return False
    top = min(key_words, key=lambda word: word.box.top)
    height = max(top.box.height(), 1.0)
    left = min(word.box.left for word in key_words) - 3.0 * height
    right = max(word.box.right for word in key_words) + 3.0 * height
    above = [
        word for word in words
        if word.index not in set(hit.word_indexes)
        and 0.6 * height < top.box.cy - word.box.cy < 2.2 * height
        and word.box.right >= left and word.box.left <= right
    ]
    if not above:
        return False
    # Only the nearest line above, and only a title (a few words), not a line of text.
    nearest = max(word.box.cy for word in above)
    line = sorted((word for word in above if nearest - word.box.cy < 0.6 * height), key=lambda word: word.box.left)
    if len(line) > _SECTION_WORDS:
        return False
    return bool(_OTHER_SECTION.search(" ".join(word.content for word in line)))


def extract_page(hits: list[KeyHit], words: list[Word], page_h: float, dob_rows: list | None = None) -> list[DosHit]:
    """Keyed DOS rows (all tiers), keyless header/footer dates only if none accepted. Keys that say
    another time than this visit give no row, and their dates (and amended dates) are no one's.
    A key that is a table's repeated cell value (_table_cell) gives no row either."""
    tiers = load_key_tiers("dos")
    # The page's DOB is never its DOS: every DOB the DOB step accepted (at a key, apart from its key,
    # keyless), or the DOB keys' own dates when it accepted none.
    blocked = {
        canonical_date(row.value) for row in dob_rows or [] if getattr(row, "accepted", False) and row.value
    } or _dob_values(hits)
    cells = {
        id(hit) for hit in hits
        if hit.field == "dos" and (_table_cell(hit, words) or _column_qualified(hit, words))
    }
    dos_hits = [hit for hit in hits if hit.field == "dos" and id(hit) not in cells]
    elsewhere = [
        hit for hit in dos_hits
        if other_time(hit, words) or _other_section(hit, words) or "".join(_parts_of(hit.key)) in _STAMP_KEYS
        or _printed_after(hit, words)
    ]
    skip = {id(hit) for hit in elsewhere} | cells
    dos_keys = {index for hit in dos_hits if id(hit) not in skip for index in hit.word_indexes}
    excluded = other_time_dates(elsewhere, words, tiers, blocked, dos_keys)
    rows = [
        linked(extract_box(hit, tiers.get(hit.key.strip().casefold(), "weak"), blocked, words), hit)
        for hit in trusted_field_hits(hits, "dos")
        if id(hit) not in skip
    ]
    rows = drop_shared_values(
        rows + _note_label_rows(hits, words, blocked) + _title_date_rows(words, blocked)
        + _effective_rows(words, blocked, page_h)
    )
    rows = [row for row in rows if not excluded.intersection(_value_indexes(row))]
    if not any(row.accepted and row.tier in _VISIT_TIERS for row in rows):
        rows.extend(_collected_rows(words, blocked, page_h))
    if not any(row.accepted for row in rows):
        rows.extend(
            row for row in extract_keyless(words, page_h, blocked)
            if not excluded.intersection(_value_indexes(row))
        )
    return mark_selected(rows)
