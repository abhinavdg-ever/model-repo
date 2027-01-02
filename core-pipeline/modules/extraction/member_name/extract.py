"""Read the member (patient) name next to a name key, or keyless beside DOB/ID in header/footer.

Rules from Data/examp/mname.csv:
  - Words are read in raw OCR order (sorting by line position interleaves lines).
  - Value is the name as printed ("Smith, John E", "SMITH, Jane J", "Smith John Jr."),
    minus leading titles (MR./MRS./MS./DR.) and quoted nicknames ("Russ").
  - Keyed: name right after the key on its line, else the column-aligned name just below
    (table headers). Keyed "Last + initial" ("Smith J") is allowed. Mid-page keyed names
    need NER support.
  - The name stops at a line end, a digit, "(", a word ending in ":", a word that belongs
    to another key on the page ("Smith John | Admil Dale"), or a word that is never part of
    a name (Util/not_name_words.txt: "John Smith Provider" -> "John Smith").
  - Last Name + First Name keys on one page combine into one name.
  - Insured Name only wins when no patient-type key gave a name.
  - Keyless (header/footer only, beside a DOB/ID key): the name must sit right before the
    anchor on its line, or be NER-backed; provider names (credential after, "by:"/"Dr"
    before) and clinic/header words are rejected.
  - Keyless running header: the name that starts a header line with 'Page N' and a date.
  - Keyless print stamp in the header or footer: the name printed right before 'Printed at / on / by'
    ('Smith, John A Printed at 1/2/2025'), or on the header line right above a stamp that
    starts its own line. A name after the stamp is the user who printed the page.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from ..electronic_signature.extract import is_credential
from ..member_dob.extract import is_birth_date, page_dates, person_cover
from ..member_id.extract import is_member_id_value
from ..util.keys import KeyHit, linked
from ..util.names import is_not_name
from ..util.model import predict
from ..util.geometry import (
    FOOTER_FRAC,
    HEADER_FRAC,
    KEYLESS_BAND_FRAC,
    boxes_overlap,
    is_edge_region,
    edge_band,
    median_height,
    region_priority,
    union_boxes,
)
from ..util.dates import _MONTH, find_dates
from ..util.mentions import FORM_DETAIL, PRINT_SOURCE
from ..util.tokens import Token, edit_distance, key_token_span, ordered_tokens, same_line, spaced
from ..util.window import expand_for_key, words_in_box

LABELS = ["person"]
_NAME_WORD = re.compile(r"^[A-Z][A-Za-z'\-]*\.?$")
_MAX_CORE = 4
_NER_MIN = 0.5
_PAGE_NUMBER = re.compile(r"#?\d{1,3}")

# Keyless name zones — same independent maxes as keyed header/footer tracks.
KEYLESS_TOP_FRAC = HEADER_FRAC
KEYLESS_BOTTOM_FRAC = FOOTER_FRAC
ANCHOR_FIELDS = frozenset({"dob", "member_id"})

_TITLES = frozenset({"mr", "mrs", "ms", "miss", "mx", "dr"})
_SUFFIXES = frozenset({"jr", "sr", "ii", "iii", "iv"})
_CONNECTORS = frozenset({":", "-", "–", "|", "#", "="})
_QUOTES = "\"'“”‘’("
_SPLIT_KEYS = {"last name": "last", "first name": "first"}
_INSURED_KEYS = frozenset({"insured name"})
_PROVIDER_BEFORE = frozenset(
    {"by", "provider", "physician", "dr", "pcp", "attending", "author", "signed", "seen", "director"}
)

_NOT_NAME = frozenset(
    {
        # labels / demographics
        "patient", "name", "ptnt", "pt", "the", "dob", "mrn", "date", "birth", "male",
        "female", "legal", "account", "acct", "record", "number", "member", "chart",
        "policy", "insurance", "insured", "id", "demographics", "gender", "identity",
        "admit", "discharge", "phone", "sex", "age", "page", "refer", "doctor", "visit",
        "note", "notes", "of", "and", "for", "a", "an", "preferred", "fin", "har",
        "location", "position", "time", "status", "information", "service", "document",
        "primary", "care", "office", "perform", "auth", "result", "verified", "client",
        "data", "first", "last", "middle", "ssn", "address", "city", "state", "zip",
        # clinic / header words
        "dermatology", "surgery", "skin", "allied", "clinic", "center", "centre",
        "hospital", "health", "medical", "medicine", "associates", "group", "eye", "eyes",
        "family", "practice", "services", "imaging", "radiology", "laboratory", "lab",
        "pharmacy", "university", "institute", "physicians", "specialists", "orthopedics",
        "pediatrics", "cardiology", "oncology", "urology", "neurology", "internal",
        "urgent", "northeast", "ohio", "summa", "fax", "from", "www", "com",
        # document words
        "encounter", "progress", "report", "summary", "history", "assessment", "plan",
        "impression", "chief", "complaint", "reason", "preview", "printed", "prin",
        "subjective", "objective", "exam", "xr", "ct", "mri", "dsc", "pms",
        "right", "left", "bilateral", "chest", "ribs", "views", "view", "include", "lung",
        "spine", "knee", "hip", "shoulder", "ankle", "wrist", "contrast", "without", "with",
        # time words
        "am", "pm", "pdt", "edt", "est", "pst", "cst", "cdt",
        "january", "february", "march", "april", "may", "june", "july", "august",
        "september", "october", "november", "december", "jan", "feb", "mar", "apr",
        "jun", "jul", "aug", "sep", "sept", "oct", "nov", "dec",
        "monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday",
    }
)


@dataclass
class NameHit:
    key: str
    region: str
    sentence: str
    scale: str = ""
    ner_text: str = ""
    value: str = ""
    score: float = 0.0
    accepted: bool = False
    selected: bool = False
    source: str = "ner"
    key_hit: KeyHit | None = field(default=None, repr=False, compare=False)
    # Read at a form's 'Print Name' label: whoever filled in the form (see _at_form_label).
    form: bool = False


@dataclass
class _Parsed:
    first: int
    last: int
    core: list[str]
    credential_after: bool


def _all_caps(text: str) -> bool:
    letters = re.sub(r"[^A-Za-z]", "", text)
    return len(letters) >= 2 and letters.isupper()


def _title_case(text: str) -> bool:
    letters = re.sub(r"[^A-Za-z]", "", text)
    return len(letters) >= 2 and not letters.isupper()


def _is_name_word(text: str) -> bool:
    if not _NAME_WORD.match(text):
        return False
    bare = text.rstrip(".")
    if len(bare) == 1:
        return True
    return bare.casefold() not in _NOT_NAME and not is_not_name(bare) and not is_credential(text)


def _parse(
    tokens: list[Token],
    start: int,
    line_h: float,
    stops: set[int],
    *,
    allow_initial: bool,
    min_full: int = 2,
) -> _Parsed | None:
    """Printed member name starting at tokens[start] (leading titles skipped)."""
    index = start
    while index < len(tokens) and tokens[index].text.strip(",;.").casefold() in _TITLES:
        index += 1
    first = index
    core: list[str] = []
    last: int | None = None
    while index < len(tokens) and index not in stops:
        token = tokens[index]
        if last is not None and not same_line(tokens[index - 1], token, line_h):
            break
        raw = token.text
        if raw[:1] in _QUOTES or raw.rstrip(",;").endswith(":"):
            break
        stripped = raw.strip(",;")
        if core and stripped.rstrip(".").casefold() in _SUFFIXES:
            last = index
            index += 1
            break
        if not _is_name_word(stripped) or len(core) >= _MAX_CORE:
            break
        if len(core) >= 2 and _title_case(core[-1]) and _all_caps(stripped):
            # 'John Allen SMITH' ends the name; 'Smith Jane ANO SHIN ...' is a caps heading.
            following = tokens[index + 1] if index + 1 < len(tokens) else None
            if (
                following is not None
                and same_line(token, following, line_h)
                and _all_caps(following.text.strip(",;"))
                and _is_name_word(following.text.strip(",;"))
            ):
                break
        core.append(stripped)
        last = index
        index += 1
    if last is None:
        return None
    full = sum(1 for word in core if len(word.rstrip(".")) >= 2)
    if full < min_full and not (allow_initial and full == 1 and len(core) >= 2):
        return None
    credential_after = (
        index < len(tokens)
        and same_line(tokens[index - 1], tokens[index], line_h)
        and is_credential(tokens[index].text)
    )
    return _Parsed(first=first, last=last, core=core, credential_after=credential_after)


def _printed(tokens: list[Token], parsed: _Parsed, text: str) -> str:
    return spaced(text[tokens[parsed.first].start : tokens[parsed.last].end]).strip(" ,;:")


def _stop_positions(tokens: list[Token], hits: list[KeyHit], skip: KeyHit | None) -> set[int]:
    """Token positions spelling any other key on the page."""
    present = {token.word.index for token in tokens}
    stops: set[int] = set()
    for other in hits:
        if other is skip or not present.intersection(other.word_indexes):
            continue
        span = key_token_span(tokens, other.word_indexes, other.key)
        if span is not None:
            stops.update(range(span[0], span[1] + 1))
    return stops


def _ner_support(raws: list[dict], start: int, end: int) -> tuple[str, float]:
    """Best person span covering most of [start, end) ('Smith Jane ANO' ≠ 'ANO SHIN')."""
    best_text, best_score = "", 0.0
    for raw in raws:
        raw_start, raw_end = raw.get("start"), raw.get("end")
        if not isinstance(raw_start, int) or not isinstance(raw_end, int):
            continue
        overlap = min(end, raw_end) - max(start, raw_start)
        union = max(end, raw_end) - min(start, raw_start)
        score = float(raw.get("score") or 0)
        if union > 0 and overlap / union >= 0.5 and score > best_score:
            best_text, best_score = str(raw.get("text") or ""), score
    return best_text, best_score


def _same_row(left: Token, right: Token, line_h: float) -> bool:
    """Right token is on the left token's row (any gap: tabbed key/value)."""
    return (
        abs(left.word.box.cy - right.word.box.cy) <= 0.6 * line_h
        and right.word.box.left >= left.word.box.left
    )


