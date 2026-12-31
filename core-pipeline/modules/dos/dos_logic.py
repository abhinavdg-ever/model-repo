"""Date of service: the date KV Extract read, else the signature's date.

Per page:

  1. Key/value -- among the DOS dates the extractor accepted, the first tier group in the
     order for the page's kind, which is its page classification L1. Discharge (Discharge
     Summary): the Admit (From) / Discharge (To) pair, then Date of Service. Lab (Lab
     Report): the service keys (Collection Date, Date of Service), then Report Date. Other:
     Date of Service. Then weak keys (Received too), dt / dd last among them, then keyless
     header / footer dates (the extractor's own). Lab and other pages end with the
     Admit / Discharge pair (a misclassified discharge page). A tier not listed for the kind
     is not a candidate. Within a group the model's highest score wins. Its confidence
     (2026-11-14, user; CONFIDENCE_LOGIC.md section 12, ``PageDate.reported``): the KV model's
     score for the chosen pair (``kv_reported``); a rule that picked another date than the
     model's best -> flipped (0.30); a rules-only pair -> backup (0.40).
  2. No key/value date, or one under ``signature_fallback_below``: the last electronic
     signature's date.

Otherwise the page has no date of service. 2026-12-12 (user): nothing else reads the page
-- no DOS label search in its first / last words (final or Tesseract text), no keyword
pass, no dictated / transcribed date, no print-date rule; the extractor is the drop's.

Each page keeps its own date here: this is the Extracted DOS. The Final DOS is
``imaging_final/final_dos.py``.

Labels and settings live in ``resources/canon/dos_canon.json`` (reloads on change).
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any, Optional

from modules import confidence as conf
from modules.canon_store import CANON_DIR, CanonFile
from modules.extraction.util.dates import is_iso_date

logger = logging.getLogger(__name__)


# --- editable config ---------------------------------------------------------


LABEL_CLASSES = ("encounter", "admit", "discharge")


@dataclass(frozen=True)
class DosProfile:
    default_date: str  # ISO
    edge_words: int
    # How far after a label its date may start, and the only words allowed between.
    label_reach_chars: int
    label_gap_words: frozenset[str]
    confidence: dict[str, float]  # edge; kv when the extractor has no score
    label_re: re.Pattern[str]
    label_class: dict[str, str]  # letters-only phrase -> class
    # Page classification L1 (casefolded) -> page kind (discharge / lab); else other.
    page_kinds: dict[str, str]
    # Page kind (discharge / lab / other) -> key groups in priority order.
    kv_priority: dict[str, list[list[str]]]
    # Weak keys ranked after every other weak key (group weak_last).
    weak_last_keys: frozenset[str]
    # A weak key's date is a candidate only when scored above this; no other tier has a floor.
    weak_min_score: float
    # 2026-11-01 (user): exam-date keys (group "exam"), the amended words and their reach,
    # Report Date keys a discharge page takes as its discharge date, the page kinds that get
    # the keyword pass, the signature fallback and the neighbour consistency.
    exam_keys: frozenset[str] = frozenset()
    amended_re: Optional[re.Pattern[str]] = None
    amended_reach_chars: int = 40
    report_as_discharge_keys: frozenset[str] = frozenset()
    keyword_pass_kinds: frozenset[str] = frozenset()
    signature_fallback_below: float = 0.0
    # 2026-11-23 (user): a date before this year is taken only when nothing recent is strong.
    old_before_year: int = 0
    # 2026-12-18 (user: "DOS can't be less than 2015 atleast", then "put 2020 then", "Lets do 2015 and make it Not Found"): a date before this year is never a DOS.
    floor_year: int = 0
    old_strong_at: float = 0.5
    # 2026-12-02 (user): a weak date under the floor still counts when KV Extract accepted and
    # selected it and the rules scored it at this or more (a footer 'Date: 2-14-25').
    weak_edge_rule_score: float = 0.0
    weak_edge_max_confidence: float = 0.0
    # 2026-12-09 (user): on these page families (L1, casefolded) a DOS is kept only when its
    # confidence is above the number (Demographics: a low model probability date is dropped).
    min_confidence_by_family: dict[str, float] = field(default_factory=dict)
    # 2026-12-31 (user, DOS overhaul): "L1 > L2" (casefolded) -> page group, ahead of the L1 alone.
    page_kind_paths: dict[str, str] = field(default_factory=dict)
    # Group name (collected / performed / received) -> the casefolded key names that make it.
    group_keys: dict[str, frozenset[str]] = field(default_factory=dict)
    # Keyless confidence: score x factor, at most body_max / edge_max; body_score stands in for a body date's score.
    keyless: dict[str, float] = field(default_factory=dict)
    # The page groups whose last fallback is the signature date.
    signature_kinds: frozenset[str] = frozenset({"note"})


def _letters(text: str) -> str:
    return re.sub(r"[^a-z]", "", text.lower())


def _phrase_pattern(phrase: str) -> str:
    # "date of service" also matches OCR-glued "dateofservice".
    return r"\s*".join(re.escape(word) for word in phrase.split())


def _build_profile(data: dict[str, Any]) -> DosProfile:
    label_class: dict[str, str] = {}
    phrases: list[str] = []
    for cls in LABEL_CLASSES:
        for phrase in data["labels"].get(cls, []):
            label_class[_letters(phrase)] = cls
            phrases.append(phrase.lower())
    # Longest first, so "dos from" wins over "dos" at the same position.
    phrases.sort(key=len, reverse=True)
    label_re = re.compile(
        r"(?<![a-z])(?:" + "|".join(_phrase_pattern(p) for p in phrases) + r")(?![a-z])",
        re.IGNORECASE,
    )
    datetime.strptime(data["DOS_DEFAULT_DATE"], "%Y-%m-%d")
    return DosProfile(
        default_date=data["DOS_DEFAULT_DATE"],
        edge_words=int(data["edge_words"]),
        label_reach_chars=int(data["label_reach_chars"]),
        label_gap_words=frozenset(w.casefold() for w in data["label_gap_words"]),
        confidence={k: float(v) for k, v in data["confidence"].items()},
        label_re=label_re,
        label_class=label_class,
        page_kinds={l1.casefold(): kind for kind, l1s in (data.get("page_kinds") or {}).items() for l1 in l1s
                    if ">" not in l1},
        page_kind_paths={" > ".join(x.strip() for x in l1.split(">")).casefold(): kind
                         for kind, l1s in (data.get("page_kinds") or {}).items() for l1 in l1s if ">" in l1},
        group_keys={g: frozenset(str(k).strip().casefold() for k in keys)
                    for g, keys in (data.get("group_keys") or {}).items() if isinstance(keys, list)},
        keyless={k: float(v) for k, v in (data.get("keyless") or {}).items() if isinstance(v, (int, float))},
        signature_kinds=frozenset(data.get("signature_kinds") or ["note"]),
        kv_priority={kind: [list(group) for group in groups] for kind, groups in (data.get("kv_priority") or {}).items()},
        weak_last_keys=frozenset(k.casefold() for k in data.get("weak_last_keys") or []),
        weak_min_score=float(data.get("weak_min_score", 0.0)),
        exam_keys=frozenset(k.casefold() for k in data.get("exam_keys") or []),
        amended_re=re.compile(r"(?<![a-z])(?:" + "|".join(re.escape(w) for w in data["amended_words"]) + r")(?![a-z])",
                              re.IGNORECASE) if data.get("amended_words") else None,
        amended_reach_chars=int(data.get("amended_reach_chars", 40)),
        report_as_discharge_keys=frozenset(k.casefold() for k in data.get("report_as_discharge_keys") or []),
        keyword_pass_kinds=frozenset(data.get("keyword_pass_kinds") or []),
        signature_fallback_below=float(data.get("signature_fallback_below", 0.0)),
        old_before_year=int((data.get("old_dates") or {}).get("before_year", 0) or 0),
        floor_year=int((data.get("old_dates") or {}).get("floor_year", 0) or 0),
        old_strong_at=float((data.get("old_dates") or {}).get("strong_at", 0.5)),
        weak_edge_rule_score=float((data.get("weak_edge") or {}).get("min_rule_score", 0.0) or 0.0),
        weak_edge_max_confidence=float((data.get("weak_edge") or {}).get("max_confidence", 0.0) or 0.0),
        min_confidence_by_family={str(k).casefold(): float(v) for k, v in
                                  ((data.get("min_confidence_by_family") or {}).get("families") or {}).items()},
    )


# resources/canon/dos_canon.json — reloaded when the file changes.
_PROFILE: CanonFile[DosProfile] = CanonFile(CANON_DIR / "dos_canon.json", _build_profile)


def profile() -> DosProfile:
    return _PROFILE.get()


# --- page splitting ----------------------------------------------------------

UI_PAGE_MARKER_RE = re.compile(r"^=====\s*(.+?)\s*=====\s*$", re.MULTILINE)
AUTOCODER_PAGE_RE = re.compile(
    r"(^|\n)-----\s*Page\s*(\d+)[^\n]*\n", re.IGNORECASE
)


def split_ocr_into_pages(text: str) -> list[dict]:
    ui_matches = list(UI_PAGE_MARKER_RE.finditer(text))
    if ui_matches:
        pages: list[dict] = []
        for i, m in enumerate(ui_matches):
            start = m.end()
            end = ui_matches[i + 1].start() if i + 1 < len(ui_matches) else len(text)
            pages.append(
                {
                    "index": i,
                    "page": i + 1,
                    "page_name": m.group(1).strip(),
                    "start": start,
                    "end": end,
                }
            )
        return pages

    ac_matches = list(AUTOCODER_PAGE_RE.finditer(text))
    if ac_matches:
        pages = []
        for i, m in enumerate(ac_matches):
            start = m.end()
            end = ac_matches[i + 1].start() if i + 1 < len(ac_matches) else len(text)
            pages.append(
                {
                    "index": i,
                    "page": int(m.group(2)),
                    "page_name": f"{int(m.group(2))}.jpg",
                    "start": start,
                    "end": end,
                }
            )
        return pages

    return [{"index": 0, "page": 1, "page_name": "1.jpg", "start": 0, "end": len(text)}]


# --- Stage A: candidates -----------------------------------------------------

_MONTHS = {
    "jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6,
    "jul": 7, "aug": 8, "sep": 9, "oct": 10, "nov": 11, "dec": 12,
}
_MONTH_NAME = (
    r"\b(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?"
    r"|aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)"
)

# One combined pattern. The numeric shapes take / or -, used consistently.
DATE_RE = re.compile(
    r"(?<![\d/-])(?:"
    r"(?P<iy>\d{4})(?P<isep>[-/])(?P<im>\d{1,2})(?P=isep)(?P<id>\d{1,2})"
    # Also '05 / 20 / 2025' (spaced slashes, the same both times); never a spaced '-'.
    r"|(?P<nm>\d{1,2})(?P<nsep>[/-]| ?/ ?)(?P<nd>\d{1,2})(?P=nsep)(?P<ny>\d{4}|\d{2})"
    r"|(?P<tm>" + _MONTH_NAME + r")\.?\s+(?P<td>\d{1,2})(?:st|nd|rd|th)?,?\s+(?P<ty>\d{4})"
    r"|(?P<dd>\d{1,2})(?:st|nd|rd|th)?\s+(?P<dm>" + _MONTH_NAME + r")\.?,?\s+(?P<dy>\d{4})"
    r")(?!\d)",
    re.IGNORECASE,
)


def _two_digit_year(year: str) -> int:
    value = int(year)
    if len(year) == 2:
        return 2000 + value if value < 50 else 1900 + value
    return value


def parse_date_match(match: re.Match[str]) -> Optional[str]:
    """ISO date for a DATE_RE match, or None when it is not a real day (02/30)."""
    g = match.groupdict()
    if g["iy"]:
        y, m, d = int(g["iy"]), int(g["im"]), int(g["id"])
    elif g["nm"]:
        y, m, d = _two_digit_year(g["ny"]), int(g["nm"]), int(g["nd"])
    elif g["tm"]:
        y, m, d = int(g["ty"]), _MONTHS[g["tm"][:3].lower()], int(g["td"])
    else:
        y, m, d = int(g["dy"]), _MONTHS[g["dm"][:3].lower()], int(g["dd"])
    try:
        return date(y, m, d).isoformat()
    except ValueError:
        return None


@dataclass
class PageDate:
    dos_from: str  # ISO
    dos_to: str
    confidence: float
    keyword: str
    source: str  # kv | admit_discharge | signature (older runs also edge / dictation / keyword_pass)
    is_pair: bool = False
    # A key/value date gave it (extraction_method kv).
    kv_backed: bool = False
    # The stored confidence (2026-11-14, section 12); None -> confidence.backup(). ``confidence``
    # above is the older value the fallbacks decide with.
    reported: Optional[float] = None
    # 2026-12-06 (user): the key/value priority group a kv date came from (service, weak,
    # weak_last, keyless ...) and whether the old-date rule picked it -- for the LLM flags D2 / D3.
    tier: str = ""
    old_rule: bool = False
    # 2026-12-13 (user): two different dates each scored above 0.80 -- (the rival count, the score gap);
    # the page is flagged D7 (always sent to the LLM) and its confidence cut by the gap.
    strong_rivals: int = 0
    strong_gap: Optional[float] = None
    # 2026-12-31 (DOS overhaul): the date is a sticky header date (repeated on 3+ pages): Final drops it from an
    # encounter's first page when it also dates another encounter (a print date).
    sticky: bool = False

    @property
    def stored_confidence(self) -> float:
        return self.reported if self.reported is not None else conf.backup()


def page_kind(family: str, prof: DosProfile) -> str:
    """The page's group from its classification: "L1 > L2" first (2026-12-31, DOS overhaul), then its L1
    (note, discharge, lab, diagnostic, pathology, list); else other."""
    path = " > ".join(x.strip() for x in str(family or "").split(">") if x.strip()).casefold()
    if path in prof.page_kind_paths:
        return prof.page_kind_paths[path]
    return prof.page_kinds.get(path.split(" > ")[0] if path else "", "other")


STRICT_GROUP_KINDS = ("note", "list")


def _group(item: dict[str, Any], prof: DosProfile, rank: dict[str, int], kind: str = "") -> str:
    """A candidate's priority group: the tier the extractor gave it. A weak key is weak_last
    when it is in ``weak_last_keys`` (dt, dd), and report when it is Report Date and the
    page kind ranks report on its own (lab); otherwise weak."""
    tier = str(item.get("tier") or "")
    key = str(item.get("keyword") or "").strip().rstrip(":").casefold()
    if tier == "keyless":
        # 2026-12-31 (DOS overhaul): a body date (read by the DOS stage) is ahead of a header / footer one.
        return "keyless_body" if "body" in str(item.get("region") or "") else "keyless"
    # 2026-12-31 (DOS overhaul): a key named in group_keys is that group where the page's order lists it. On a Notes or
    # Lists page a group the order does not list is no candidate (an Exam Date on a Progress Note); on any other page
    # the key keeps the extractor's tier (a Collection Date on an unclassified page is a service date).
    for group, keys in prof.group_keys.items():
        if key in keys and (group in rank or kind in STRICT_GROUP_KINDS):
            return group
    if tier == "service" and key in prof.exam_keys and "exam" in rank:
        return "exam"
    if tier != "weak":
        return tier
    if key in prof.weak_last_keys:
        return "weak_last"
    if key == "report date" and "report" in rank:
        return "report"
    return tier


def amended_before(text: str, at: int, prof: Optional[DosProfile] = None) -> bool:
    """An amended word (amended, addendum ...) within ``amended_reach_chars`` before
    offset ``at``, on the same line: the date there is when the note was amended."""
    prof = prof or profile()
    if prof.amended_re is None or at < 0:
        return False
    window = text[max(0, at - prof.amended_reach_chars):at].rsplit("\n", 1)[-1]
    return bool(prof.amended_re.search(window))


def amended_item(item: dict[str, Any], prof: Optional[DosProfile] = None) -> bool:
    """A key/value date whose sentence puts an amended word right before it."""
    sentence, raw = str(item.get("sentence") or ""), str(item.get("raw") or "")
    if not sentence or not raw:
        return False
    at = sentence.find(raw)
    return at >= 0 and amended_before(sentence, at, prof)


def kv_dated(candidates: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The candidates with a date that may be a DOS (not one an amended word stands before)."""
    return [
        item for item in candidates or []
        if is_iso_date(item.get("iso")) and not amended_item(item)
    ]


