"""Read the signer name, designation, and signature date from an electronic-signature key box.

Rules from Data/examp/esign.csv:
  - Words are read in raw OCR order (sorting by line position interleaves lines).
  - The signer is returned as printed, from the first name word to the last credential:
    "Agati, Alicia, APRN.CNP", "LAUBERT CNP, MATTHEW". Any credential from
    provider_name/suffixes.txt is also returned on its own as the designation ("APRN.CNP", "CNP").
  - Name right after the key: credential optional (any key). Role words before it are
    skipped ("Signed by: Attending Physician John Smith, MD").
  - A name stops at a word that is never part of a name (util/not_name_words.txt).
  - Name right before the key (nothing usable after it): credential optional for
    strong keys ("... by", "Electronically/Digitally ..."), required for weak keys.
  - Name elsewhere in the box: credential required.
  - Signature date: first date after the name, else nearest to the key; blank if none.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from ..provider_name.extract import _NON_NAME, geometry_confidence, load_suffixes
from ..util.dates import find_dates, normalize_date
from ..util.keys import KeyHit, extract_field_keys
from math import hypot

from ..util.geometry import Word, is_edge_region, median_height, region_priority, union_boxes
from ..util.model import predict
from ..util.names import is_not_name
from ..util.tokens import Token, key_token_span, ordered_tokens, same_line, spaced
from ..util.window import expand_for_key

LABELS = ["person", "date"]
_CLEAN = re.compile(r"\s+")
_NAME_WORD = re.compile(r"^[A-Z][A-Za-z'\-]*\.?$")
_PUNCT_ONLY = re.compile(r"^[,;:\-â€“|/]+$")
_CONNECTORS = frozenset({"by", "by:", ":", "-", "â€“", "|"})
_CRED_MODIFIERS = frozenset({"bc", "c", "s"})
_NOT_NAME = _NON_NAME | frozenset({"am", "pm", "edt", "est", "cst", "pst", "on", "at", "seen", "office", "visit"})
# 'Electronically signed by agent of provider: Suzanne Harold': the name after it is the agent who
# signed for the provider, not the provider. The provider is the credentialed name printed just
# above the line ('Autumn Campbell PA-C').
_AGENT_OF = re.compile(r"(?i)^[\s:,-]*(?:by\s+)?(?:an?\s+|the\s+)?agent\s+(?:of|for)\b(?:\s+(?:the\s+)?(?:provider|physician))?")
AGENT_SOURCE = "printed_above_agent"
_MAX_CORE = 5
_BEFORE_SPAN = 8


@dataclass
class ESigHit:
    key: str
    region: str
    sentence: str
    scale: str = ""
    ner_text: str = ""
    provider_name: str = ""
    designation: str = ""
    signature_date: str = ""
    score: float = 0.0
    accepted: bool = False
    selected: bool = False
    source: str = "ner"
    key_hit: KeyHit | None = field(default=None, repr=False, compare=False)


@dataclass
class _Name:
    first: int
    last: int
    core: list[str]
    has_credential: bool


def is_strong_key(key: str) -> bool:
    folded = _CLEAN.sub(" ", key.strip().casefold())
    return folded.endswith(" by") or folded.startswith(("electronically", "digitally"))


def _norm(text: str) -> str:
    return re.sub(r"[\s.]+", "", text or "").casefold()


def is_credential(text: str) -> bool:
    cleaned = text.strip(",;:()")
    if not any(ch.isupper() for ch in cleaned):
        return False
    catalog = load_suffixes()
    if _norm(cleaned) in catalog:
        return True
    parts = [part for part in re.split(r"[.\-]", cleaned) if part]
    if len(parts) < 2 or _norm(parts[0]) not in catalog:
        return False
    return all(_norm(part) in catalog or part.casefold() in _CRED_MODIFIERS for part in parts[1:])


def _is_name_word(text: str) -> bool:
    if not _NAME_WORD.match(text):
        return False
    bare = text.rstrip(".")
    return len(bare) == 1 or (bare.casefold() not in _NOT_NAME and not is_not_name(bare))


def _next_meaningful(tokens: list[Token], index: int, stop: int) -> int | None:
    while index < stop and _PUNCT_ONLY.match(tokens[index].text):
        index += 1
    return index if index < stop else None


def _parse_name(tokens: list[Token], start: int, stop: int, line_h: float) -> _Name | None:
    """Printed provider name starting at tokens[start] (name words, then credentials)."""
    core: list[str] = []
    first = last = start
    has_credential = False
    index = start
    while index < stop:
        token = tokens[index]
        stripped = token.text.strip(",;")
        if index > start and not same_line(tokens[index - 1], token, line_h):
            if not (has_credential or len(core) >= 2) or not is_credential(stripped):
                break
        if _PUNCT_ONLY.match(token.text):
            nxt = _next_meaningful(tokens, index, stop)
            if nxt is None:
                break
            nxt_text = tokens[nxt].text.strip(",;")
            if not (is_credential(nxt_text) or (has_credential and _is_name_word(nxt_text))):
                break
            index += 1
            continue
        if core and is_credential(stripped):
            has_credential = True
            last = index
            index += 1
            continue
        if has_credential:
            # A credential can sit in the middle: "LAUBERT CNP, MATTHEW", "John MD Smith".
            if _is_name_word(stripped) and len(core) < _MAX_CORE:
                core.append(stripped)
                last = index
                index += 1
                continue
            break
        if _is_name_word(stripped) and len(core) < _MAX_CORE:
            core.append(stripped)
            last = index
            index += 1
            continue
        break
    full_words = [word for word in core if len(word.rstrip(".")) >= 2]
    if len(full_words) < 2 or not core:
        return None
    if _address(tokens, first, last, line_h, core):
        return None
    return _Name(first=first, last=last, core=core, has_credential=has_credential)


# Street words: a 'name' holding or followed by one is an address ('1425 S. GREENFIELD RD').
_STREET = frozenset(
    {"rd", "road", "street", "ave", "avenue", "blvd", "boulevard", "suite", "ste", "plaza", "hwy",
     "highway", "pkwy", "parkway"}
)


def _address(tokens: list[Token], first: int, last: int, line_h: float, core: list[str]) -> bool:
    """The parsed words are a street address: a house number right before them, or a street
    word inside or right after them."""
    if any(word.strip(",.").casefold() in _STREET for word in core):
        return True
    if first > 0 and re.fullmatch(r"\d{2,6}", tokens[first - 1].text.strip(",.")) and same_line(
        tokens[first - 1], tokens[first], line_h
    ):
        return True
    after = tokens[last + 1] if last + 1 < len(tokens) else None
    return bool(
        after is not None
        and same_line(tokens[last], after, line_h)
        and after.text.strip(",.").casefold() in _STREET
    )


def _printed(tokens: list[Token], name: _Name, text: str) -> str:
    return spaced(text[tokens[name.first].start : tokens[name.last].end]).strip(" ,;:-")


def split_name_designation(printed: str) -> tuple[str, str]:
    """Split a signature name into the person and the credential.

    A designation is a suffix from provider_name/suffixes.txt. It may be the first word
    ('MD Smith, John'), the last ('Agati, Alicia, APRN.CNP'), or in the middle
    ('LAUBERT CNP, MATTHEW'). Every credential word is the designation; the rest is the name.
    """
    words = [word for word in printed.split() if word.strip(",;")]
    if not words:
        return "", ""
    taken = [index for index in range(len(words)) if is_credential(words[index])]
    name = " ".join(words[index] for index in range(len(words)) if index not in taken).strip(" ,;:-")
    designation = " ".join(words[index].strip(",;") for index in taken)
    return name, designation


def _after_key(tokens: list[Token], key_last: int, line_h: float) -> _Name | None:
    index = key_last + 1
    # Connectors and role words before the name: 'Signed by: Attending Physician John Smith, MD'.
    while index < len(tokens) and (
        tokens[index].text.casefold() in _CONNECTORS
        or _PUNCT_ONLY.match(tokens[index].text)
        or (
            is_not_name(tokens[index].text)
            and abs(tokens[index].word.box.cy - tokens[key_last].word.box.cy) <= 0.6 * line_h
        )
    ):
        index += 1
    if index >= len(tokens):
        return None
    return _parse_name(tokens, index, len(tokens), line_h)


def _before_key(tokens: list[Token], key_first: int, line_h: float) -> _Name | None:
    """Longest name that ends right before the key."""
    best: _Name | None = None
    for start in range(key_first - 1, max(-1, key_first - 1 - _BEFORE_SPAN), -1):
        name = _parse_name(tokens, start, key_first, line_h)
        if name is None:
            continue
        gap = tokens[name.last + 1 : key_first]
        if any(not _PUNCT_ONLY.match(token.text) for token in gap):
            continue
        if best is None or name.first < best.first:
            best = name
    return best


def _in_window(tokens: list[Token], key_first: int, key_last: int, line_h: float) -> _Name | None:
    """Nearest credentialed name anywhere else in the box (after the key preferred)."""
    found: list[tuple[int, int, _Name]] = []
    index = 0
    while index < len(tokens):
        if key_first <= index <= key_last:
            index = key_last + 1
            continue
        name = _parse_name(tokens, index, key_first if index < key_first else len(tokens), line_h)
        if name is None or not name.has_credential:
            index += 1
            continue
        before = 1 if name.last < key_first else 0
        gap = key_first - name.last if before else name.first - key_last
        found.append((before, gap, name))
        index = name.last + 1
    if not found:
        return None
    return min(found, key=lambda item: (item[0], item[1]))[2]


def is_status_key(key: str) -> bool:
    """A sign-off status printed beside the note's author ('Signed', 'Cosigned'), not a phrase
    that names the signer after it ('Signed by') or a signature line ('Signature')."""
    folded = _CLEAN.sub(" ", key.strip().casefold())
    return folded.split()[-1] in {"signed", "cosigned", "co-signed"} if folded else False


def _beside_status(hit: KeyHit, words: list[Word]) -> str:
    """The credentialed name an EHR header prints beside a status key: on the key's row or up to
    two rows above it, to its left ('Oliverio, Freeland Gerard, DO  Progress Notes' over
    'Physician  Signed'). The nearest such name, as printed."""
    key = hit.box
    line_h = max(key.height(), 1.0)
    near = [
        word for word in words
        if word.index not in hit.word_indexes
        and key.cy - 2.5 * line_h <= word.box.cy <= key.cy + 0.6 * line_h
        and word.box.right <= key.left + 0.5 * line_h
    ]
    tokens, text = ordered_tokens(near)
    if not tokens:
        return ""
    token_h = median_height([token.word for token in tokens])
    best: tuple[float, str] | None = None
    index = 0
    while index < len(tokens):
        name = _parse_name(tokens, index, len(tokens), token_h)
        if name is None or not name.has_credential:
            index += 1
            continue
        box = union_boxes([tokens[at].word.box for at in range(name.first, name.last + 1)])
        gap = hypot(max(0.0, key.left - box.right), max(0.0, box.top - key.bottom, key.top - box.bottom))
        if best is None or gap < best[0]:
            best = (gap, _printed(tokens, name, text))
        index = name.last + 1
    return best[1] if best else ""


def _date_gap(
    sentence: str,
    key_at: tuple[int, int],
    date_at: tuple[int, int],
    after: int | None,
) -> tuple[int, int, int]:
    """Prefer dates after the provider name when known; then nearest to the key."""
    start, end = date_at
    after_penalty = 1 if after is not None and start < after else 0
    key_start, key_end = key_at
    if end <= key_start:
        middle = sentence[end:key_start]
        char_gap = key_start - end
    elif start >= key_end:
        middle = sentence[key_end:start]
        char_gap = start - key_end
    else:
        middle = ""
        char_gap = 0
    return after_penalty, len(middle.split()), char_gap


def nearest_signature_date(
    sentence: str,
    key_at: tuple[int, int] | None,
    after: int | None = None,
) -> tuple[str, float]:
    text = sentence or ""
    if key_at is None:
        return "", 0.0
    matches = list(find_dates(text))
    if not matches:
        return "", 0.0
    if after is not None:
        following = [match for match in matches if match.start() >= after]
        if following:
            chosen = min(following, key=lambda match: match.start())
            value = normalize_date(chosen.group(1))
            words_between = len(text[after : chosen.start()].split())
            return value, geometry_confidence(words_between)
    chosen = min(
        matches,
        key=lambda match: _date_gap(text, key_at, (match.start(), match.end()), after),
    )
    value = normalize_date(chosen.group(1))
    if not value:
        return "", 0.0
    score = geometry_confidence(_date_gap(text, key_at, (chosen.start(), chosen.end()), after)[1])
    return value, score


def _ner_support(raws: list[dict], start: int, end: int) -> tuple[str, float]:
    best_text, best_score = "", 0.0
    for raw in raws:
        if str(raw.get("label") or "").casefold() != "person":
            continue
        raw_start, raw_end = raw.get("start"), raw.get("end")
        if not isinstance(raw_start, int) or not isinstance(raw_end, int):
            continue
        if raw_start < end and raw_end > start and float(raw.get("score") or 0) > best_score:
            best_text, best_score = str(raw.get("text") or ""), float(raw.get("score") or 0)
    return best_text, best_score


def _provider_above(hit: KeyHit, words: list[Word]) -> str:
    """The credentialed name printed on the one or two lines right above a signature line, starting
    near its left edge ('Autumn Campbell PA-C' over 'Electronically signed by agent of provider:').
    The nearest such name, as printed; '' when there is none."""
    key = hit.box
    line_h = max(key.height(), 1.0)
    above = [
        word for word in words
        if word.index not in hit.word_indexes
        and key.top - 2.5 * line_h <= word.box.cy < key.top
        and key.left - 3.0 * line_h <= word.box.left <= key.left + 12.0 * line_h
    ]
    tokens, text = ordered_tokens(above)
    if not tokens:
        return ""
    token_h = median_height([token.word for token in tokens])
    best: tuple[float, str] | None = None
    index = 0
    while index < len(tokens):
        name = _parse_name(tokens, index, len(tokens), token_h)
        if name is None or not name.has_credential:
            index += 1
            continue
        box = union_boxes([tokens[at].word.box for at in range(name.first, name.last + 1)])
        gap = key.top - box.bottom
        if best is None or gap < best[0]:
            best = (gap, _printed(tokens, name, text))
        index = name.last + 1
    return best[1] if best else ""


def _signed_by_agent(hit: KeyHit, tokens: list[Token], text: str, key_last: int, words: list[Word] | None) -> ESigHit | None:
    """A signature line signed by the provider's agent: the provider printed above it is the signer,
    with the line's date. None when the line is not an agent's."""
    agent = _AGENT_OF.match(text[tokens[key_last].end :])
    if agent is None:
        return None
    scale = f"{expand_for_key(hit.key):g}x"
    agent_end = tokens[key_last].end + agent.end()
    signature_date, _ = nearest_signature_date(text, (tokens[key_last].start, agent_end), after=agent_end)
    provider, designation = split_name_designation(_provider_above(hit, words or []))
    return ESigHit(
        key=hit.key,
        region=hit.region,
        sentence=text,
        scale=scale,
        ner_text=provider,
        provider_name=provider,
        designation=designation,
        signature_date=signature_date,
        score=0.8 if provider else 0.0,
        accepted=bool(provider),
        source=AGENT_SOURCE if provider else "date_only",
    )


def extract_box(hit: KeyHit, words: list[Word] | None = None) -> ESigHit:
    """One overlay box â†’ printed provider name + signature date when present. A status key
    ('Signed') with no name after it takes the credentialed name beside it (_beside_status)."""
    scale = f"{expand_for_key(hit.key):g}x"
    tokens, text = ordered_tokens(hit.value_words)
    blank = ESigHit(key=hit.key, region=hit.region, sentence=text, scale=scale)
    positions = key_token_span(tokens, hit.word_indexes, hit.key)
    if positions is None:
        return blank
    key_first, key_last = positions
    key_at = (tokens[key_first].start, tokens[key_last].end)
    line_h = median_height([token.word for token in tokens])
    strong = is_strong_key(hit.key)
    by_agent = _signed_by_agent(hit, tokens, text, key_last, words)
    if by_agent is not None:
        return by_agent

    name = _after_key(tokens, key_last, line_h)
    source, geometry = "printed_after", 0.92
    if name is None:
        name = _before_key(tokens, key_first, line_h)
        source, geometry = "printed_before", 0.8
        if name is not None and not (strong or name.has_credential):
            name = None
    beside = ""
    if name is None and words and is_status_key(hit.key):
        beside = _beside_status(hit, words)
        source, geometry = "printed_beside", 0.75
    if name is None and not beside:
        name = _in_window(tokens, key_first, key_last, line_h)
        source, geometry = "printed_window", 0.65

    # provider_name stays as printed (credential included): it is the page's provider name
    # downstream. The credential is also kept on its own as the designation. A status key with
    # no name after it takes the credentialed name beside it (2026-11-21 drop).
    provider = _printed(tokens, name, text) if name else beside
    designation = split_name_designation(provider)[1]
    name_end = tokens[name.last].end if name else None
    signature_date, date_score = nearest_signature_date(text, key_at, after=name_end)
    if not provider and not signature_date:
        return blank

    ner_text, ner_score = "", 0.0
    if name:
        raws = predict(text, LABELS)
        ner_text, ner_score = _ner_support(raws, tokens[name.first].start, tokens[name.last].end)
    score = max(ner_score, geometry) if provider else date_score
    return ESigHit(
        key=hit.key,
        region=hit.region,
        sentence=text,
        scale=scale,
        ner_text=ner_text or provider,
        provider_name=provider,
        designation=designation,
        signature_date=signature_date,
        score=round(score, 4),
        accepted=bool(provider),
        source=source if provider else "date_only",
    )


def mark_selected(rows: list[ESigHit]) -> None:
    """Prefer header/footer; then full name+date; then highest score."""
    accepted = [row for row in rows if row.accepted and row.provider_name]
    if not accepted:
        return
    edge = [row for row in accepted if is_edge_region(row.region)]
    pool = edge if edge else accepted

    def rank(row: ESigHit) -> tuple[int, int, float, int]:
        both = 1 if row.provider_name and row.signature_date else 0
        return (region_priority(row.region), both, row.score, -len(row.provider_name))

    winner = max(pool, key=rank)
    winner.selected = True


_WEAK_SOURCES = frozenset({"printed_window", "printed_beside"})


def _table_column_name(name: str, words: list[Word]) -> bool:
    """The name is a table's column value ('Author: Swift, Tina L, CNA' on row after row): its
    first word is printed three times or more at one left edge, one under the other."""
    first = next(iter(re.findall(r"[A-Za-z]{2,}", name)), "").casefold()
    if not first:
        return False
    found = [word for word in words if re.sub(r"[^a-z]", "", word.content.casefold()) == first]
    for word in found:
        height = max(word.box.height(), 1.0)
        stacked = [other for other in found if abs(other.box.left - word.box.left) <= height]
        if len(stacked) >= 3:
            return True
    return False


def extract_page(hits: list[KeyHit], words: list[Word] | None = None) -> list[ESigHit]:
    rows = extract_field_keys(hits, "electronic_signature", lambda hit: extract_box(hit, words))
    # A name read from the box or beside a status key that is a table column's value is not a signer.
    for row in rows:
        if words and row.accepted and row.source in _WEAK_SOURCES and _table_column_name(row.provider_name, words):
            row.accepted, row.provider_name, row.designation = False, "", ""
    # The name beside a status key is a fallback: a signature phrase that names its signer
    # ('Electronically signed by Shaffner, James, DO at 3/10/2026') is the page's signature.
    if any(row.accepted and row.provider_name and row.source != "printed_beside" for row in rows):
        rows = [row for row in rows if row.source != "printed_beside"]
    mark_selected(rows)
    return rows