def _row_start(tokens: list[Token], key_last: int, stops: set[int], line_h: float) -> int | None:
    """Nearest token right of the key on its row (stacked key columns read out of order)."""
    key_box = tokens[key_last].word.box
    row = sorted(
        (token.word.box.left, pos)
        for pos, token in enumerate(tokens)
        if pos != key_last
        and abs(token.word.box.cy - key_box.cy) <= 0.6 * line_h
        and token.word.box.left >= key_box.right - 1
        and token.text not in _CONNECTORS
    )
    if not row or row[0][1] in stops:
        return None
    return row[0][1]


def _below_starts(tokens: list[Token], key_first: int, key_last: int, line_h: float) -> list[int]:
    """Leftmost token in the key's column on each line just below it, nearest line first
    (a centred header sits over the middle of its value: 'Name' over 'Smith Jane')."""
    key_left = tokens[key_first].word.box.left
    key_right = tokens[key_last].word.box.right
    key_bottom = max(tokens[pos].word.box.bottom for pos in range(key_first, key_last + 1))
    best: dict[int, tuple[float, int]] = {}
    for pos, token in enumerate(tokens):
        box = token.word.box
        if box.top <= key_bottom - 0.3 * line_h or box.top - key_bottom > 3.0 * line_h:
            continue
        if box.right < key_left - line_h or box.left > key_right + 2.0 * line_h:
            continue
        line = round((box.top - key_bottom) / line_h)
        rank = (box.left, pos)
        if line not in best or rank < best[line]:
            best[line] = rank
    return [best[line][1] for line in sorted(best)]