STRONG_SCORE = 0.80
# A patient banner line (name, DOB, MRN ...): its date is the chart's, not the note's (2026-12-13, user).
_BANNER = re.compile(r"\b(?:DOB|D\.O\.B\.?|date of birth|MRN|medical record (?:number|no))\b", re.IGNORECASE)


STICKY_MIN_PAGES = 3


def banner_line(item: dict[str, Any]) -> bool:
    """The candidate's sentence is a patient banner (it carries a DOB or MRN)."""
    return bool(_BANNER.search(str(item.get("sentence") or "")))


def _sentence_key(item: dict[str, Any]) -> str:
    return " ".join(str(item.get("sentence") or "").lower().split())


def _header(item: dict[str, Any]) -> bool:
    region = str(item.get("region") or "")
    return not region or "header" in region  # no region: older staging


def is_sticky(item: dict[str, Any]) -> bool:
    """A sticky header date: marked by ``mark_sticky``, or a header patient banner line."""
    return bool(item.get("sticky")) or (_header(item) and banner_line(item))


def mark_sticky(kv_dates: dict[str, list[dict[str, Any]]]) -> None:
    """2026-12-13 (user: "sticky header dates get the last preference"): a header date that is a
    patient banner (DOB / MRN on its line) or whose line repeats on ``STICKY_MIN_PAGES`` pages or
    more is marked ``sticky``; ``kv_page_date`` takes it only when the page has no other date."""
    pages_of: dict[str, set[str]] = {}
    for name, items in (kv_dates or {}).items():
        for it in items or ():
            key = _sentence_key(it)
            if key:
                pages_of.setdefault(key, set()).add(name)
    for items in (kv_dates or {}).values():
        for it in items or ():
            if not _header(it):
                continue
            if banner_line(it) or len(pages_of.get(_sentence_key(it), ())) >= STICKY_MIN_PAGES:
                it["sticky"] = True