def extract_box(hit: KeyHit, hits: list[KeyHit] | None = None) -> NameHit:
    """One name key → the printed name right after it (or just below it)."""
    scale = f"{expand_for_key(hit.key):g}x"
    tokens, text = ordered_tokens(hit.value_words)
    blank = NameHit(key=hit.key, region=hit.region, sentence=text, scale=scale)
    span = key_token_span(tokens, hit.word_indexes, hit.key)
    if span is None:
        return blank
    key_first, key_last = span
    line_h = median_height([token.word for token in tokens])
    stops = _stop_positions(tokens, hits or [], hit)
    split = hit.key.strip().casefold() in _SPLIT_KEYS
    min_full = 1 if split else 2

    start = key_last + 1
    while start < len(tokens) and tokens[start].text in _CONNECTORS:
        start += 1
    def parse_at(pos: int | None) -> _Parsed | None:
        if pos is None:
            return None
        found = _parse(tokens, pos, line_h, stops, allow_initial=True, min_full=min_full)
        return None if found is None or found.credential_after else found

    parsed = None
    source, geometry = "after_key", 0.92
    if start < len(tokens) and _same_row(tokens[key_last], tokens[start], line_h):
        parsed = parse_at(start)
    if parsed is None:
        parsed = parse_at(_row_start(tokens, key_last, stops, line_h))
    if parsed is None:
        source, geometry = "below_key", 0.8
        for below in _below_starts(tokens, key_first, key_last, line_h):
            parsed = parse_at(below)
            if parsed is not None:
                break
    if parsed is None:
        return blank
    if split:
        parsed = _Parsed(parsed.first, parsed.first, parsed.core[:1], False)

    value = _printed(tokens, parsed, text)
    raws = predict(text, LABELS)
    ner_text, ner_score = _ner_support(raws, tokens[parsed.first].start, tokens[parsed.last].end)
    if source == "below_key" and not is_edge_region(hit.region) and ner_score <= 0 and not split:
        return blank
    return NameHit(
        key=hit.key,
        region=hit.region,
        sentence=text,
        scale=scale,
        ner_text=ner_text or value,
        value=value,
        score=round(max(ner_score, geometry), 4),
        accepted=True,
        source="split_part" if split else source,
    )


def _word_before(tokens: list[Token], first: int) -> str:
    """The word printed right before tokens[first], past a colon or comma token ('Director:' is
    read as 'Director' and ':'), lowercased and without punctuation."""
    at = first - 1
    while at >= 0 and not tokens[at].text.strip(":,.;-"):
        at -= 1
    return tokens[at].text.strip(":,.").casefold() if at >= 0 else ""


def _anchor_zone(cy: float, page_h: float) -> str | None:
    """Keyless only in header/footer max bands. Mid is out of scope."""
    if page_h <= 0:
        return None
    frac = cy / page_h
    if frac <= KEYLESS_TOP_FRAC:
        return "keyless_header"
    if frac >= 1.0 - KEYLESS_BOTTOM_FRAC:
        return "keyless_footer"
    return None


def keyless_band(anchor: KeyHit, page_w: float, page_h: float) -> tuple[float, float, float, float]:
    """±KEYLESS_BAND_FRAC page height around the key, full page width horizontally."""
    pad_y = KEYLESS_BAND_FRAC * page_h if page_h else 8.0
    left = 0.0
    right = page_w if page_w else anchor.box.right + 200.0
    top = max(0.0, anchor.box.top - pad_y)
    bottom = min(page_h, anchor.box.bottom + pad_y) if page_h else anchor.box.bottom + pad_y
    return left, top, right, bottom


def extract_keyless(
    anchor: KeyHit,
    words,
    page_w: float,
    page_h: float,
    hits: list[KeyHit] | None = None,
) -> NameHit | None:
    """Name with no name key: beside a DOB/ID anchor that sits in the header/footer."""
    if not anchor.trusted or anchor.field not in ANCHOR_FIELDS:
        return None
    zone = _anchor_zone(anchor.box.cy, page_h)
    if zone is None:
        return None
    band_words = words_in_box(words, keyless_band(anchor, page_w, page_h))
    tokens, text = ordered_tokens(band_words)
    label = f"near:{anchor.key}"
    pct = f"±{KEYLESS_BAND_FRAC * 100:g}%"
    if not tokens:
        return None
    span = key_token_span(tokens, anchor.word_indexes, anchor.key)
    if span is None:
        return None
    anchor_first = span[0]
    line_h = median_height([token.word for token in tokens])
    stops = _stop_positions(tokens, hits or [], None) | set(range(span[0], span[1] + 1))
    raws = predict(text, LABELS)
    anchor_cy = tokens[anchor_first].word.box.cy

    best: tuple[tuple, _Parsed, str, float] | None = None
    for start in range(len(tokens)):
        if start in stops:
            continue
        parsed = _parse(tokens, start, line_h, stops, allow_initial=False)
        if parsed is None or parsed.credential_after:
            continue
        before = _word_before(tokens, parsed.first)
        if before in _PROVIDER_BEFORE:
            continue
        ner_text, ner_score = _ner_support(raws, tokens[parsed.first].start, tokens[parsed.last].end)
        same_row = abs(tokens[parsed.last].word.box.cy - anchor_cy) <= 0.6 * line_h
        # Words of other lines read in between ('John V Mary Jones, D.O. DOB') don't count.
        between = sum(
            1 for token in tokens[parsed.last + 1 : anchor_first]
            if abs(token.word.box.cy - anchor_cy) <= 0.6 * line_h
        ) if parsed.last < anchor_first else -1
        adjacent = same_row and 0 <= between <= 2
        if not adjacent and ner_score < _NER_MIN:
            continue
        rank = (
            adjacent,
            same_row,
            round(ner_score, 2),
            -abs(tokens[parsed.last].word.box.cy - anchor_cy),
            len(parsed.core),
        )
        if best is None or rank > best[0]:
            best = (rank, parsed, ner_text, ner_score)
    if best is None:
        return NameHit(key=label, region=zone, sentence=text, scale=pct, source="keyless")
    rank, parsed, ner_text, ner_score = best
    value = _printed(tokens, parsed, text)
    return NameHit(
        key=label,
        region=zone,
        sentence=text,
        scale=pct,
        ner_text=ner_text or value,
        value=value,
        score=round(max(ner_score, 0.85 if rank[0] else 0.0), 4),
        accepted=True,
        source="keyless_adjacent" if rank[0] else "keyless_ner",
    )


def extract_running_header(words, page_h: float, hits: list[KeyHit]) -> NameHit | None:
    """A printed record's running header: the name that starts the header line holding a
    'Page N' label and a date ('Jane S Smith DD 04/01/2024 Page #3')."""
    text_box = union_boxes([word.box for word in words])
    for at, word in enumerate(words[:-1]):
        if word.content.strip(":").casefold() != "page" or not _PAGE_NUMBER.fullmatch(words[at + 1].content):
            continue
        if edge_band(word.box, page_h, text_box) != "header":
            continue
        height = max(word.box.height(), 1.0)
        line = sorted(
            (other for other in words if abs(other.box.cy - word.box.cy) < 0.6 * height),
            key=lambda other: other.box.left,
        )
        tokens, text = ordered_tokens(line)
        if not tokens or not find_dates(text):
            continue
        stops = _stop_positions(tokens, hits, None)
        parsed = _parse(tokens, 0, median_height(line), stops, allow_initial=True)
        if parsed is None or parsed.first != 0 or parsed.credential_after:
            continue
        value = _printed(tokens, parsed, text)
        return NameHit(
            key="near:Page",
            region="keyless_header",
            sentence=text,
            ner_text=value,
            value=value,
            score=0.8,
            accepted=True,
            source="keyless_running_header",
        )
    return None


_LINE_LABEL = re.compile(r"(?i)^(mrn|dob|acct|account|page|ssn|patient|name|id|pt|ptnt)$")
# 'Exam Name: US Retroperitoneum' names an exam, not the patient.
_NOT_PATIENT_LABEL_BEFORE = frozenset(
    {"exam", "test", "procedure", "study", "order", "facility", "provider", "doctor", "specimen"}
)
# A street address ('800 E. DAWSON TYLER 1612 TX 75701') is not a demographic strip.
_ADDRESS = re.compile(r"\b\d{2,6}\s+[NSEW]\.?\s+[A-Z]|\b[A-Z]{2}\s+\d{5}(?:-\d{4})?\b")
_PERSON_SCORE = 0.5


_LAST_FIRST = re.compile(r"^\s*([A-Za-z][A-Za-z'-]*)\s*,\s*([A-Za-z].*?)\s*$")


def _reads_as_person(value: str) -> bool:
    """GLiNER finds a person covering most of the value ('Collected By', an exam name: no). A 'Last, First M' name is
    also tried as 'First M Last' (2027-01-02, user: a footer strip 'Last, First M (MM/DD/YYYY) Page 2/7' not read):
    the model splits the comma form into two weak spans but reads the same name in speaking order."""
    flipped = _LAST_FIRST.match(value)
    forms = [value] + ([f"{flipped.group(2)} {flipped.group(1)}"] if flipped else [])
    for form in forms:
        letters = len(re.sub(r"[^A-Za-z]", "", form))
        for raw in predict(form, LABELS):
            found = len(re.sub(r"[^A-Za-z]", "", raw["text"]))
            if raw["score"] >= _PERSON_SCORE and letters and found >= 0.6 * letters:
                return True
    return False

# The close of a bracketed record number after the name ('Smith John (MRN 12345678)'), even when
# OCR misreads the label ('Smith. John Ear.1234567)').
_ID_CLOSE = re.compile(r"\d{5,}\)$")


def _line_groups(words, page_h: float) -> list[tuple[str, list]]:
    """Header and footer lines, top to bottom within each band."""
    if not words or page_h <= 0:
        return []
    text_box = union_boxes([word.box for word in words])
    height = median_height(words)
    bands: dict[str, list] = {"header": [], "footer": []}
    for word in words:
        band = edge_band(word.box, page_h, text_box)
        if band:
            bands[band].append(word)
    grouped: list[tuple[str, list]] = []
    for band, band_words in bands.items():
        band_words.sort(key=lambda word: (round(word.box.cy / max(height, 1.0)), word.box.left))
        current: list = []
        for word in band_words:
            if current and abs(word.box.cy - current[-1].box.cy) > 0.6 * height:
                grouped.append((band, sorted(current, key=lambda item: item.box.left)))
                current = []
            current.append(word)
        if current:
            grouped.append((band, sorted(current, key=lambda item: item.box.left)))
    return grouped