def strong_penalty(gap: float) -> float:
    """2026-12-13 (user: "penalize basis the difference"): the factor on the confidence of a pick
    with a rival above 0.80: ``floor`` at no gap, rising by ``slope`` per point of gap, never above 1.
    llm_canon.json flags.D7 floor / slope."""
    from common.llm_flags import threshold

    floor = float(threshold("D7", "floor", 0.60))
    slope = float(threshold("D7", "slope", 2.0))
    return max(floor, min(1.0, floor + slope * max(0.0, gap)))


def kv_page_date(
    candidates: list[dict[str, Any]], kind: str = "other", prof: Optional[DosProfile] = None,
    *, relaxed: bool = False,
) -> Optional[PageDate]:
    """State 1: among the key/value dates (``kv_dated``), the first priority group of the
    page's kind that has one (``kv_priority``), and within it the date scored highest (then
    page order). No score floor, except that a weak key's date (weak, weak_last) must score
    above ``weak_min_score``. The score is the model's, else the rules'. A range keeps its
    end. Its confidence is that score (the canon's kv when there is none)."""
    prof = prof or profile()
    groups = prof.kv_priority.get(kind) or prof.kv_priority.get("other") or []
    rank = {name: i for i, group in enumerate(groups) for name in group}

    def score(item: dict[str, Any]) -> float:
        value = item.get("confidence")
        return float(value) if value is not None else prof.confidence["kv"]

    # Only the tiers listed for the page's kind; a weak key's date needs a score above the floor.
    dated = [
        it for it in kv_dated(candidates)
        if _group(it, prof, rank, kind) in rank
        and (relaxed or it.get("tier") != "weak" or score(it) > prof.weak_min_score or weak_edge(it, prof))
    ]
    if not dated:
        return None
    # 2026-12-13 (user): a sticky header date (patient banner, a header line repeated on every page;
    # mark_sticky) gets the last preference: taken only when the page has no other date.
    own = [it for it in dated if not is_sticky(it)]
    item = min(own or dated, key=lambda it: (rank[_group(it, prof, rank, kind)], -score(it)))
    # Two different dates each scored above 0.80: flagged D7 and the confidence cut by the gap.
    strong = [it for it in dated if score(it) > STRONG_SCORE and it.get("tier") not in ("admit", "discharge")]
    strong_dates = {str(it["iso"]) for it in strong}
    if item.get("tier") in ("admit", "discharge"):
        # The admit / discharge backup (a misclassified discharge page) keeps the pair.
        return admit_discharge_date(_kv_stay(dated), prof)
    iso, iso_to = str(item["iso"]), str(item.get("iso_to") or "")
    is_pair = is_iso_date(iso_to) and iso_to > iso
    group = _group(item, prof, rank, kind)
    rivals = [it for it in dated if _group(it, prof, rank, kind) == group and str(it["iso"]) != iso
              and score(it) >= 0.8 * score(item)]
    # 2026-11-20 (user): the confidence is the row the shown date came from; when several rows
    # hold that same date, KV Extract's selected (accepted) one.
    source = next((it for it in dated if it.get("selected") and str(it["iso"]) == iso
                   and str(it.get("iso_to") or "") == iso_to), item)
    found = PageDate(iso, iso_to if is_pair else iso, kv_confidence(item, prof, conflict=bool(rivals)),
                     str(item.get("keyword") or ""), "kv", is_pair=is_pair, reported=kv_reported(source, dated),
                     tier=group, sticky=is_sticky(item))
    if len(strong_dates) >= 2 and item in strong:
        best_rival = max(score(it) for it in strong if str(it["iso"]) != iso)
        gap = round(abs(score(item) - best_rival), 4)
        factor = strong_penalty(gap)
        found.strong_rivals = len(strong_dates) - 1
        found.strong_gap = gap
        found.confidence *= factor
        found.reported = (found.reported if found.reported is not None else conf.backup()) * factor
    if (not relaxed and item.get("tier") == "weak" and score(item) <= prof.weak_min_score
            and prof.weak_edge_max_confidence > 0):
        # 2026-12-02 (user): a weak date kept by weak_edge: its model score (2026-12-04), capped.
        cap = prof.weak_edge_max_confidence
        found.confidence = min(found.confidence, cap)
        found.reported = min(found.reported, cap) if found.reported is not None else cap
    if group in ("keyless", "keyless_body"):
        # 2026-12-31 (user, DOS overhaul): a keyless date is lower -- score x 0.70, at most 0.60 (body) / 0.50
        # (header / footer).
        cap = prof.keyless.get("body_max" if group == "keyless_body" else "edge_max", 0.6)
        value = min(cap, score(item) * prof.keyless.get("factor", 0.7))
        found.confidence = min(found.confidence, value)
        found.reported = min(found.reported if found.reported is not None else value, value)
    return found