def _born_after(tokens: list[Token], parsed: _Parsed, births: set[int], text: str) -> bool:
    """The name is printed right before a birth date ('2 JaneSmith 01/02/1950') and the person
    model reads it as a person (a procedure line 'Hip Replacement 04/04/2018' is not one)."""
    if parsed.last + 1 not in births:
        return False
    raws = predict(spaced(text), LABELS)
    start = len(spaced(text[: tokens[parsed.first].start]))
    end = len(spaced(text[: tokens[parsed.last].end]))
    return _ner_support(raws, start, end)[1] >= _NER_MIN


def extract_edge_lines(words, page_h: float, hits: list[KeyHit]) -> list[NameHit]:
    """A header or footer line that is a demographic strip: a person name next to a date,
    an id, or a label (MRN, DOB, Page), and no credential on the line (that is a provider).
    A label counts only as printed ('Patient', 'MRN:'), not inside prose ('the patient and I').
    With no label or id, a person name right before a birth date ('2 JaneSmith 01/02/1950')."""
    found: list[NameHit] = []
    dates_on_page = page_dates(words)
    for band, line in _line_groups(words, page_h):
        if any(is_credential(word.content) for word in line):
            continue
        tokens, text = ordered_tokens(line)
        if not tokens or _ADDRESS.search(text):
            continue
        labels = [
            token
            for at, token in enumerate(tokens)
            if (
                _LINE_LABEL.fullmatch(token.text.strip(":#."))
                and not token.text[:1].islower()
                and not (at and tokens[at - 1].text.strip(":,.").casefold() in _NOT_PATIENT_LABEL_BEFORE)
            )
            or _ID_CLOSE.search(token.text)
        ]
        dated = bool(find_dates(text))
        numbered = [token for token in tokens if is_member_id_value(token.text)]
        births = {
            index for index, token in enumerate(tokens)
            if (match := next(iter(find_dates(token.text)), None)) and is_birth_date(match.group(1), dates_on_page)
        }
        anchored = bool(labels) or (dated and bool(numbered))
        if not anchored and not births:
            continue
        anchors = {id(token) for token in labels + numbered}
        anchor_at = [index for index, token in enumerate(tokens) if id(token) in anchors]
        stops = _stop_positions(tokens, hits, None)
        line_h = median_height(line)
        best: tuple[int, _Parsed] | None = None
        for start in range(len(tokens)):
            parsed = _parse(tokens, start, line_h, stops, allow_initial=True)
            if parsed is None or parsed.credential_after:
                continue
            before = _word_before(tokens, parsed.first)
            if before in _PROVIDER_BEFORE:
                continue
            if anchor_at:
                distance = min(abs(parsed.last - index) for index in anchor_at)
            elif _born_after(tokens, parsed, births, text):
                distance = 1
            else:
                continue
            if distance > 4:
                continue
            if best is None or distance < best[0]:
                best = (distance, parsed)
        if best is None:
            continue
        parsed = best[1]
        value = _printed(tokens, parsed, text)
        if not _reads_as_person(value):
            continue
        found.append(
            NameHit(
                key="near:header" if band == "header" else "near:footer",
                region=f"keyless_{band}",
                sentence=text,
                ner_text=value,
                value=value,
                score=0.84,
                accepted=True,
                source="edge_line",
            )
        )
    return found


_PRINT_WORDS = frozenset({"print", "prints", "printed", "printout", "reprinted"})
# Words one or two letters from 'printed' that are words of their own.
_NOT_PRINTED = frozenset({"painted", "pointed", "pained", "primed", "priced", "prided", "pinned", "planted"})
_STAMP_AFTER = re.compile(r"(?i)^(?:by|at|on|date|dt|time|date/time|:.*|\d.*)$")
# What may stand between the name and the stamp: a record number with its label ('(MRN 123456)',
# '(MR # 12345678901)') and the stamp's own 'Date'.
_BEFORE_STAMP = re.compile(r"(?i)^[(\[]?(?:mrn|mr|fin|acct|account|id|no|date|date/time|last|#|[a-z#]{0,4}\d{4,}|\W+)\W*$")
# Staff named by their part in the record, besides _PROVIDER_BEFORE.
_STAFF_BEFORE = frozenset(
    {"reviewed", "approved", "verified", "entered", "performed", "user", "staff", "nurse", "tech",
     "technologist", "technician", "interpreter", "consultant", "surgeon", "scribe", "clinician"}
)
_STAMP_ONLY = re.compile(
    rf"(?i)^(?:by|at|on|date|dt|time|page|of|am|pm|[a-z]?[ecmp][sd]t|{_MONTH}|[\W\d]+|\d[\d/:.,-]*(?:am|pm)?)\W*$"
)


# Share of a printed name the person model must read as a person (spans on both sides of a comma).
_PERSON_COVER = 0.7


def _is_print_word(text: str) -> bool:
    """'Printed', 'Print' and their OCR misreads ('Pninted', 'Pnnted', 'Prinled', 'Printeo')."""
    word = re.sub(r"[^a-z]", "", text.casefold())
    if word in _PRINT_WORDS or word.startswith("printed"):
        return True
    return word[:1] == "p" and 6 <= len(word) <= 8 and word not in _NOT_PRINTED and edit_distance(word, "printed") <= 2