def weak_edge(item: dict[str, Any], prof: Optional[DosProfile] = None) -> bool:
    """2026-12-02 (user): a weak key's date the model scored under ``weak_min_score`` still
    counts when KV Extract accepted and selected it and the rules scored it at
    ``weak_edge.min_rule_score`` or more, at any model score and anywhere on the page. Its
    confidence: its model score (2026-12-04), capped at ``weak_edge.max_confidence`` (0.30)."""
    prof = prof or profile()
    if prof.weak_edge_rule_score <= 0 or not item.get("selected"):
        return False
    rule = item.get("rule_score")
    return rule is not None and float(rule) >= prof.weak_edge_rule_score


def kv_reported(item: dict[str, Any], dated: Optional[list[dict[str, Any]]] = None) -> float:
    """A key/value date's stored confidence: the row's own (``kv_confidence`` from staging:
    model_score alone since 2026-12-04, user; 0.60 with rules only;
    2026-11-20, user: the winning row's, no longer cut to ``flipped`` when the rules' priority
    picked another date than the model's best); ``confidence.backup`` when the row has none."""
    value = item.get("kv_confidence")
    if value is not None:
        return float(value)
    if item.get("confidence") is None:
        return conf.backup()
    return conf.chosen(float(item["confidence"]), module="dos")