def _stamp_at(tokens: list[Token], text: str) -> int | None:
    """Where a print stamp starts in a line: the print word with 'by', 'at', 'on', 'date' or a
    number right after it. 'Print Name' on a form and the word in a sentence are no stamp."""
    for index, token in enumerate(tokens):
        if not _is_print_word(token.text):
            continue
        after = tokens[index + 1].text if index + 1 < len(tokens) else ""
        if _STAMP_AFTER.match(after) or (find_dates(text[token.end :]) and token.text.casefold().startswith("printed")):
            return index
    return None


def _name_ending(tokens: list[Token], end: int, text: str, line_h: float, hits: list[KeyHit]) -> _Parsed | None:
    """The longest person name whose last word is tokens[end], backed by the person model; never a
    provider's or a staff member's."""
    # The word after the name can look like a name word too ('Pninted').
    stops = _stop_positions(tokens, hits, None) | {end + 1}
    for start in range(max(0, end - _MAX_CORE), end):
        parsed = _parse(tokens, start, line_h, stops, allow_initial=False)
        if parsed is None or parsed.last != end or parsed.credential_after:
            continue
        before = _word_before(tokens, parsed.first)
        if before in _PROVIDER_BEFORE or before in _STAFF_BEFORE or is_credential(before.upper()):
            continue
        # The name is judged by itself: a misread stamp after it ('Pnnted') confuses the model.
        name = spaced(_printed(tokens, parsed, text))
        if person_cover(predict(name, LABELS), 0, len(name)) >= _PERSON_COVER:
            return parsed
    return None


def extract_print_lines(words, page_h: float, hits: list[KeyHit]) -> list[NameHit]:
    """The person whose record was printed, from a print stamp in the header or footer: the name
    right before the stamp on its line (a record number may stand between), or the name that ends the
    header line right above a stamp printed on a line of its own."""
    found: list[NameHit] = []
    lines = _line_groups(words, page_h)
    for at, (band, line) in enumerate(lines):
        tokens, text = ordered_tokens(line)
        stamp = _stamp_at(tokens, text)
        if stamp is None:
            continue
        end = stamp - 1
        while end >= 0 and _BEFORE_STAMP.match(tokens[end].text):
            end -= 1
        if end < 0 and stamp == 0 and band == "header" and at and lines[at - 1][0] == band:
            above = lines[at - 1][1]
            height = max(median_height(line), median_height(above), 1.0)
            near = union_boxes([word.box for word in line]).cy - union_boxes([word.box for word in above]).cy <= 2.5 * height
            if not near or not all(_STAMP_ONLY.match(token.text) for token in tokens[1:]):
                continue
            tokens, text = ordered_tokens(above)
            end = len(tokens) - 1
        if end < 1:
            continue
        parsed = _name_ending(tokens, end, text, median_height(line), hits)
        if parsed is None:
            continue
        value = _printed(tokens, parsed, text)
        row = NameHit(
            key="near:Printed",
            region=f"keyless_{band}",
            sentence=text,
            ner_text=value,
            value=value,
            score=0.8,
            accepted=True,
            source=PRINT_SOURCE,
        )
        row.value_at = [token.word for token in tokens[parsed.first : parsed.last + 1]]
        found.append(row)
    return found


def fill_print_names(log):
    """After a trained model's pick. The model was never trained on print stamps, so it does not score
    them: each stays a candidate beside the names the model accepted, and is the page's name only
    where the model picked none."""
    names = log[log["field"] == "name"]
    stamps = names["rule_source"].astype(str) == PRINT_SOURCE
    scored = names["model_selected"].astype(str) != ""
    if not stamps.any() or (stamps & scored).any():
        return log
    yes = {"1", "True", "true", "1.0"}
    picked = names["model_selected"].astype(str).isin(yes)
    for (_, _, _), page in names.groupby(["record_id", "file_name", "page_number"], sort=False):
        mine = page.index[stamps[page.index]]
        if not len(mine):
            continue
        log.loc[mine, "model_accepted"], log.loc[mine, "model_selected"] = "1", "0"
        if not picked[page.index].any():
            log.loc[mine[:1], "model_selected"] = "1"
    return log


def propagate_names(pages) -> None:
    """Copy a record's established patient name onto later pages that print it but have no
    name key. One strong read (a selected keyed name) is enough; prose mentions are skipped."""
    from ..util.mentions import _in_prose, locate_value, mention_runs

    totals: dict[str, int] = {}
    exemplars: dict[str, str] = {}
    for page in pages:
        seen: set[str] = set()
        for row in page.rows.get("name", []):
            if not (row.accepted and row.value) or row.source in {"repeat", "record"}:
                continue
            weight = 0
            if row.source in {"after_key", "below_key", "split_combined"}:
                weight = 5 if row.selected else 3
            elif row.source in {"keyless_adjacent", "keyless_running_header", "edge_line", "keyless_ner"}:
                weight = 2 if row.selected else 1
            else:
                continue
            marker = _canon(row.value)
            if not marker or marker in seen:
                continue
            seen.add(marker)
            totals[marker] = totals.get(marker, 0) + weight
            exemplars.setdefault(marker, row.value)
    if not totals:
        return
    marker = max(totals, key=totals.get)
    if totals[marker] < 3:
        return
    value = exemplars[marker]
    for page in pages:
        rows = page.rows.setdefault("name", [])
        # The record's own name replaces the same name read beside a print stamp.
        stamps = [row for row in rows if row.source == PRINT_SOURCE and _canon(row.value) == marker]
        others = [row for row in rows if not any(row is stamp for stamp in stamps)]
        if any(row.accepted and _canon(getattr(row, "value", "")) == marker for row in others):
            continue
        taken: set[int] = set()
        for row in others:
            if getattr(row, "value", ""):
                taken.update(word.index for word in locate_value("name", row, row.value, page.words))
        for run in mention_runs("name", value, page.words):
            indexes = {word.index for word in run}
            if indexes & taken or _in_prose(run, page.words):
                continue
            last = run[-1]
            position = {word.index: at for at, word in enumerate(page.words)}.get(last.index)
            if position is not None and position + 1 < len(page.words):
                nxt = page.words[position + 1]
                if abs(nxt.box.cy - last.box.cy) < 0.6 * max(last.box.height(), 1.0) and is_credential(nxt.content):
                    continue
            taken |= indexes
            band = edge_band(union_boxes([word.box for word in run]), page.page_h, union_boxes([word.box for word in page.words]))
            copy = NameHit(
                key="Record Name",
                region=f"keyless_{band}" if band else "mid",
                sentence=" ".join(word.content for word in run),
                ner_text=value,
                value=value,
                score=0.88,
                accepted=True,
                source="record",
            )
            copy.value_at = run
            others.append(copy)
            rows[:] = others


# A form's label for the name of the person who signs it: 'Print Name', 'Printed Name', 'Name (Please Print)'.
_FORM_LABEL = (
    r"(?i:\bprint(?:ed)?[\s-]*(?:(?:full|legal|your)\s+)?names?\b|\bnames?\W{0,3}(?:please\s+)?print(?:ed)?\b)"
)
_FORM_BEFORE = re.compile(_FORM_LABEL + r"[\W_]*$")
_FORM_AFTER = re.compile(r"[\s,;(_-]*" + _FORM_LABEL + r"(?!\s*:)")
_FORM_OF_PATIENT = re.compile(r"(?i)\b(?:patient|ptnt|pt|member|client|resident)\b")
_FORM_OF_OTHER = re.compile(
    r"(?i)\b(?:guardian|representative|rep|parent|responsible|witness|agent|proxy|relative|spouse|interpreter|staff|or)\b"
)
# How a name is read when the page itself says it is the patient's: at a name key, or beside the DOB or ID.
_PATIENT_SOURCES = frozenset({"after_key", "below_key", "split_combined", "keyless_adjacent"})


def _at_form_label(row: NameHit, words) -> bool:
    """The name stands at a form's 'Print Name' label, before it or after it ('John Smith Print Name
    Date', 'Print Name: John Smith'), so it is whoever filled in the form: the patient, a relative or a
    witness. A label that says it is the patient's ('Patient Print Name', 'Patient Signature ____ Print
    Name') is a patient label like any other."""
    from ..util.mentions import locate_value

    def line_of(box) -> list:
        height = max(box.height(), 1.0)
        near = [word for word in words if abs(word.box.cy - box.cy) < 0.6 * height]
        return sorted(near, key=lambda word: word.box.left)

    def form(label: str) -> bool:
        return not _FORM_OF_PATIENT.search(label) or bool(_FORM_OF_OTHER.search(label))

    run = locate_value("name", row, row.value, words)
    if run:
        line = spaced(" ".join(word.content for word in line_of(union_boxes([word.box for word in run]))))
        name = re.search(r"\W*".join(re.escape(part) for part in re.findall(r"[A-Za-z]+", row.value)), line)
        if name is not None:
            before, after = line[: name.start()], line[name.end() :]
            if _FORM_BEFORE.search(before):
                return form(before)
            if _FORM_AFTER.match(after):
                return form(before + after)
    hit = row.key_hit
    if hit is None or row.source != "below_key":
        return False
    # The label stands over the name.
    line = line_of(hit.box)
    key_end = sum(word.box.left < hit.box.right for word in line)
    texts = [" ".join(word.content for word in line[:end]) for end in range(key_end, key_end + 3)]
    label = next((text for text in texts if _FORM_BEFORE.search(text)), None)
    return label is not None and form(label)


def _same_name(left: str, right: str) -> bool:
    """Every word of the shorter name is in the other one, one OCR letter apart at most: 'John Smith' /
    'Smith, John A'. A shared surname alone is a relative ('Mary Smith' signing for 'John Smith')."""
    short, other = sorted((_canon(left).split(), _canon(right).split()), key=len)
    return bool(short) and all(any(edit_distance(word, match) <= 1 for match in other) for word in short)


def prefer_named_patient(log):
    """After a trained model's pick: a name read at a form's 'Print Name' label gives way to another
    person's name that the model accepted at a patient label or beside the DOB or ID. It stays the
    page's name where there is no such name."""
    import pandas as pd

    if "model_selected" not in log.columns or "detail" not in log.columns:
        return log
    yes = {"1", "True", "true", "1.0"}
    names = log[(log["field"] == "name") & (log["is_placeholder"].astype(str) != "1") & (log["value"].astype(str) != "")]
    form = names["detail"].astype(str) == FORM_DETAIL
    if not form.any():
        return log
    patient = (
        ~form & names["rule_source"].astype(str).isin(_PATIENT_SOURCES) & names["model_accepted"].astype(str).isin(yes)
        & ~names["key"].astype(str).str.strip().str.casefold().isin(_INSURED_KEYS)
    )
    picked = names["model_selected"].astype(str).isin(yes)
    score = pd.to_numeric(names["model_score"], errors="coerce").fillna(0.0)
    for _, page in names.groupby(["record_id", "file_name", "page_number"], sort=False):
        chosen = page.index[picked[page.index] & form[page.index]]
        others = page.index[patient[page.index]]
        if chosen.empty or others.empty:
            continue
        signer = str(names.at[chosen[0], "value"])
        if any(_same_name(signer, str(names.at[index, "value"])) for index in others):
            continue
        log.loc[page.index, "model_selected"] = "0"
        log.loc[score[others].idxmax(), "model_selected"] = "1"
    return log