def kv_confidence(item: dict[str, Any], prof: Optional[DosProfile] = None, *, conflict: bool = False) -> float:
    """A key/value date's confidence (modules/confidence.py): the model's score,
    lifted by the rules' score when the rules read the date too; the rules' score alone
    (the canon's kv without one) times ``no_model``; times ``conflict`` when another
    date of its priority group scores close to it."""
    prof = prof or profile()
    value, rule = item.get("confidence"), item.get("rule_score")
    reasons = ["conflict" if conflict else ""]
    if value is None:
        return conf.score(prof.confidence["kv"], "no_model", *reasons, module="dos")
    if item.get("model_scored", True):  # a score with no flag is the model's (older staging)
        base = conf.backed(float(value), float(rule)) if rule is not None else float(value)
        return conf.score(base, *reasons, module="dos")
    return conf.score(float(value), "no_model", *reasons, module="dos")


def _kv_stay(candidates: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """The highest-scoring admit and discharge dates among the candidates."""
    stay: dict[str, dict[str, Any]] = {}
    for item in candidates:
        tier = item.get("tier")
        if tier in ("admit", "discharge") and len(str(item.get("iso") or "")) == 10:
            best = stay.get(tier)
            if best is None or float(item.get("confidence") or 0) > float(best.get("confidence") or 0):
                stay[tier] = item
    return stay


def admit_discharge_date(
    kv_stay: dict[str, dict[str, Any]],
    prof: Optional[DosProfile] = None,
    reports: Optional[list[dict[str, Any]]] = None,
) -> Optional[PageDate]:
    """Discharge pages: the stay's Admit (From) and Discharge (To) dates, ahead of every other.

    ``kv_stay`` holds the key/value extractor's best ``admit`` / ``discharge`` date for the
    page. A discharge date before the admit date is ignored; one date alone is both From and To."""
    prof = prof or profile()

    reported: dict[str, float] = {}

    def side(cls: str) -> tuple[str, float | None, str] | None:
        item = kv_stay.get(cls)
        if item and len(str(item.get("iso") or "")) == 10:
            reported[cls] = kv_reported(item)
            return str(item["iso"]), kv_confidence(item, prof), str(item.get("keyword") or cls)
        return None

    admit, discharge = side("admit"), side("discharge")
    if admit and discharge and discharge[0] < admit[0]:
        discharge = None
    if admit and discharge is None and reports:
        # 2026-11-01 (user): no discharge date: the Report Date on or after the admit date.
        later = [it for it in reports if str(it.get("iso") or "") >= admit[0]]
        if later:
            best = max(later, key=lambda it: float(it.get("confidence") or 0))
            discharge = (str(best["iso"]), conf.score(kv_confidence(best, prof), "fallback", module="dos"),
                         str(best.get("keyword") or "report date"))
            reported["discharge"] = conf.backup()  # a rule stood the Report Date in
    used = [s for s in (admit, discharge) if s]
    if not used:
        return None
    start = (admit or discharge)[0]
    end = (discharge or admit)[0]
    # Both ends must be right: the weaker side's.
    kv_scores = [s[1] for s in used if s[1] is not None]
    confidence = min(kv_scores)
    # Stored: the weaker side's (2026-11-14): its KV model score, a rules-only side a backup.
    return PageDate(start, end, confidence, "+".join(s[2] for s in used), "admit_discharge",
                    is_pair=end != start, kv_backed=bool(kv_scores),
                    reported=min(reported.values()) if reported else conf.backup())


def signature_page_date(signature_dates: list[str], prof: Optional[DosProfile] = None) -> Optional[PageDate]:
    """2026-11-01 (user): the last electronic signature's date (the main doctor's) on the page."""
    prof = prof or profile()
    dated = [iso for iso in signature_dates if is_iso_date(iso)]
    if not dated:
        return None
    return PageDate(dated[-1], dated[-1], conf.score(prof.confidence.get("signature", 0.6), "no_model", module="dos"),
                    "electronic signature", "signature")


# --- date formats ------------------------------------------------------------


def is_old(iso: Optional[str], prof: Optional[DosProfile] = None) -> bool:
    """A date before the profile's old_before_year (2026-11-23, user: 2011 dates read as DOS)."""
    prof = prof or profile()
    match = re.match(r"(\d{4})-", str(iso or ""))
    return bool(prof.old_before_year and match and int(match.group(1)) < prof.old_before_year)


def below_floor(iso: Optional[str], prof: Optional[DosProfile] = None) -> bool:
    """2026-12-18 (user: "how are we getting dates in 1979? ... DOS can't be less than 2015", "put 2020 then"): a date
    before the profile's floor_year is never a date of service (a birth date, a history date)."""
    prof = prof or profile()
    match = re.match(r"(\d{4})-", str(iso or ""))
    return bool(prof.floor_year and match and int(match.group(1)) < prof.floor_year)


def iso_to_mdy(iso: str) -> str:
    """YYYY-MM-DD as MM-DD-YYYY; '' for anything that is not a real ISO date."""
    if not is_iso_date(iso):
        return ""
    y, m, d = iso.split("-")
    return f"{m}-{d}-{y}"


def to_iso_date(mm_dd_yyyy: str) -> Optional[str]:
    if not mm_dd_yyyy or mm_dd_yyyy in ("unknown", "null"):
        return None
    m = re.match(r"^(\d{2})-(\d{2})-(\d{4})$", mm_dd_yyyy.strip())
    if not m:
        return None
    month, day, year = m.groups()
    try:
        datetime(int(year), int(month), int(day))
    except ValueError:
        return None
    return f"{year}-{month}-{day}"


# --- the chart ----------------------------------------------------------------


_MATCH_TYPE = {
    "kv": "kv", "edge": "edge_keyword", "edge_tesseract": "edge_keyword_tesseract",
    "admit_discharge": "admit_discharge", "dictation": "dictation_date",
    "keyword_pass": "keyword_pass", "signature": "signature_date",
}


def _row(page: dict, page_date: Optional[PageDate], prof: DosProfile) -> dict:
    """One output row. MM-DD-YYYY columns plus their ISO twins.

    The document-level columns are the page's own date (DOS_DEFAULT_DATE when
    it has none); nothing is carried from another page here."""
    if page_date is not None and not (is_iso_date(page_date.dos_from) and is_iso_date(page_date.dos_to)):
        # Never fail a chart on one unreadable date: the page is treated as undated.
        logger.warning("DOS: page %s dropped an unreadable date %r..%r (%s)", page.get("page_name"),
                       page_date.dos_from, page_date.dos_to, page_date.source)
        page_date = None
    doc_from = page_date.dos_from if page_date else prof.default_date
    doc_to = page_date.dos_to if page_date else prof.default_date
    if page_date is None:
        match_type = "no_date_found"
    elif page_date.is_pair:
        match_type = "admit_discharge_pair"
    else:
        match_type = _MATCH_TYPE[page_date.source]
    return {
        "page_name": page.get("page_name") or str(page.get("page")),
        "page_number": page.get("page"),
        "dos_from": iso_to_mdy(page_date.dos_from) if page_date else "",
        "dos_to": iso_to_mdy(page_date.dos_to) if page_date else "",
        "dos_from_iso": page_date.dos_from if page_date else "",
        "dos_to_iso": page_date.dos_to if page_date else "",
        "doc_dos_from": iso_to_mdy(doc_from),
        "doc_dos_to": iso_to_mdy(doc_to),
        "doc_dos_from_iso": doc_from,
        "doc_dos_to_iso": doc_to,
        "match_type": match_type,
        "final_dos": page_date.dos_from if page_date else "",
        "keyword": page_date.keyword if page_date else None,
        # 2026-11-14 (section 12): the stored confidence; no DOS -> none.
        "confidence": round(page_date.stored_confidence, 4) if page_date else None,
        "page_source": page_date.source if page_date else "",
        "kv_backed": bool(page_date and (page_date.source == "kv" or page_date.kv_backed)),
        "is_default": page_date is None,
        "llm_flags": page.get("llm_flags") or [],
        "sticky": bool(page_date and page_date.sticky),
        "tier": page_date.tier if page_date else "",
    }


PROGRESS_NOTE = "Progress Note"


def neighbour_flags(order: list[str], dos: dict[str, Optional[str]], families: dict[str, str],
                    confidence: dict[str, Optional[float]]) -> dict[str, dict[str, Any]]:
    """D6 (2026-12-09, user: "if DOS extracted in a page marked Progress Note <> 2 neighboring Progress
    Notes - then flag for LLM"): a Progress Note page whose extracted DOS differs from the DOS of both
    its neighbours, each a Progress Note with a DOS. ``order``: the chart's pages in order, blank / junk
    pages left out (they are nobody's neighbour); page name -> DOS (ISO), family, confidence."""
    from common.llm_flags import flag

    out: dict[str, dict[str, Any]] = {}
    for i in range(1, len(order) - 1):
        before, page, after = order[i - 1], order[i], order[i + 1]
        if not all(families.get(n) == PROGRESS_NOTE and dos.get(n) for n in (before, page, after)):
            continue
        if dos[page] != dos[before] and dos[page] != dos[after]:
            out[page] = flag("D6", confidence.get(page), previous=dos[before], next=dos[after])
    return out


_ANY_DATE_RE = re.compile(r"\b\d{1,4}[/.-]\d{1,2}[/.-]\d{2,4}\b|\b[A-Za-z]{3,9}\.?\s+\d{1,2},?\s+\d{4}\b")
_BIRTH_RE = re.compile(r"\b(dob|d\.o\.b|birth|born|nacimiento|f\.?\s?nac)", re.IGNORECASE)


def _undated_note_has_date(page_text: str) -> bool:
    """D12: a date printed on a line that is not a birth-date line."""
    return any(_ANY_DATE_RE.search(line) and not _BIRTH_RE.search(line) for line in (page_text or "").splitlines())


def llm_flags(page_text: str, found: Optional[PageDate], candidates: list[dict[str, Any]], kind: str,
              prof: DosProfile) -> list[dict[str, Any]]:
    """D1-D5 (2026-12-06, user; llm_canon.json flags): the very bad, unsure DOS picks for the LLM
    stage. Only what the page itself shows (no continuity):

    D1 a date was read but its confidence is under 0.40;
    D2 the pick comes only from a weak source (a weak / weak-last / keyless key or the signature
       date) and its confidence is under 0.30;
    D3 the pick is a date before 2020 taken by the old-date rule;
    D4 a DOS label is on the page but no date was read;
    D5 2+ different dates in the page kind's top key/value priority group and the pick under 0.50;
    D7 two different dates each scored above 0.80 (2026-12-13, user): always sent;
    D12 a Progress Note page with no DOS that still prints a date (not a birth date) (2026-12-29, user:
        a Spanish note title "Nota de Progreso - 1 8/15/2024" was never read).
    """
    from common.llm_flags import flag, threshold

    out: list[dict[str, Any]] = []
    conf_ = round(found.stored_confidence, 4) if found is not None else None
    source = found.source if found is not None else ""
    numbers = {"source": source, "tier": found.tier if found is not None else "", "kind": kind}
    if found is not None and conf_ is not None and conf_ < float(threshold("D1", "confidence_below", 0.40)):
        out.append(flag("D1", conf_, **numbers))
    weak = (source in set(threshold("D2", "weak_sources", []))
            or (source == "kv" and found is not None and found.tier in set(threshold("D2", "weak_tiers", []))))
    if found is not None and weak and conf_ is not None and conf_ < float(threshold("D2", "confidence_below", 0.30)):
        out.append(flag("D2", conf_, **numbers))
    if found is not None and found.old_rule:
        out.append(flag("D3", conf_, **numbers, year=int(found.dos_from[:4])))
    if found is None:
        label = next((m.group(0) for m in prof.label_re.finditer(page_text or "")
                      if prof.label_class.get(_letters(m.group(0).lower())) == "encounter"), None)
        if label:
            out.append(flag("D4", None, **numbers, label=label[:40]))
        elif kind == "note" and threshold("D12", "enabled", True) and _undated_note_has_date(page_text):
            out.append(flag("D12", None, **numbers))
    if found is not None and found.strong_rivals:
        out.append(flag("D7", conf_, **numbers, rivals=found.strong_rivals, gap=found.strong_gap))
    groups = prof.kv_priority.get(kind) or prof.kv_priority.get("other") or []
    rank = {name: i for i, group in enumerate(groups) for name in group}
    dated = [it for it in kv_dated(candidates) if _group(it, prof, rank, kind) in rank]
    if dated and found is not None:
        top = min(rank[_group(it, prof, rank, kind)] for it in dated)
        dates = {str(it["iso"]) for it in dated if rank[_group(it, prof, rank, kind)] == top}
        if (len(dates) >= int(threshold("D5", "min_dates", 2))
                and (conf_ is None or conf_ < float(threshold("D5", "confidence_below", 0.50)))):
            out.append(flag("D5", conf_, **numbers, dates=len(dates)))
    return out


_BODY_SKIP_RE = re.compile(
    r"\b(?:dob|d\.o\.b|birth|born|nacimiento|printed|print|faxed|fax|sent|signed|e-?signed|received|page\s+\d+\s+of|"
    r"last|next|follow|due|prior|previous|since|until|expires?|expiration|scheduled|appointment|recall|return|"
    r"onset|diagnosed|history|admit\w*|discharg\w*|amend\w*|revised|effective|created|updated|modified)\b", re.IGNORECASE)


def body_keyless_dates(page_text: str, prof: Optional[DosProfile] = None) -> list[dict[str, Any]]:
    """2026-12-31 (user, DOS overhaul doc section 1-2): the page's keyless body dates -- a date that is the only
    date on its line, outside the first / last ``keyless.edge_lines`` lines (the header / footer: the extractor reads
    those), on a line of at most ``keyless.max_line_words`` words with no birth, stamp, past / future or stay word.
    Read after the key / value model, unscored: ``keyless.body_score`` stands in for the score."""
    from modules.extraction.util.dates import canonical_date

    prof = prof or profile()
    edge = int(prof.keyless.get("edge_lines", 3))
    max_words = int(prof.keyless.get("max_line_words", 16))
    lines = [ln.strip() for ln in (page_text or "").splitlines() if ln.strip()]
    body = lines[edge:len(lines) - edge] if len(lines) > 2 * edge else []
    out: list[dict[str, Any]] = []
    for line in body:
        found = _ANY_DATE_RE.findall(line)
        if len(found) != 1 or "|" in line or len(line.split()) > max_words or _BODY_SKIP_RE.search(line):
            continue
        iso = canonical_date(found[0])
        if not is_iso_date(iso) or below_floor(iso, prof):
            continue
        out.append({"iso": iso, "iso_to": "", "raw": found[0], "sentence": line[:200], "region": "keyless_body",
                    "tier": "keyless", "keyword": "", "confidence": prof.keyless.get("body_score", 0.6),
                    "model_scored": False, "rule_score": None, "selected": False,
                    "kv_confidence": prof.keyless.get("body_score", 0.6)})
    return out


def detect_dos_per_page(
    text: str,
    *,
    kv_dates: Optional[dict[str, list[dict[str, Any]]]] = None,
    page_families: Optional[dict[str, str]] = None,
    signature_dates: Optional[dict[str, list[str]]] = None,
    page_paths: Optional[dict[str, str]] = None,
) -> list[dict]:
    """One row per page. On a discharge page, its Admit / Discharge pair first
    (``admit_discharge_date``). Then the key/value date chosen by the page kind's priority,
    else (none, or one under ``signature_fallback_below``) the last electronic signature's
    date, else nothing. Only the dates KV Extract read count: no label search at the page's
    first / last words, no dictated date, no print-date rule (2026-12-12, user).

    ``kv_dates`` maps a page name to every key/value date the rules accepted (``iso``,
    optional ``iso_to``, ``tier``, ``keyword``, ``confidence`` = the model's score).
    ``page_families`` maps a page name to its classification L1 (the page kind); a page
    without one is "other". ``signature_dates`` maps a page name to its signature dates.
    """
    prof = profile()
    mark_sticky(kv_dates or {})
    pages: list[dict] = []
    founds: list[Optional[PageDate]] = []
    for page in split_ocr_into_pages(text):
        page_text = text[page["start"] : page["end"]]
        cleaned = re.sub(
            r"-----\s*Page\s*\d+[^\n]*-----\s*", "", page_text, flags=re.IGNORECASE
        )
        cleaned = re.sub(r"[#\-*_=]", "", cleaned)
        if re.sub(r"\s+", " ", cleaned).strip().upper() == "UNACCEPT":
            break
        page_name = page.get("page_name") or ""

        # The key/value date, by the page kind's priority; a discharge page's stay first.
        # 2026-12-18 (user): a date before floor_year is no candidate at all.
        candidates = [c for c in (kv_dates or {}).get(page_name) or []
                      if not below_floor(str(c.get("iso") or ""), prof)]
        kind = page_kind((page_paths or page_families or {}).get(page_name, ""), prof)
        # 2026-12-31 (user, DOS overhaul): the body's keyless dates, after every keyed date in the group order.
        candidates += body_keyless_dates(page_text, prof)

        def choose(cands: list[dict[str, Any]], allow_old: bool) -> Optional[PageDate]:
            """The decision chain; without ``allow_old`` a date before old_before_year is no
            candidate anywhere in it (2026-11-23, user)."""
            def recent(iso: Optional[str]) -> bool:
                return allow_old or not is_old(iso, prof)

            cands = [c for c in cands if recent(str(c.get("iso") or ""))]
            found = None
            if kind == "discharge":
                dated = kv_dated(cands)
                reports = [it for it in dated if str(it.get("keyword") or "").strip().casefold()
                           in prof.report_as_discharge_keys]
                found = admit_discharge_date(_kv_stay(dated), prof, reports)
            if found is None:
                found = kv_page_date(cands, kind, prof)
            # 2026-11-01 (user): no DOS, or a weak one: the last electronic signature's date. 2026-12-31 (DOS overhaul):
            # only on a Notes page, and only when no date was found (keyless dates come first).
            if kind in prof.signature_kinds and found is None:
                sig = [d for d in (signature_dates or {}).get(page_name) or []
                       if recent(to_iso_date(d) or d) and not below_floor(to_iso_date(d) or d, prof)]
                signed = signature_page_date(sig, prof)
                if signed is not None:
                    found = signed
            return found

        # 2026-11-23 (user): dates before old_before_year (2020) are deprioritised -- the chain runs
        # without them first; an old date is taken only when nothing recent was found, or only a
        # weak one (under old_strong_at) and the old one is stronger.
        found = choose(candidates, allow_old=not prof.old_before_year)
        if prof.old_before_year and (found is None or found.confidence < prof.old_strong_at):
            old_found = choose(candidates, allow_old=True)
            if old_found is not None and (found is None or old_found.confidence > found.confidence):
                found = old_found
                if is_old(found.dos_from, prof):
                    found.old_rule = True
        floor = prof.min_confidence_by_family.get(((page_families or {}).get(page_name) or "").strip().casefold())
        if found is not None and floor is not None and found.stored_confidence <= floor:
            # 2026-12-09 (user): "Inside Demographics pages - a low model probability date - drop".
            found = None

        page["llm_flags"] = llm_flags(page_text, found, candidates, kind, prof)
        pages.append(page)
        founds.append(found)
    # 2026-12-04 (user): no neighbour step -- a page keeps its own date or none (was: an undated
    # or weak page between two agreeing pages took their date; a stray one was dropped).
    return [_row(page, found, prof) for page, found in zip(pages, founds)]