def _canon(value: str) -> str:
    """Order-free comparison key: 'Smith, Jane' == 'Jane Smith'."""
    words = [word.casefold() for word in re.findall(r"[A-Za-z]{2,}", value)]
    return " ".join(sorted(words))


def combine_split(rows: list[NameHit]) -> list[NameHit]:
    """Last Name + First Name keys on one page → one 'Last First' name row."""
    parts = {_SPLIT_KEYS[row.key.strip().casefold()]: row for row in rows
             if row.accepted and row.source == "split_part"}
    if "last" not in parts or "first" not in parts:
        return rows
    last, first = parts["last"], parts["first"]
    rows.append(
        NameHit(
            key=f"{last.key} + {first.key}",
            region=last.region,
            sentence=f"{last.sentence} | {first.sentence}",
            ner_text=f"{last.value} {first.value}",
            value=f"{last.value} {first.value}",
            score=round(min(last.score, first.score), 4),
            accepted=True,
            source="split_combined",
            key_hit=last.key_hit,
        )
    )
    return rows


def merge_page_names(keyed: list[NameHit], keyless: list[NameHit]) -> list[NameHit]:
    """Keep keyed rows. Drop keyless duplicates of a keyed accepted value."""
    known = {_canon(row.value) for row in keyed if row.accepted and row.value}
    extra: list[NameHit] = []
    seen_keyless: set[str] = set()
    for row in keyless:
        if row.accepted and row.value:
            marker = _canon(row.value)
            if marker in known or marker in seen_keyless:
                continue
            seen_keyless.add(marker)
        extra.append(row)
    return keyed + extra


def mark_selected(rows: list[NameHit]) -> None:
    """Header/footer first, then the most common name, then score. Insured Name is a fallback, a name
    beside a print stamp the last one, and a name at a form's 'Print Name' label gives way to one at a
    patient label or beside the DOB or ID."""
    accepted = [
        row for row in rows if row.accepted and row.value and row.source != "split_part"
    ]
    accepted = [row for row in accepted if row.source != PRINT_SOURCE] or accepted
    patient = [row for row in accepted if row.key.strip().casefold() not in _INSURED_KEYS]
    accepted = patient or accepted
    if any(row.source in _PATIENT_SOURCES and not row.form for row in accepted):
        accepted = [row for row in accepted if not row.form]
    if not accepted:
        return
    edge = [row for row in accepted if is_edge_region(row.region)]
    pool = edge if edge else accepted
    counts: dict[str, int] = {}
    for row in pool:
        counts[_canon(row.value)] = counts.get(_canon(row.value), 0) + 1
    best_count = max(counts.values())
    tied = [row for row in pool if counts[_canon(row.value)] == best_count]
    winner = max(tied, key=lambda row: (region_priority(row.region), row.score, len(row.value)))
    winner.selected = True


def extract_page(
    hits: list[KeyHit],
    words,
    page_w: float,
    page_h: float,
    role_hints: list | None = None,
) -> list[NameHit]:
    """Keyed: every name key, header/footer first (selection prefers them). Keyless:
    header/footer only + role blocks + demographic header/footer lines.

    role_hints: member names above provider designation blocks, when the caller has
    already run Provider extraction on this page (else they are computed here).
    """
    if role_hints is None:
        from ..provider_name.extract import extract_role_block_members

        role_hints = extract_role_block_members(hits, words, page_w, page_h)

    name_keys = [hit for hit in hits if hit.trusted and hit.field == "name" and hit.value_text]
    edge_keys = [hit for hit in name_keys if is_edge_region(hit.region)]
    mid_keys = [hit for hit in name_keys if not is_edge_region(hit.region)]
    keyed = combine_split([linked(extract_box(hit, hits), hit) for hit in edge_keys + mid_keys])
    keyed_boxes = [hit.value_box for hit in name_keys if hit.value_box is not None]

    keyless: list[NameHit] = []
    for hit in hits:
        if not (hit.trusted and hit.field in ANCHOR_FIELDS):
            continue
        band = keyless_band(hit, page_w, page_h)
        if any(boxes_overlap(band, box) for box in keyed_boxes):
            continue
        row = extract_keyless(hit, words, page_w, page_h, hits)
        if row is not None:
            keyless.append(linked(row, hit))

    running = extract_running_header(words, page_h, hits)
    if running is not None:
        keyless.append(running)

    for hint in role_hints:
        keyless.append(
            NameHit(
                key=hint.key,
                region=hint.region,
                sentence=hint.sentence,
                ner_text=hint.value,
                value=hint.value,
                score=hint.score,
                accepted=True,
                source=hint.source,
            )
        )
    keyless.extend(extract_edge_lines(words, page_h, hits))
    keyless.extend(extract_print_lines(words, page_h, hits))

    rows = merge_page_names(keyed, keyless)
    for row in rows:
        row.form = bool(row.accepted and row.value) and row.source != PRINT_SOURCE and _at_form_label(row, words)
    mark_selected(rows)
    return rows
