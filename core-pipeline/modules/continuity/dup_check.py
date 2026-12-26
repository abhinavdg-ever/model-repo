"""Duplicates after continuity (2026-12-23, user: "Duplicates: logic and LLM calls"; docs/specials/DUPLICATE_LOGIC.md
is the description). A page is a duplicate in one of four cases, tried in this order -- a paired page is not tested
again:

1. **Whole encounter copy** -- the same Final DOS, the same page count, every page pair 0.98+ with no hard block:
   code says Yes.
4. **Contained** -- an encounter (or a run of 2+ of its pages) inside another, reflowed, near or partial, or a
   standalone page inside one page of an encounter: code scores the group, the LLM always decides (DU1, DU2,
   DU3, DU6).
2. **Standalone page** -- a page that is its own encounter: a 100% match (not short) is a duplicate in code;
   0.95 up to 100% goes to the LLM (DU4); 3+ pages matching each other are one LLM item (DU8).
3. **Junk repeat** -- a Junk page, or a Main page copying one: not short and 0.98+ in code; 0.95-0.98, or short
   after a duplicate, to the LLM (DU5).

Plus DU7 (a hard block that may be an OCR misread) and DU9 (a page repeated inside its own encounter).

Two layers: **Final** is the code's verdict alone (``decide(plan)``); **Final (LLM)** starts as Final and only the
duplicate LLM's answers at 0.90 or more change it (``decide(plan, answers, llm=True)``). Final is written to
blank_junk_classification pass 3 (``PASS_NO``) and its duplicates join their original's document; Final (LLM)
goes to staging/llm_answers.json (stage "duplicates"), which llm_final copies onto imaging_final_llm.
Thresholds: ``blank_junk_context_canon.json`` -> ``duplicate_logic``.
"""
from __future__ import annotations

import difflib
import logging
import math
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional, Sequence

logger = logging.getLogger(__name__)

PASS_NO = 3
FOUND_AFTER = "found after continuity"
LLM_OFF = "code (LLM off)"


def enabled() -> bool:
    """Always (2026-12-23, user: "one decider"): DUPLICATE_CHECK_AT is no longer read."""
    return True


def clear(conn: Any, chart_id: int, page_ids: Sequence[int]) -> None:
    """Drop the chart's pass-3 (duplicate check) rows and re-stamp the final verdicts."""
    from common.db import delete_blank_junk, mark_blank_junk_final

    delete_blank_junk(conn, chart_id, PASS_NO, list(page_ids))
    mark_blank_junk_final(conn, chart_id)


def _dates(row: dict[str, Any]) -> frozenset[str]:
    return frozenset(str(d) for d in (row.get("final_dos_from"), row.get("final_dos_to")) if d)


# --- the comparison (pure: no database) ------------------------------------------------------------

from modules.ocr.same_engine import ORDER as ENGINES  # noqa: E402 - the one same-engine rule

SCORE_ENGINE = "docling"  # the score reads Docling (it runs on every page); else the first engine both pages have
YES, NO, LLM = "yes", "no", "llm"
CASE1, CASE2, CASE3, CASE4 = "1", "2", "3", "4"
SHAPE_CONTAINED, SHAPE_REPRINT, SHAPE_PARTIAL, SHAPE_NEAR, SHAPE_LOOSE = "4a", "4b", "4c", "4d", "4e"
RULE = {CASE1: "Case 1 whole encounter copy", CASE2: "Case 2 standalone page", CASE3: "Case 3 junk repeat",
        SHAPE_CONTAINED: "Case 4a encounter inside encounter", SHAPE_REPRINT: "Case 4b reflowed reprint",
        SHAPE_PARTIAL: "Case 4c partial copy", SHAPE_NEAR: "Case 4d near copy", SHAPE_LOOSE: "Case 4e loose page",
        "within": "repeated inside its encounter"}
DU1, DU2, DU3, DU4, DU5, DU6, DU7, DU8, DU9 = "DU1", "DU2", "DU3", "DU4", "DU5", "DU6", "DU7", "DU8", "DU9"
SCENARIOS = {DU1: "dup.near_copy", DU2: "dup.contained", DU3: "dup.partial_copy", DU4: "dup.standalone_near",
             DU5: "dup.junk_repeat", DU6: "dup.loose_page", DU7: "dup.blocked", DU8: "dup.group",
             DU9: "dup.within_encounter"}
SHAPE_CASE = {SHAPE_NEAR: DU1, SHAPE_CONTAINED: DU2, SHAPE_REPRINT: DU2, SHAPE_PARTIAL: DU3, SHAPE_LOOSE: DU6}
GROUP = 9
GROUP_MAX = 4  # DU8: up to 4 pages, earliest first
LETTERS = "ABCD"
PAIR_ROLES = (("c", "d"), ("e", "f"), ("g", "h"))  # DU1 / DU2 / DU3 pairs after the first pages (a, b)
POINTER_SHARE = 0.50  # a copy page points to the original page holding at least this share of its words
HANDWRITTEN_TEXT = 0.80  # Case 2: a handwritten / poorly read page with ink 0.90+ and text this much -> DU4
COMMON_GRAM_PAGES = 50  # a 3-gram on more pages than this is boilerplate: it finds no candidates
# The first page's template block (provider, signed, encounter date lines), left out of an encounter's stream.
TEMPLATE = re.compile(r"\b(?:provider|physician|rendering|attending|seen\s+by|signed|signature|encounter\s+date|"
                      r"visit\s+date|date\s+of\s+service|service\s+date|dos|appointment)\b", re.I)
TEMPLATE_LINES = 12
CORE_SECTIONS = (("HPI", re.compile(r"\b(?:hpi|history\s+of\s+present\s+illness)\b", re.I)),
                 ("Exam", re.compile(r"\b(?:physical\s+exam(?:ination)?|exam(?:ination)?)\b", re.I)),
                 ("Assessment/Plan", re.compile(r"\b(?:assessment|plan|impression)\b", re.I)))


def settings(overrides: Optional[dict[str, Any]] = None) -> dict[str, float]:
    """``duplicate_logic`` (dup_rules.DEFAULTS and the canon's numbers)."""
    from modules.blank_junk import dup_rules

    return dup_rules.settings(overrides)


@dataclass
class UnitPage:
    """One compared page (Main or Junk; Blank pages never take part). ``position``: its index among them in
    sequenced order; ``document``: continuity's document (None for a Junk page); ``texts``: {engine: text};
    ``dos``: the document's Final DOS."""

    page_id: int
    position: int
    document: Any
    texts: dict[str, str]
    signed: bool = False
    signature: tuple[str, str] = ("", "")
    needs_image: bool = False
    visual: bool = False  # stage 1's page kind Visual (2026-12-23, user)
    image: Optional[Path] = None
    dos: frozenset[str] = frozenset()
    page_type: str = ""
    image_sha: str = ""
    provider: str = ""  # the header provider, normalised ("" unknown)
    readable: Optional[bool] = None
    match_rate: Optional[float] = None
    page_number: Optional[int] = None
    junk: bool = False
    junk_subtype: Optional[str] = None


@dataclass
class Verdict:
    """One compared pair (``original`` the earlier page until the original is chosen)."""

    original: int
    copy: int
    band: str = NO  # yes / no / llm
    case: str = ""  # 1, 2, 3, 4a-4e, within
    llm: str = ""  # the LLM case when band is llm
    score: float = 0.0
    length_ratio: float = 0.0
    exact: bool = False
    blocks: tuple[str, ...] = ()
    misread: bool = False  # every block may be an OCR misread (DU7)
    differs: tuple[str, ...] = ()  # the differing words (LLM FACTS only; never staged)
    ink: Optional[float] = None
    engine: str = ""
    note: str = ""

    @property
    def strength(self) -> float:
        return 1.0 if self.exact else self.score

    def log(self) -> dict[str, Any]:
        """The band, the case and the score: counts and scores only, no page text."""
        return {"original": self.original, "copy": self.copy, "band": self.band, "case": self.case or None,
                "llm": self.llm or None, "score": round(self.score, 4), "length_ratio": round(self.length_ratio, 4),
                "exact": self.exact, "blocks": list(self.blocks), "misread": self.misread,
                "differing_words": len(self.differs), "ink": None if self.ink is None else round(self.ink, 4),
                "engine": self.engine, **({"note": self.note} if self.note else {})}


def shared_engine(a: UnitPage, b: UnitPage) -> Optional[str]:
    """The same-engine rule: the first engine (Doc Intel, Docling, Tesseract) both pages read."""
    from modules.ocr import same_engine

    return same_engine.shared((a.texts, b.texts))


def in_order_share(short: Sequence[str], long: Sequence[str]) -> float:
    """The share of ``short``'s words found in ``long`` in the same order."""
    if not short:
        return 0.0
    blocks = difflib.SequenceMatcher(None, list(short), list(long), autojunk=False).get_matching_blocks()
    return sum(b.size for b in blocks) / len(short)


def gram_share(short: Sequence[str], long: Sequence[str], n: int) -> tuple[float, int, list[Any]]:
    """(the share of ``short``'s word n-grams found in order in ``long``, the longest run of shared n-grams in a
    row, the matching blocks). Under n words: the in-order word share."""
    if not short or not long:
        return 0.0, 0, []
    blocks = difflib.SequenceMatcher(None, list(short), list(long), autojunk=False).get_matching_blocks()
    if len(short) < n:
        return sum(b.size for b in blocks) / len(short), 0, blocks
    found = sum(max(0, b.size - n + 1) for b in blocks)
    longest = max((b.size - n + 1 for b in blocks), default=0)
    return found / (len(short) - n + 1), max(0, longest), blocks


class Comparer:
    """Page verdicts, bodies cached. ``ink``: (image a, image b) -> the share of ink on the other's, or None."""

    def __init__(self, pages: Sequence[UnitPage], all_texts: dict[str, Sequence[str]], cfg: dict[str, float],
                 image_match: Optional[Callable[[Any, Any], bool]] = None,
                 extra_block: Optional[Callable[[int, int], str]] = None,
                 ink: Optional[Callable[[Any, Any], Optional[float]]] = None) -> None:
        from modules.blank_junk import dup_rules

        self.r = dup_rules
        self.cfg = cfg
        self.by_id = {p.page_id: p for p in pages}
        self.repeated = {e: dup_rules.repeated_band_lines(list(all_texts.get(e) or []), cfg) for e in ENGINES}
        if ink is not None:
            self.ink = ink
        elif image_match is not None:
            self.ink = lambda a, b: 1.0 if image_match(a, b) else 0.0
        else:
            self.ink = dup_rules.image_similarity
        self.extra_block = extra_block
        self._bodies: dict[tuple[int, str], Any] = {}
        self._lines: dict[tuple[int, str], list[str]] = {}
        self._pairs: dict[tuple[int, int], Optional[Verdict]] = {}

    def engine(self, a: UnitPage, b: UnitPage) -> Optional[str]:
        if (a.texts.get(SCORE_ENGINE) or "").strip() and (b.texts.get(SCORE_ENGINE) or "").strip():
            return SCORE_ENGINE
        return shared_engine(a, b)

    def own_engine(self, pid: int) -> Optional[str]:
        page = self.by_id[pid]
        return next((e for e in (SCORE_ENGINE, *ENGINES) if (page.texts.get(e) or "").strip()), None)

    def lines(self, pid: int, engine: str) -> list[str]:
        key = (pid, engine)
        if key not in self._lines:
            text = self.by_id[pid].texts.get(engine) or ""
            self._lines[key] = [ln for ln in self.r.body_text(text, self.repeated[engine], self.cfg).splitlines()
                                if ln.strip()]
        return self._lines[key]

    def body(self, pid: int, engine: str) -> Any:
        key = (pid, engine)
        if key not in self._bodies:
            self._bodies[key] = self.r.folded("\n".join(self.lines(pid, engine)))
        return self._bodies[key]

    def words(self, pid: int) -> int:
        """Body words on the page's own score engine (Docling, else its first engine with text)."""
        engine = self.own_engine(pid)
        return self.body(pid, engine).count if engine else 0

    def short(self, pid: int) -> bool:
        return self.words(pid) <= int(self.cfg["short_words"])

    def score(self, ba: Any, bb: Any) -> tuple[float, bool]:
        """(page score, exact): word 3-gram overlap over the longer page; 1.00 = the same body."""
        exact = bool(ba.exact_key) and ba.exact_key == bb.exact_key
        if exact:
            return 1.0, True
        share = self.r.word_share(ba, bb)
        return (share if share < 0.5 else self.r.gram_score(ba, bb)), False

    def compare(self, x: int, y: int) -> Optional[Verdict]:
        """The pair's verdict with its hard blocks (``x`` the earlier page); None when no shared engine or words."""
        key = (x, y)
        if key not in self._pairs:
            self._pairs[key] = self._compare(x, y)
        return self._pairs[key]

    def _compare(self, x: int, y: int) -> Optional[Verdict]:
        cfg, r = self.cfg, self.r
        a, b = self.by_id[x], self.by_id[y]
        # The Final DOS block: two encounters whose Final DOS differ never pair, not even on the same scan.
        if a.dos and b.dos and a.dos != b.dos:
            return Verdict(x, y, blocks=(r.BLOCK_DOS,))
        if self.extra_block is not None:
            found = self.extra_block(x, y)
            if found:
                return Verdict(x, y, blocks=(found,))
        engine = self.engine(a, b)
        same_scan = bool(a.image_sha) and a.image_sha == b.image_sha
        if engine is None:
            return Verdict(x, y, score=1.0, exact=True, note="same scan") if same_scan else None
        ba, bb = self.body(x, engine), self.body(y, engine)
        if not ba.tokens or not bb.tokens:
            return Verdict(x, y, score=1.0, exact=True, note="same scan") if same_scan else None
        s, exact = self.score(ba, bb)
        small, big = sorted((ba.count, bb.count))
        v = Verdict(x, y, score=round(s, 4), length_ratio=round(small / big if big else 0.0, 4), exact=exact,
                    engine=engine, note="same scan" if same_scan else "")
        if same_scan and not exact:
            # The same image hash, but the OCR text differs: the LLM looks (DU7).
            v.blocks, v.misread = (r.BLOCK_SCAN,), True
            return v
        if s < HANDWRITTEN_TEXT and not same_scan:
            return v  # too far apart to be worth the block checks
        out: list[str] = []
        mine, theirs = set(ba.words - bb.words), set(bb.words - ba.words)
        numbers = any(ba.numeric(w) for w in mine) or any(bb.numeric(w) for w in theirs)
        if numbers:
            out.append(r.BLOCK_NUMBERS)
        if a.signed != b.signed or (a.signed and a.signature != b.signature):
            out.append(r.BLOCK_SIGNATURE)
        if a.provider and b.provider and a.provider != b.provider:
            out.append(r.BLOCK_PROVIDER)
        if v.length_ratio < float(cfg["length_min"]):
            out.append(r.BLOCK_LENGTH)
        if min(ba.count, bb.count) <= int(cfg["short_words"]) or a.needs_image or b.needs_image:
            v.ink = self.ink(a.image, b.image)
            if v.ink is None or v.ink < float(cfg["ink_match"]):
                out.append(r.BLOCK_IMAGE)
        v.blocks = tuple(out)
        read = {w for k in mine for w in ba.raw.get(k, (k,))} | {w for k in theirs for w in bb.raw.get(k, (k,))}
        v.differs = tuple(sorted(read))[:12]  # the words as read (LLM FACTS only)
        v.misread = bool(out) and self._misread(a, b, v, mine, theirs)
        return v

    def _misread(self, a: UnitPage, b: UnitPage, v: Verdict, mine: set[str], theirs: set[str]) -> bool:
        """Every block may be an OCR misread: dates / numbers 2 characters or fewer apart, the signer read
        differently (both signed), ink 75-90%. Provider and length blocks are never sent."""
        r, cap = self.r, int(self.cfg["misread_max_edits"])
        for block in v.blocks:
            if block == r.BLOCK_NUMBERS:
                if not r.misread_only(sorted(mine), sorted(theirs), cap):
                    return False
            elif block == r.BLOCK_SIGNATURE:
                if not (a.signed and b.signed) or not all(
                        r.edits(p, q, cap) <= cap for p, q in zip(a.signature, b.signature)):
                    return False
            elif block == r.BLOCK_IMAGE:
                if v.ink is None or v.ink < float(self.cfg["ink_llm_low"]):
                    return False
            else:
                return False
        return True

    def better(self, p: int, q: int) -> Optional[int]:
        """The page that clearly reads better (readable over not; else OCR match 0.10+ higher), or None."""
        a, b = self.by_id[p], self.by_id[q]
        if a.readable is not None and b.readable is not None and a.readable != b.readable:
            return p if a.readable else q
        if a.match_rate is not None and b.match_rate is not None and abs(a.match_rate - b.match_rate) >= 0.10:
            return p if a.match_rate > b.match_rate else q
        return None

    def visual_copy(self, v: "Verdict") -> bool:
        """2026-12-23 (user: "For Visual pages duplicate? -- Yes"): a Visual page whose text matches 100% and
        whose ink matches (no hard block: the image block already checked 0.90+) is a duplicate in code, even
        when short."""
        pages = (self.by_id[v.original], self.by_id[v.copy])
        return any(p.visual for p in pages) and v.exact and not v.blocks \
            and v.ink is not None and v.ink >= float(self.cfg["ink_match"])

    def poorly_read(self, pid: int) -> bool:
        page = self.by_id[pid]
        return page.needs_image or page.readable is False or (page.match_rate is not None and page.match_rate < 0.80)


@dataclass
class Unit:
    """One continuity document of Main pages."""

    document: Any
    pages: list[int]
    dos: frozenset[str] = frozenset()
    provider: str = ""
    progress_note: bool = False

    @property
    def standalone(self) -> bool:
        """A one-page encounter that is not a Progress Note (Case 2); a one-page Progress Note is an encounter."""
        return len(self.pages) == 1 and not self.progress_note

    @property
    def encounter(self) -> bool:
        return not self.standalone


@dataclass
class EncounterEdge:
    """Case 1 (code Yes) or a Case 4 item: ``pairs`` map each copy page to its original page."""

    original: Any  # document
    duplicate: Any  # document
    pairs: list[Verdict]
    case: str  # CASE1 or a shape 4a-4d
    match: float = 0.0  # Case 1: the lowest pair score; Case 4: the group score
    candidates: list[tuple[Any, float]] = field(default_factory=list)  # other originals (an encounter matching 2+)
    core: str = ""  # Case 4 core check: the core section that differs in a date or value ("" none)


@dataclass
class Ask:
    """One LLM item: its case, the page it is keyed on, and the (original, copy, score) pairs its answer applies
    to. DU8 carries its pages (``group``) instead."""

    case: str
    key: int
    targets: list[tuple[int, int, float]] = field(default_factory=list)
    verdict: Optional[Verdict] = None
    edge: Optional[EncounterEdge] = None
    group: list[int] = field(default_factory=list)
    sure_pairs: list[tuple[int, int]] = field(default_factory=list)
    prev: Optional[int] = None  # DU5: the previous page
    first: Optional[int] = None  # DU9: the encounter's first page


@dataclass
class Plan:
    comparer: Comparer
    units: dict[Any, Unit]
    edges: list[EncounterEdge]  # Case 1 edges (code Yes) and Case 4 items
    page_pairs: list[Verdict]  # Case 2 / Case 3 / DU9 pairs (yes or llm)
    groups: list[list[int]]  # DU8
    asks: dict[int, Ask]
    judged: dict[int, list[Verdict]]  # every page's verdicts (closest page, the No confidence)
    log: list[dict[str, Any]]
    copies: list[Verdict] = field(default_factory=list)  # a 100% pair a hard block stopped: "Copy of N" only
    encounter_match: dict[int, float] = field(default_factory=dict)  # page -> its encounter's best group score
    previous: dict[int, Optional[int]] = field(default_factory=dict)  # page -> the nearest earlier compared page


def _component_groups(nodes: list[int], edges: list[tuple[int, int]]) -> list[list[int]]:
    parent = {n: n for n in nodes}

    def root(n: int) -> int:
        while parent[n] != n:
            parent[n] = parent[parent[n]]
            n = parent[n]
        return n

    for a, b in edges:
        parent[root(a)] = root(b)
    out: dict[int, list[int]] = {}
    for n in nodes:
        out.setdefault(root(n), []).append(n)
    return list(out.values())


def _gram_index(c: Comparer, pids: Sequence[int]) -> tuple[dict[int, frozenset[Any]], dict[Any, list[int]]]:
    """Each page's word 3-grams, and an index 3-gram -> pages (a 3-gram on more than COMMON_GRAM_PAGES pages
    is dropped: boilerplate finds no candidates). Candidates come from this index, never an all-pairs loop."""
    grams: dict[int, frozenset[Any]] = {}
    index: dict[Any, list[int]] = {}
    for pid in pids:
        engine = c.own_engine(pid)
        g = c.body(pid, engine).grams if engine else frozenset()
        grams[pid] = g
        for gram in g:
            index.setdefault(gram, []).append(pid)
    return grams, {k: v for k, v in index.items() if len(v) <= COMMON_GRAM_PAGES}


def _candidates(grams: dict[int, frozenset[Any]], index: dict[Any, list[int]], pids: set[int],
                share: float) -> set[tuple[int, int]]:
    """Unordered page pairs of ``pids`` sharing at least ``share`` of the smaller page's 3-grams."""
    out: set[tuple[int, int]] = set()
    for pid in pids:
        counts: dict[int, int] = {}
        for gram in grams.get(pid) or ():
            for other in index.get(gram) or ():
                if other != pid and other in pids:
                    counts[other] = counts.get(other, 0) + 1
        for other, n in counts.items():
            need = share * max(1, min(len(grams[pid]), len(grams[other])))
            if n >= need:
                out.add((min(pid, other), max(pid, other)))
    return out


def plan(pages: Sequence[UnitPage], all_texts: dict[str, Sequence[str]], *, cfg: Optional[dict[str, float]] = None,
         image_match: Optional[Callable[[Any, Any], bool]] = None,
         extra_block: Optional[Callable[[int, int], str]] = None,
         ink: Optional[Callable[[Any, Any], Optional[float]]] = None, chart_pages: Optional[int] = None) -> Plan:
    """Cases 1, 4, 2, 3 and DU9 in order; every code Yes and every LLM item with its case, pages and scores."""
    cfg = cfg or settings()
    c = Comparer(pages, all_texts, cfg, image_match, extra_block, ink)
    ordered = sorted(pages, key=lambda p: p.position)
    pos = {p.page_id: p.position for p in pages}
    # 2026-12-23 (user: "duplicate range can't be more than 50 pages or >10% of the chart whichever is larger"):
    # a copy and its original further apart (in chart pages; encounters first page to first page) are never paired.
    numbers = {p.page_id: p.page_number for p in pages}
    if chart_pages is None:
        chart_pages = max((n for n in numbers.values() if isinstance(n, int)), default=len(pages))
    max_apart = max(int(cfg["range_pages"]), math.ceil(float(cfg["range_pct"]) * max(chart_pages, len(pages))))

    def too_far(x: int, y: int) -> bool:
        a, b = numbers.get(x), numbers.get(y)
        apart = abs(a - b) if isinstance(a, int) and isinstance(b, int) else abs(pos[x] - pos[y])
        return apart > max_apart
    units: dict[Any, Unit] = {}
    for p in ordered:
        if p.junk or p.document is None:
            continue
        u = units.setdefault(p.document, Unit(p.document, [], p.dos))
        u.pages.append(p.page_id)
        if not u.provider and p.provider:
            u.provider = p.provider
    for u in units.values():
        u.progress_note = str(c.by_id[u.pages[0]].page_type or "").strip() == "Progress Note"
    judged: dict[int, list[Verdict]] = {p.page_id: [] for p in pages}
    log: list[dict[str, Any]] = []
    seen: set[tuple[int, int]] = set()
    previous = {p.page_id: (ordered[i - 1].page_id if i else None) for i, p in enumerate(ordered)}

    def judge(x: int, y: int) -> Optional[Verdict]:
        x, y = (x, y) if pos[x] < pos[y] else (y, x)
        if too_far(x, y):
            return None
        v = c.compare(x, y)
        if v is not None and (x, y) not in seen:
            seen.add((x, y))
            judged[x].append(v)
            judged[y].append(v)
            if v.strength >= 0.80 or v.blocks:
                log.append(v.log())
        return v

    paired: set[int] = set()  # pages a case already paired (or held): never tested again
    edges: list[EncounterEdge] = []
    asks: dict[int, Ask] = {}
    encounter_match: dict[int, float] = {}
    encounters = sorted((u for u in units.values() if u.encounter), key=lambda u: pos[u.pages[0]])
    enc_sure, enc_llm = float(cfg["encounter_copy"]), float(cfg["group_min"])

    # Case 1: encounters with the same Final DOS (both present) and the same page count, page k against page k.
    by_key: dict[tuple[frozenset[str], int], list[Unit]] = {}
    for u in encounters:
        if u.dos:
            by_key.setdefault((u.dos, len(u.pages)), []).append(u)
    sure: dict[Any, list[tuple[Unit, list[Verdict]]]] = {}
    forced: set[tuple[Any, Any]] = set()  # pairs that go to Case 4 whatever their shared runs
    for group in by_key.values():
        for i, w in enumerate(group):
            for u in group[:i]:
                if too_far(u.pages[0], w.pages[0]):
                    continue
                found = [judge(x, y) for x, y in zip(u.pages, w.pages)]
                if all(f is not None and f.strength >= enc_sure and not f.blocks for f in found):
                    sure.setdefault(u.document, []).append((w, found))  # type: ignore[arg-type]
                    sure.setdefault(w.document, []).append((u, found))  # type: ignore[arg-type]
                else:
                    forced.add((u.document, w.document))
    for u in encounters:
        for w, found in sure.get(u.document, []):
            if pos[u.pages[0]] > pos[w.pages[0]]:
                continue
            if len(sure[u.document]) > 1 or len(sure[w.document]) > 1:
                forced.add((u.document, w.document))  # an encounter matching 2+ others: Case 4 decides
                continue
            original, copy = _more_complete(u, w, c, pos)
            pairs = [Verdict(**{**f.__dict__, "original": x, "copy": y, "band": YES, "case": CASE1})
                     for f, x, y in zip(found, original.pages, copy.pages)]
            weakest = min(f.strength for f in found)
            edges.append(EncounterEdge(original.document, copy.document, pairs, CASE1, match=weakest))
            for pid in (*u.pages, *w.pages):
                encounter_match[pid] = max(encounter_match.get(pid, 0.0), weakest)
            paired.update((*u.pages, *w.pages))

    # Case 4: contained encounters and pages, found by shared runs of stream 5-grams; the LLM always decides.
    n5 = int(cfg["stream_ngram"])
    streams = {u.document: _stream(u, c) for u in encounters if not set(u.pages) & paired}
    gram_units: dict[tuple[str, ...], set[Any]] = {}
    for doc, (tokens, _owner) in streams.items():
        for k in range(len(tokens) - n5 + 1):
            gram_units.setdefault(tuple(tokens[k:k + n5]), set()).add(doc)
    shared: dict[tuple[Any, Any], int] = {}
    for docs in gram_units.values():
        if 1 < len(docs) <= COMMON_GRAM_PAGES:
            ds = sorted(docs, key=lambda d: pos[units[d].pages[0]])
            for i, d2 in enumerate(ds):
                for d1 in ds[:i]:
                    shared[(d1, d2)] = shared.get((d1, d2), 0) + 1
    run_min = int(cfg["run_min"])
    pairs4 = {k for k, n in shared.items() if n >= run_min} | {k for k in forced if k[0] in streams and k[1] in streams}
    items: dict[Any, list[EncounterEdge]] = {}  # copy document -> its Case 4 items
    held: set[int] = set()
    for d1, d2 in sorted(pairs4, key=lambda k: (pos[units[k[1]].pages[0]], pos[units[k[0]].pages[0]])):
        u, w = units[d1], units[d2]
        if too_far(u.pages[0], w.pages[0]):
            continue  # gate: within the duplicate range
        if u.dos and w.dos and u.dos != w.dos:
            continue  # gate: the same Final DOS, or one has none
        if u.provider and w.provider and u.provider != w.provider:
            continue  # gate: the same provider name
        edge = _case4(u, w, streams, c, judge, cfg, forced=(d1, d2) in forced)
        if edge is None:
            continue
        for pid in (*u.pages, *w.pages):
            encounter_match[pid] = max(encounter_match.get(pid, 0.0), edge.match)
        if edge.match < enc_llm and edge.case != SHAPE_PARTIAL:
            held.update((*u.pages, *w.pages))  # under 0.90: No, and not paired page by page either
            continue
        items.setdefault(edge.duplicate, []).append(edge)
    for copy_doc, found in items.items():
        found.sort(key=lambda e: (-e.match, pos[units[e.original].pages[0]]))
        best = found[0]
        best.candidates = [(e.original, e.match) for e in found[1:]]
        edges.append(best)
        key = best.pairs[0].copy
        asks[key] = Ask(SHAPE_CASE[best.case], key, targets=[(v.original, v.copy, v.strength) for v in best.pairs],
                        edge=best)
        paired.update(v.copy for v in best.pairs)
        paired.update(v.original for v in best.pairs)
    paired |= held

    standalone = sorted((u.pages[0] for u in units.values() if u.standalone and u.pages[0] not in paired),
                        key=lambda q: pos[q])
    junk_ids = [p.page_id for p in ordered if p.junk]
    everyone = [p.page_id for p in ordered]
    grams, index = _gram_index(c, everyone)
    low = float(cfg["llm_low"])

    # Case 4e: a standalone page that sits 0.95+ inside one page of a multi-page encounter (DU6).
    enc_pages = {pid for u in encounters if len(u.pages) > 1 for pid in u.pages if pid not in paired}
    for pid in standalone:
        counts: dict[int, int] = {}
        for gram in grams.get(pid) or ():
            for other in index.get(gram) or ():
                if other in enc_pages:
                    counts[other] = counts.get(other, 0) + 1
        best_v: Optional[Verdict] = None
        for other, n in sorted(counts.items(), key=lambda t: (-t[1], pos[t[0]])):
            if n < 0.80 * max(1, len(grams[pid])):
                break
            a, b = c.by_id[other], c.by_id[pid]
            if too_far(other, pid) or (a.dos and b.dos and a.dos != b.dos):
                continue
            engine = c.engine(a, b)
            if engine is None:
                continue
            small, big = c.body(pid, engine), c.body(other, engine)
            if small.count >= big.count:
                continue
            share = in_order_share(small.tokens, big.tokens)
            if share >= low and (best_v is None or share > best_v.score):
                best_v = Verdict(other, pid, LLM, SHAPE_LOOSE, DU6, score=round(share, 4),
                                 length_ratio=round(small.count / big.count, 4), engine=engine)
        if best_v is not None:
            judged[pid].append(best_v)
            log.append(best_v.log())
            asks[pid] = Ask(DU6, pid, targets=[(best_v.original, pid, best_v.score)], verdict=best_v)
            paired.add(pid)
    standalone = [pid for pid in standalone if pid not in paired]

    # Case 2: standalone pages, every one against every other at any distance (candidates from the index).
    page_pairs: list[Verdict] = []
    copies: list[Verdict] = []
    short_pending: list[Verdict] = []
    edges2: list[Verdict] = []
    for x, y in _candidates(grams, index, set(standalone), 0.5):
        v = judge(x, y)
        if v is None:
            continue
        band = _band_standalone(v, c, cfg)
        if band == "short":
            short_pending.append(v)
        elif band == "copy":
            copies.append(v)
        elif band in (YES, LLM):
            v.band, v.case = band, CASE2
            edges2.append(v)
    nodes = sorted({pid for v in edges2 for pid in (v.original, v.copy)}, key=lambda q: pos[q])
    groups: list[list[int]] = []
    for comp in _component_groups(nodes, [(v.original, v.copy) for v in edges2]):
        comp.sort(key=lambda q: pos[q])
        mine = [v for v in edges2 if v.original in comp and v.copy in comp]
        page_pairs += [v for v in mine if v.band == YES]
        if len(comp) >= 3 and any(v.band == LLM for v in mine):
            group = comp[:GROUP_MAX]
            groups.append(group)
            asks[group[-1]] = Ask(DU8, group[-1], group=group,
                                  sure_pairs=[(v.original, v.copy) for v in mine if v.band == YES])
        else:
            for v in mine:
                if v.band == LLM:
                    page_pairs.append(v)
                    _queue(asks, v)
        paired.update(comp)

    # Case 3: Junk pages against Junk pages, and a Main page against a Junk page (Blank pages never take part).
    junk_set = set(junk_ids)
    main_free = {p.page_id for p in ordered if not p.junk and p.page_id not in paired}
    junk_pending: list[Verdict] = []
    for x, y in _candidates(grams, index, junk_set | main_free, 0.5):
        if x not in junk_set and y not in junk_set:
            continue  # Main against Main is Case 2's
        v = judge(x, y)
        if v is None or (v.blocks and not v.misread):
            continue
        if not c.by_id[v.original].junk and c.by_id[v.copy].junk:
            v.original, v.copy = v.copy, v.original  # a Main page copying a Junk page: the Junk page is the original
        if (c.short(v.original) or c.short(v.copy)) and not c.visual_copy(v):
            if v.strength >= low:
                junk_pending.append(v)
            continue
        if v.blocks:
            v.band, v.case, v.llm = LLM, CASE3, DU7
        elif v.strength >= float(cfg["junk_copy"]):
            v.band, v.case = YES, CASE3
        elif v.strength >= low:
            v.band, v.case, v.llm = LLM, CASE3, DU5
        else:
            continue
        page_pairs.append(v)
        if v.band == LLM:
            _queue(asks, v, prev=previous.get(v.copy))

    # DU9: a page repeated inside its own encounter (scanned twice in one note) at 0.98+.
    for u in encounters:
        free = [pid for pid in u.pages if pid not in paired]
        for i, y in enumerate(free):
            for x in free[:i]:
                v = judge(x, y)
                if v is None or v.strength < enc_sure or (v.blocks and not v.misread):
                    continue
                v.band, v.case, v.llm = LLM, "within", DU9
                page_pairs.append(v)
                if y not in asks:
                    asks[y] = Ask(DU9, y, targets=[(x, y, v.strength)], verdict=v, first=u.pages[0])
                break

    # Short pages (Case 2 at 100%, Case 3 at 0.95+): to the LLM only when the previous page is a duplicate (a
    # code Yes, or a page already sent to the LLM): likely part of a copied run. Otherwise No.
    code_yes = {v.copy for e in edges if e.case == CASE1 for v in e.pairs} | {v.copy for v in page_pairs if v.band == YES}
    in_llm = {t[1] for a in asks.values() for t in a.targets} | {pid for g in groups for pid in g[1:]}
    for v in sorted(short_pending + junk_pending, key=lambda q: pos[q.copy]):
        before = previous.get(v.copy)
        if before is None or (before not in code_yes and before not in in_llm) or v.copy in asks:
            continue
        if v in short_pending:
            if not v.exact:
                continue
            v.band, v.case, v.llm = LLM, CASE2, DU4
        else:
            v.band, v.case, v.llm = LLM, CASE3, DU5
        page_pairs.append(v)
        _queue(asks, v, prev=before)
        in_llm.add(v.copy)
    return Plan(c, units, edges, page_pairs, groups, asks, judged, log, copies, encounter_match, previous)


def _queue(asks: dict[int, Ask], v: Verdict, *, prev: Optional[int] = None) -> None:
    """One LLM item keyed on the copy page (a page already asked keeps its first item)."""
    if v.copy not in asks:
        asks[v.copy] = Ask(v.llm, v.copy, targets=[(v.original, v.copy, v.strength)], verdict=v, prev=prev)


def _band_standalone(v: Verdict, c: Comparer, cfg: dict[str, float]) -> str:
    """Case 2's band for a pair of standalone pages (``v.llm`` set when it goes to the LLM): yes / llm / no,
    "short" (a short page at 100%: the previous-page rule decides) or "copy" (100% but a hard block stopped it:
    "Copy of N", scored No)."""
    low, exact_min = float(cfg["llm_low"]), float(cfg["standalone_exact"])
    short = c.short(v.original) or c.short(v.copy)
    never = {c.r.BLOCK_PROVIDER, c.r.BLOCK_LENGTH, c.r.BLOCK_DOS}
    if not v.blocks:
        if short:
            if c.visual_copy(v):
                return YES
            return "short" if v.exact else NO
        if v.strength >= exact_min:
            return YES
        if v.strength >= low:
            v.llm = DU4
            return LLM
    elif v.misread and v.strength >= low:
        v.llm = DU7  # a block that may be an OCR misread
        return LLM
    # A handwritten or poorly read page: a rescan rarely reaches 0.95 in text -- ink 0.90+ with text 0.80+.
    if (c.poorly_read(v.original) or c.poorly_read(v.copy)) and v.strength >= HANDWRITTEN_TEXT \
            and not set(v.blocks) & never:
        ink = v.ink if v.ink is not None else c.ink(c.by_id[v.original].image, c.by_id[v.copy].image)
        v.ink = ink
        if ink is not None and ink >= float(cfg["ink_match"]):
            v.llm = DU4
            return LLM
    if v.blocks and v.exact and not short:
        return "copy"
    return NO


def _more_complete(u: Unit, w: Unit, c: Comparer, pos: dict[int, int]) -> tuple[Unit, Unit]:
    """(original, copy): the more complete encounter (more signed pages), else the one that reads clearly better,
    else the earlier."""
    signed = {d.document: sum(1 for pid in d.pages if c.by_id[pid].signed) for d in (u, w)}
    if signed[u.document] != signed[w.document]:
        return (u, w) if signed[u.document] > signed[w.document] else (w, u)
    ups = sum(1 for x, y in zip(u.pages, w.pages) if c.better(x, y) == y)
    downs = sum(1 for x, y in zip(u.pages, w.pages) if c.better(x, y) == x)
    if ups != downs:
        return (w, u) if ups > downs else (u, w)
    return (u, w) if pos[u.pages[0]] <= pos[w.pages[0]] else (w, u)


def _stream(u: Unit, c: Comparer) -> tuple[list[str], list[int]]:
    """An encounter's Main pages joined in order into one body (folded tokens) and each token's page; the first
    page's template block (provider, signed, encounter date lines) is left out."""
    tokens: list[str] = []
    owner: list[int] = []
    for k, pid in enumerate(u.pages):
        engine = c.own_engine(pid)
        if engine is None:
            continue
        lines = c.lines(pid, engine)
        if k == 0:
            lines = [ln for i, ln in enumerate(lines) if not (i < TEMPLATE_LINES and TEMPLATE.search(ln))]
        found = c.r.folded("\n".join(lines)).tokens
        tokens += found
        owner += [pid] * len(found)
    return tokens, owner


def _pointers(short: tuple[list[str], list[int]], long: tuple[list[str], list[int]], blocks: list[Any],
              ) -> dict[int, tuple[int, float]]:
    """Each page of the short stream -> (the long stream's page holding most of its words in the alignment, the
    share of the page's words matched there); pages under POINTER_SHARE left out."""
    ts, os_ = short
    _tl, ol = long
    votes: dict[int, dict[int, int]] = {}
    for m in blocks:
        for j in range(m.size):
            votes.setdefault(os_[m.a + j], {}).setdefault(ol[m.b + j], 0)
            votes[os_[m.a + j]][ol[m.b + j]] += 1
    size: dict[int, int] = {}
    for pid in os_:
        size[pid] = size.get(pid, 0) + 1
    out: dict[int, tuple[int, float]] = {}
    for pid, got in votes.items():
        target, n = max(got.items(), key=lambda t: (t[1], -t[0]))
        if n / size[pid] >= POINTER_SHARE:
            out[pid] = (target, n / size[pid])
    return out


def _core_check(short: Unit, long: Unit, c: Comparer) -> str:
    """The core sections (HPI, Exam, Assessment/Plan, matched by name on their header lines): the first that
    differs in a date or value between the two encounters, "" when none differs or none is found on both."""
    def sections(u: Unit) -> dict[str, set[str]]:
        out: dict[str, set[str]] = {}
        current = None
        for pid in u.pages:
            engine = c.own_engine(pid)
            if engine is None:
                continue
            for line in c.lines(pid, engine):
                head = line.strip()[:60]
                name = next((n for n, rx in CORE_SECTIONS if rx.search(head) and len(head.split()) <= 6), None)
                if name:
                    current = name
                    out.setdefault(name, set())
                    continue
                if current:
                    out[current].update(t for t in c.r.folded(line).tokens if any(ch.isdigit() for ch in t))
        return out

    a, b = sections(short), sections(long)
    for name, _rx in CORE_SECTIONS:
        if name in a and name in b and a[name] != b[name]:
            return name
    return ""


def _case4(u: Unit, w: Unit, streams: dict[Any, tuple[list[str], list[int]]], c: Comparer,
           judge: Callable[[int, int], Optional[Verdict]], cfg: dict[str, float], *, forced: bool) -> Optional[EncounterEdge]:
    """Encounter ``w`` (later) against ``u`` (earlier): the group score and the shape (4a-4d); None when the two
    share no run of ``run_min`` stream n-grams (unless Case 1 sent them)."""
    n5, run_min = int(cfg["stream_ngram"]), int(cfg["run_min"])
    su, sw = streams[u.document], streams[w.document]
    if not su[0] or not sw[0]:
        return None
    # The longer encounter is the original (the more complete one); a tie: the earlier.
    if len(sw[0]) > len(su[0]):
        long_u, short_u, ls, ss = w, u, sw, su
    else:
        long_u, short_u, ls, ss = u, w, su, sw
    score, longest, blocks = gram_share(ss[0], ls[0], n5)
    if longest < run_min and not forced and len(ss[0]) >= run_min + n5:
        return None
    core = _core_check(short_u, long_u, c)
    # 4d near copy: the Case 1 shape (the same page count, or one apart), page k against page k all 0.90+.
    if abs(len(u.pages) - len(w.pages)) <= 1 and score >= float(cfg["group_min"]):
        found = [judge(x, y) for x, y in zip(u.pages, w.pages)]
        if found and all(f is not None and f.strength >= float(cfg["group_min"]) for f in found):
            original, copy = (u, w) if long_u is u else (w, u)
            pairs = [Verdict(**{**f.__dict__, "original": x if original is u else y, "copy": y if original is u else x,  # type: ignore[union-attr]
                                "band": LLM, "case": SHAPE_NEAR, "llm": DU1})
                     for f, x, y in zip(found, u.pages, w.pages)]
            return EncounterEdge(original.document, copy.document, pairs, SHAPE_NEAR, match=round(score, 4), core=core)
    pointers = _pointers(ss, ls, blocks)
    if score >= float(cfg["group_min"]):
        pairs = [Verdict(target, pid, LLM, SHAPE_CONTAINED, DU2, score=round(share, 4))
                 for pid, (target, share) in sorted(pointers.items(), key=lambda t: short_u.pages.index(t[0]))]
        if not pairs:
            return None
        targets = [v.original for v in pairs]
        contained = (len(long_u.pages) > len(short_u.pages) and len(pairs) == len(short_u.pages)
                     and targets == sorted(targets, key=lambda q: long_u.pages.index(q))
                     and len(set(targets)) == len(targets))
        shape = SHAPE_CONTAINED if contained else SHAPE_REPRINT
        for v in pairs:
            v.case = shape
        return EncounterEdge(long_u.document, short_u.document, pairs, shape, match=round(score, 4), core=core)
    # 4c partial copy: a run of 2+ pages of the later encounter repeats inside the earlier.
    later, earlier = (w, u)
    lt, et = streams[later.document], streams[earlier.document]
    _s, _l, pblocks = gram_share(lt[0], et[0], n5)
    ptr = _pointers(lt, et, pblocks)
    best: list[int] = []
    run: list[int] = []
    for pid in later.pages:
        if pid in ptr and ptr[pid][1] >= float(cfg["group_min"]):
            run.append(pid)
            if len(run) > len(best):
                best = list(run)
        else:
            run = []
    if len(best) >= 2:
        share = sum(ptr[pid][1] for pid in best) / len(best)
        pairs = [Verdict(ptr[pid][0], pid, LLM, SHAPE_PARTIAL, DU3, score=round(ptr[pid][1], 4)) for pid in best]
        return EncounterEdge(earlier.document, later.document, pairs, SHAPE_PARTIAL, match=round(share, 4), core=core)
    return EncounterEdge(long_u.document, short_u.document, [], SHAPE_REPRINT, match=round(score, 4), core=core)


# --- the decision: Final (code alone) and Final (LLM) -------------------------------------------------


def _answer(answers: dict[int, Any], key: int) -> tuple[Optional[dict[str, Any]], Optional[float]]:
    """The item's checked answer and its confidence; (None, None) when not asked or not answered."""
    got = answers.get(key) or {}
    found = got.get("json") if isinstance(got, dict) else None
    if not isinstance(found, dict):
        return None, None
    try:
        confidence = float(found.get("confidence"))
    except (TypeError, ValueError):
        return found, None
    return found, confidence


def decide(p: Plan, answers: Optional[dict[int, Any]] = None, *, llm: bool = False,
           llm_on: bool = True) -> dict[int, Any]:
    """Every compared page's ``dup_rules.Outcome`` in one layer. ``llm`` False: Final, the code's verdict alone.
    ``llm`` True: Final (LLM) -- Final plus the duplicate LLM's answers at ``llm_apply`` or more (``answers``:
    {item key: {"json": ...}}); ``llm_on`` False marks the pages the LLM would have decided "code (LLM off)"."""
    from modules import confidence as conf
    from modules.blank_junk import dup_rules

    answers = answers or {}
    cfg, c = p.comparer.cfg, p.comparer
    apply_min = float(cfg["llm_apply"])
    pos = {pid: page.position for pid, page in c.by_id.items()}
    outcomes = {pid: dup_rules.Outcome(pid) for pid in c.by_id}
    # copy -> its candidate originals: (score, original, rule, base confidence, decided by, case)
    found: dict[int, list[tuple[float, int, str, float, str, str]]] = {}
    said_no: dict[int, tuple[float, str]] = {}

    def add(copy: int, original: int, rule: str, base: float, by: str, case: str, score: float) -> None:
        if copy != original:
            found.setdefault(copy, []).append((score, original, rule, base, by, case))

    for e in p.edges:
        if e.case == CASE1:
            for v in e.pairs:
                add(v.copy, v.original, RULE[CASE1], e.match, "code", CASE1, v.strength)
    for v in p.page_pairs:
        if v.band == YES:
            add(v.copy, v.original, RULE[v.case], v.strength, "code", v.case, v.strength)
    if llm and llm_on:
        for key, ask in p.asks.items():
            got, confidence = _answer(answers, key)
            if got is None or confidence is None or confidence < apply_min:
                continue
            if ask.case == DU8:
                letters_of = dict(zip(LETTERS, ask.group))
                named: set[int] = set()
                for item in got.get("copies") or []:
                    page = letters_of.get(str((item or {}).get("page") or "").strip().upper())
                    of = letters_of.get(str((item or {}).get("copy_of") or "").strip().upper())
                    if page is None or of is None or page == of:
                        continue
                    v = c.compare(*sorted((page, of), key=lambda q: pos[q]))
                    add(page, of, RULE[CASE2], confidence, "llm", DU8, v.strength if v else 1.0)
                    named.add(page)
                for pid in ask.group:
                    if pid not in named and pid != ask.group[0]:
                        said_no.setdefault(pid, (confidence, DU8))
                continue
            yes = str(got.get("duplicate") or "").strip().lower() == "yes"
            rule = RULE[ask.edge.case] if ask.edge is not None else RULE.get(
                (ask.verdict.case if ask.verdict is not None else ""), RULE[CASE2])
            for original, copy, score in ask.targets:
                if yes:
                    add(copy, original, rule, confidence, "llm", ask.case, score)
                else:
                    said_no[copy] = (confidence, ask.case)

    # One original each: the higher score, then the earlier original.
    dup: dict[int, tuple[int, str, float, str, str, float]] = {}
    for copy, options in found.items():
        score, original, rule, base, by, case = sorted(options, key=lambda t: (-t[0], pos[t[1]]))[0]
        dup[copy] = (original, rule, base, by, case, score)
    # A cycle (A copy of B, B copy of A): the earliest page of it stays the original.
    for pid in sorted(dup, key=lambda q: pos[q]):
        chain, cur = [], pid
        while cur in dup and cur not in chain:
            chain.append(cur)
            cur = dup[cur][0]
        if cur in chain:
            loop = chain[chain.index(cur):]
            dup.pop(min(loop, key=lambda q: pos[q]), None)

    def root(pid: int) -> int:
        seen: set[int] = set()
        while pid in dup and pid not in seen:
            seen.add(pid)
            pid = dup[pid][0]
        return pid

    for pid, (original, rule, base, by, case, score) in dup.items():
        out = outcomes[pid]
        out.label, out.original, out.rule, out.score = "duplicate", root(original), rule, round(score, 4)
        out.distance = abs(pos[pid] - pos[out.original])
        f = dup_rules.distance_factor(out.distance, cfg)
        if pos[pid] < pos[out.original]:  # an earlier page made the copy of a later one
            f *= float(cfg["reverse"])
        out.confidence = round(max(float(cfg["min_conf"]), float(base) * f), 4)
        out.decided_by, out.case = by, case
        source = c.by_id[out.original]
        if source.junk and not c.by_id[pid].junk:  # a Main page copying a Junk page becomes Junk, like its original
            out.becomes_junk, out.junk_subtype = True, source.junk_subtype
    llm_pages = {t[1] for a in p.asks.values() for t in a.targets} | {pid for g in p.groups for pid in g}
    for v in p.copies:
        out = outcomes[v.copy]
        if not out.label:
            out.label, out.original, out.blocked_by, out.score = "copy", v.original, ", ".join(v.blocks), v.strength
    for pid, out in outcomes.items():
        verdicts = sorted(p.judged.get(pid) or [], key=lambda v: -v.strength)
        out.compared = [{"page_id": v.copy if v.original == pid else v.original, "similarity": round(v.strength, 4),
                         "exact": v.exact, "blocked_by": ", ".join(v.blocks), "band": v.band,
                         "case": v.llm or v.case} for v in verdicts[:3]]
        out.closest = dict(out.compared[0]) if out.compared else None
        out.page_match = verdicts[0].strength if verdicts else None
        out.encounter_match = p.encounter_match.get(pid)
        if out.is_duplicate:
            continue
        if llm and pid in said_no:
            out.confidence, out.decided_by, out.case = round(said_no[pid][0], 4), "llm", said_no[pid][1]
        else:
            out.confidence = conf.duplicate_no(verdicts[0].strength if verdicts else None)
            out.decided_by = LLM_OFF if (llm and not llm_on and pid in llm_pages) else "code"
    return outcomes


def find_units(pages: Sequence[UnitPage], all_texts: dict[str, Sequence[str]], *,
               cfg: Optional[dict[str, float]] = None, dup_cfg: Optional[dict[str, float]] = None,
               image_match: Optional[Callable[[Any, Any], bool]] = None,
               extra_block: Optional[Callable[[int, int], str]] = None,
               answers: Optional[dict[int, Any]] = None,
               ink: Optional[Callable[[Any, Any], Optional[float]]] = None) -> dict[int, Any]:
    """Every page's Outcome: Final (LLM) when ``answers`` are given, else Final (the code alone)."""
    merged = settings({**(dup_cfg or {}), **(cfg or {})})
    found = plan(pages, all_texts, cfg=merged, image_match=image_match, extra_block=extra_block, ink=ink)
    return decide(found, answers, llm=answers is not None)


def _ocr_source(page_id: int, final2: dict[int, Any], final1: dict[int, Any], prelim: Optional[dict[int, Any]] = None) -> str:
    """The page's first engine with text (Doc Intel, Docling, Tesseract)."""
    from apps.worker.stages._support import unwrap_ocr_content

    if unwrap_ocr_content(final2.get(page_id)).strip():
        return "azuredocintel"
    if unwrap_ocr_content(final1.get(page_id)).strip():
        return "docling"
    return "tesseract"


def _header_providers(chart_name: str, pages: list[dict[str, Any]]) -> dict[int, str]:
    """Block 6: each page's header provider (the extraction stage's accepted provider name in a header band),
    normalised as signers are; "" when none."""
    import re

    from modules.extraction import staging as extraction_staging

    try:
        staged = extraction_staging.read(chart_name)
    except Exception:  # noqa: BLE001 - no staging: block 6 cannot fire
        return {}
    out: dict[int, str] = {}
    for page in pages:
        sp = staged.page(page["page_name"]) if staged is not None else None
        if sp is None:
            continue
        for row in sp.rows("provider_name"):
            if "header" in str(row.get("region") or "").casefold() and (row.get("accepted") or row.get("selected")):
                name = re.sub(r"[^a-z0-9]+", "", str(row.get("value") or row.get("ner_text") or "").lower())
                if name:
                    out[page["id"]] = name
                    break
    return out


def _reading(quality: dict[str, Any]) -> tuple[Optional[bool], Optional[float]]:
    """(readable, OCR match rate) from the page's ocr_quality_results row (for "the copy that reads better")."""
    import json

    from modules.ocr.routing import final_match_rate

    detail = quality.get("quality_detail")
    if isinstance(detail, str):
        try:
            detail = json.loads(detail)
        except ValueError:
            detail = None
    detail = detail if isinstance(detail, dict) else {}
    readable = quality.get("is_readable")
    if isinstance(readable, str):
        readable = {"true": True, "yes": True, "false": False, "no": False}.get(readable.strip().casefold())
    rate = final_match_rate(detail.get("routing") if isinstance(detail.get("routing"), dict) else None)
    return (readable if isinstance(readable, bool) else None), (None if rate is None else float(rate))



# --- the LLM, call group 9 ---------------------------------------------------------------------------

AP = re.compile(r"\b(?:assessment|plan|impression)\b", re.I)


def _pair_images(p: Plan, ask: Ask) -> list[Verdict]:
    """The page pairs a Case 4 item shows after the two first pages: DU1 the mismatched pairs (lowest first),
    DU2 the Assessment/Plan pages then the last pairs, DU3 the run's pairs."""
    e = ask.edge
    pairs = list(e.pairs) if e is not None else []
    first = pairs[:1]
    rest = pairs[1:]
    if ask.case == DU1:
        rest.sort(key=lambda v: v.strength)
    elif ask.case == DU2:
        c = p.comparer

        def has_ap(v: Verdict) -> bool:
            engine = c.own_engine(v.copy)
            return bool(engine and any(AP.search(ln[:60]) for ln in c.lines(v.copy, engine)))

        rest.sort(key=lambda v: (not has_ap(v), -pairs.index(v)))
    return first + rest[:len(PAIR_ROLES)]


def llm_items(p: Plan, *, page_number: Callable[[int], Any], dos_text: Callable[[int], str]) -> list[Any]:
    """The plan's asks as call-group-9 items: FACTS (scores, blocks, differing words, DOS, signed, page numbers;
    never page text) and the page images, the original first."""
    from modules.llm_assist import batch

    by_id = p.comparer.by_id
    c = p.comparer
    items = []
    for key, ask in p.asks.items():
        sid = SCENARIOS[ask.case]
        if ask.case == DU8:
            letters = dict(zip(ask.group, LETTERS))
            pairs = []
            for i, y in enumerate(ask.group):
                for x in ask.group[:i]:
                    v = c.compare(x, y)
                    if v is not None:
                        pairs.append(f"{letters[x]}-{letters[y]} {v.strength:.2f}")
            facts = {"pairs": "; ".join(pairs) or "none",
                     "sure_pairs": ", ".join(f"{letters[x]}-{letters[y]}" for x, y in ask.sure_pairs) or "none",
                     "dos_list": "; ".join(f"{letters[pid]} {dos_text(pid)}" for pid in ask.group),
                     "pages": ", ".join(f"{letters[pid]} = page {page_number(pid)}" for pid in ask.group)}
            images = {role: by_id[pid].image for role, pid in zip("abcd", ask.group) if by_id[pid].image is not None}
            if len(images) < len(ask.group):
                continue
            items.append(batch.Item(page_id=key, asked=[sid], facts={sid: facts}, images=images, as_image=True))
            continue
        if ask.edge is not None and ask.case in (DU1, DU2, DU3):
            e = ask.edge
            o = sorted(p.units[e.original].pages, key=lambda q: by_id[q].position)
            d = sorted(p.units[e.duplicate].pages, key=lambda q: by_id[q].position)
            shown = _pair_images(p, ask)
            images: dict[str, Any] = {}
            if ask.case == DU3:
                roles = (("a", "b"), *PAIR_ROLES)
                for (ra, rb), v in zip(roles, shown + [v for v in e.pairs if v not in shown][:4 - len(shown)]):
                    images[ra], images[rb] = by_id[v.original].image, by_id[v.copy].image
            else:
                images["a"], images["b"] = by_id[o[0]].image, by_id[d[0]].image
                for (ra, rb), v in zip(PAIR_ROLES, [v for v in shown if (v.original, v.copy) != (o[0], d[0])]):
                    images[ra], images[rb] = by_id[v.original].image, by_id[v.copy].image
            if any(img is None for img in images.values()):
                continue
            facts = {"shape": RULE[e.case], "range_a": f"pages {page_number(o[0])}-{page_number(o[-1])}",
                     "range_b": f"pages {page_number(d[0])}-{page_number(d[-1])}",
                     "group_score": f"{e.match:.2f}", "pairs": len(e.pairs),
                     "pair_scores": "; ".join(f"{page_number(v.original)}-{page_number(v.copy)} {v.strength:.2f}"
                                              + (f" ({', '.join(v.blocks)})" if v.blocks else "") for v in e.pairs),
                     "core": e.core or "none",
                     "candidates": "; ".join(
                         f"pages {page_number(p.units[doc].pages[0])}-{page_number(p.units[doc].pages[-1])} {score:.2f}"
                         for doc, score in e.candidates) or "none",
                     "dos_a": dos_text(o[0]), "dos_b": dos_text(d[0]),
                     "signed_a": "yes" if any(by_id[q].signed for q in o) else "no",
                     "signed_b": "yes" if any(by_id[q].signed for q in d) else "no"}
            items.append(batch.Item(page_id=key, asked=[sid], facts={sid: facts}, images=images, as_image=True))
            continue
        v = ask.verdict
        if v is None:
            continue
        a, b = by_id[v.original], by_id[v.copy]
        if a.image is None or b.image is None:
            continue
        facts = {"score": f"{v.strength:.2f}", "block": ", ".join(v.blocks) or "none",
                 "diffs": ", ".join(v.differs) or "none", "dos_a": dos_text(v.original), "dos_b": dos_text(v.copy),
                 "signed_a": "yes" if a.signed else "no", "signed_b": "yes" if b.signed else "no",
                 "page_a": page_number(v.original), "page_b": page_number(v.copy),
                 "ink_overlap": "unknown" if v.ink is None else round(v.ink * 100),
                 "length_ratio": f"{v.length_ratio:.2f}",
                 "short": "yes" if (c.short(v.original) or c.short(v.copy)) else "no",
                 "kind_a": "junk" if a.junk else "main", "kind_b": "junk" if b.junk else "main",
                 "page_kind": "form or handwritten" if (a.needs_image or b.needs_image) else "printed"}
        images = {"a": a.image, "b": b.image}
        if ask.case == DU5 and ask.prev is not None and by_id.get(ask.prev) is not None \
                and by_id[ask.prev].image is not None:
            images["prev"] = by_id[ask.prev].image
            facts["prev_page"] = page_number(ask.prev)
        if ask.case == DU9 and ask.first is not None and ask.first not in (v.original, v.copy) \
                and by_id[ask.first].image is not None:
            images["first"] = by_id[ask.first].image
            facts["first_page"] = page_number(ask.first)
        items.append(batch.Item(page_id=key, asked=[sid], facts={sid: facts}, images=images, as_image=True))
    return items


def ask_llm(chart_id: int, chart_name: str, found: Plan, page_number: dict[int, Any],
            dos_text: Callable[[int], str]) -> tuple[dict[int, Any], dict[str, Any]]:
    """Call group 9 on the plan's items. ({item key: answer}, a summary). Off or not configured: no call, and
    Final (LLM) keeps the code's verdict ("code (LLM off)"). Always runs, outside the budget."""
    from modules.llm_assist import batch
    from modules.llm_assist.stage import status

    state = status("duplicates")
    summary: dict[str, Any] = {"items": len(found.asks), "llm_on": bool(state["ready"]), "asked": 0}
    if not found.asks:
        return {}, summary
    if not state["ready"]:
        summary["not_asked"] = f"{state['reason']}: Final (LLM) keeps the code's verdict on {len(found.asks)} item(s)"
        return {}, summary
    items = llm_items(found, page_number=lambda pid: page_number.get(pid) or "?", dos_text=dos_text)
    got = batch.ask_items(GROUP, items, chart_id=chart_id, chart_name=chart_name) if items else {}
    answers = {key: next(iter(v.values())) for key, v in got.items() if v}
    summary["asked"] = len(items)
    summary["unanswered"] = sum(1 for a in answers.values() if "error" in a)
    return answers, summary


def record_checks(chart_name: str, found: Plan, answers: dict[int, Any], page_number: dict[int, Any],
                  final: dict[int, Any], with_llm: dict[int, Any]) -> None:
    """The duplicate questions in llm_checks.csv / llm_assist.csv and their tokens in llm_usage.csv: scores, ids and
    reasons only. extracted = what the code fed (Final's verdict and the pair asked); kept = the page's Final (LLM)
    verdict; agrees = the LLM's answer and Final (LLM) agree."""
    from common import llm_checks, llm_usage

    rows = []
    for key, a in answers.items():
        ask = found.asks.get(key)
        if ask is None:
            continue
        j = a.get("json") if isinstance(a.get("json"), dict) else {}
        said_yes = str(j.get("duplicate") or "").strip().lower() == "yes" or bool(j.get("copies"))
        original = ask.targets[0][0] if ask.targets else None
        out, base = with_llm.get(key), final.get(key)
        kept_yes = bool(out is not None and out.is_duplicate)
        kept = f"duplicate of page {page_number.get(out.original)}" if kept_yes else "no"
        if said_yes and not kept_yes:
            kept = "no: the LLM's yes was not used (confidence under 0.90)"
        rows.append(llm_checks.row(
            "duplicates", {"page_number": page_number.get(key), "page_name": ""}, "duplicates", case=ask.case, sent=True,
            extracted={"final": "duplicate" if base is not None and base.is_duplicate else "no",
                       "original_page": page_number.get(original) if original is not None else None,
                       "pages": [page_number.get(t[1]) for t in ask.targets] or [page_number.get(g) for g in ask.group]
                       or None},
            answer={**a, "prompt_version": a.get("version")}, kept=kept,
            method="rejected" if "error" in a else "llm",
            agrees=None if "error" in a else kept_yes == said_yes))
    llm_checks.record(chart_name, "duplicates", rows)
    llm_usage.record(chart_name, "duplicates", "duplicates", llm_checks.usage_rows(rows, "duplicates", "duplicates"))


def llm_layer(final: dict[int, Any], with_llm: dict[int, Any], found: Plan, llm_on: bool,
              page_by_id: Optional[dict[int, dict[str, Any]]] = None) -> dict[int, dict[str, Any]]:
    """What Final (LLM) records per page (staging/llm_answers.json, stage "duplicates"; llm_final copies it onto
    imaging_final_llm): every page the LLM decided, and every page the LLM would have decided when it was off.
    Ids, scores and reasons only."""
    asked = {t[1] for a in found.asks.values() for t in a.targets} | {pid for g in found.groups for pid in g}
    out: dict[int, dict[str, Any]] = {}
    for pid, o in with_llm.items():
        base = final.get(pid)
        if pid not in asked and o.decided_by != "llm":
            continue
        if not llm_on or o.decided_by == LLM_OFF:
            out[pid] = {"method": "not_sent", "why": "LLM off or not configured", "decided_by": LLM_OFF}
            continue
        if o.decided_by != "llm" and (base is None or o.is_duplicate == base.is_duplicate):
            out[pid] = {"method": "not_used", "why": "no answer at 0.90 or more", "decided_by": "code"}
            continue
        flag = ("junk" if o.becomes_junk else "duplicate") if o.is_duplicate else None
        source = (page_by_id or {}).get(o.original) or {} if o.original is not None else {}
        out[pid] = {"method": "llm", "duplicate": o.is_duplicate, "flag": flag, "original": o.original,
                    "original_page_name": source.get("page_name"), "original_page_number": source.get("page_number"),
                    "junk_subtype": o.junk_subtype if o.becomes_junk else None, "case": o.case,
                    "rule": o.rule or None, "decided_by": o.decided_by, "confidence": o.confidence,
                    "agrees": base is not None and o.is_duplicate == base.is_duplicate}
    return out


def run(chart_id: int, chart_name: str, pages: list[dict[str, Any]], inputs: list[Any],
        rows: list[dict[str, Any]], bj: dict[int, dict[str, Any]], *,
        families: Sequence[str] = ("Progress Note",)) -> dict[str, Any]:
    """Compare the Main and Junk pages (``plan``), ask the LLM on its items (call group 9), decide both layers,
    write Final's pass-3 verdicts, keep Final (LLM)'s for llm_final, and mark Final's duplicates in ``inputs``
    (kind ``duplicate``, no text). ``pages``: the sequenced order. Returns {"duplicates": {page_id: original},
    ...}. ``families`` is kept for the callers."""
    from common import llm_answers
    from common.config import page_image_path
    from common.db import (
        connect, get_ocr_contents, get_ocr_texts, get_quality_map, list_manifest_members, mark_blank_junk_final,
        non_printed_page_ids, upsert_blank_junk,
    )
    from apps.worker.stages._support import unwrap_ocr_content
    from modules.blank_junk import stage as bj_stage
    from modules.continuity.signature import signed_page_names

    from modules.ocr.routing import page_kind

    method = bj_stage.method
    with connect() as conn:
        final1 = get_ocr_contents(conn, chart_id, "docling")  # 2026-12-26 (memory): text only
        final2 = get_ocr_contents(conn, chart_id, "azuredocintel")
        prelim = get_ocr_texts(conn, chart_id, "tesseract")
        needs_image = set(non_printed_page_ids(conn, chart_id))
        manifest_rows = list_manifest_members(conn, chart_id=chart_id)
        quality = get_quality_map(conn, chart_id)

    def texts_of(page_id: int) -> dict[str, str]:
        return {"azuredocintel": unwrap_ocr_content(final2.get(page_id)),
                "docling": unwrap_ocr_content(final1.get(page_id)),
                "tesseract": unwrap_ocr_content(prelim.get(page_id))}

    signed_names = signed_page_names(chart_name)
    names = bj_stage.member_name_words(manifest_rows)
    signed: set[int] = set()
    for page in pages:
        pid = page["id"]
        if page["page_name"] in signed_names:
            signed.add(pid)
        elif names and bj_stage.patient_signed(
                [unwrap_ocr_content(t.get(pid)) for t in (final2, final1, prelim)], names):
            signed.add(pid)
    details = bj_stage.signature_details(chart_name)
    providers = _header_providers(chart_name, pages)
    page_by_id = {page["id"]: page for page in pages}
    by_input = {item.page_id: (item, row) for item, row in zip(inputs, rows)}
    texts = {page["id"]: texts_of(page["id"]) for page in pages}
    compared: list[UnitPage] = []
    for page in pages:
        item, row = by_input.get(page["id"], (None, {}))
        if item is None:
            continue
        junk = item.kind == "junk"
        if not junk and (item.kind != "main" or row.get("document_seq") is None):
            continue  # Blank pages never take part
        readable, rate = _reading(quality.get(page["id"]) or {})
        compared.append(UnitPage(
            page_id=page["id"], position=len(compared), document=None if junk else row["document_seq"],
            texts=texts[page["id"]], signed=page["id"] in signed,
            signature=bj_stage._signature_key(details.get(page["page_name"])),
            needs_image=page["id"] in needs_image, visual=page_kind(quality.get(page["id"])) == "visual",
            image=page_image_path(chart_name, page["page_name"]),
            dos=frozenset() if junk else _dates(row), page_type="" if junk else (item.page_type or ""),
            image_sha=str(page.get("image_sha256") or "").strip(), provider=providers.get(page["id"], ""),
            readable=readable, match_rate=rate, page_number=page.get("page_number"), junk=junk,
            junk_subtype=(bj.get(page["id"]) or {}).get("junk_subtype") if junk else None))
    cfg = settings(method.canon().raw.get("duplicate_logic"))
    found = plan(compared, {e: [t[e] for t in texts.values()] for e in ENGINES}, cfg=cfg,
                 chart_pages=max(len(pages), max((p.get("page_number") or 0 for p in pages), default=0)))
    number = {p["id"]: p.get("page_number") for p in pages}
    unit_dos = {u.page_id: u.dos for u in compared}
    try:
        answers, llm_summary = ask_llm(chart_id, chart_name, found, number,
                                       lambda pid: ", ".join(sorted(unit_dos.get(pid) or ())) or "none")
    except Exception as exc:  # noqa: BLE001 - one bad call must not sink the chart: Final (LLM) keeps Final's verdict
        logger.exception("duplicate check chart=%s: LLM failed", chart_name)
        answers, llm_summary = {}, {"items": len(found.asks), "error": str(exc)[:200]}
    llm_on = bool(llm_summary.get("llm_on")) and "error" not in llm_summary
    final = decide(found)  # Final: the code alone
    with_llm = decide(found, answers, llm=True, llm_on=llm_on)  # Final (LLM)
    try:
        record_checks(chart_name, found, answers, number, final, with_llm)
    except Exception:  # noqa: BLE001 - the check rows are a convenience
        logger.warning("duplicate check chart=%s: llm_checks not written", chart_name)
    layer = llm_layer(final, with_llm, found, llm_on, page_by_id)
    llm_answers.record(chart_name, "duplicates", layer)

    duplicates: dict[int, int] = {}
    junk_copies: dict[int, int] = {}
    records: dict[str, dict[str, Any]] = {}
    with connect() as conn:
        for page_id, out in final.items():
            page = page_by_id[page_id]
            current = bj.get(page_id) or {}
            record = bj_stage.duplicate_record(out, page_by_id)
            record["checked"] = FOUND_AFTER
            record.update({k: v for k, v in (("decided_by", out.decided_by), ("case", out.case),
                                             ("duplicate_confidence", out.confidence),
                                             ("page_match", out.page_match and round(out.page_match, 4)),
                                             ("encounter_match", out.encounter_match and round(out.encounter_match, 4)))
                           if v not in ("", None)})
            if page_id in layer:
                record["final_llm"] = layer[page_id]
            own_flag = str(current.get("raw_blank_junk_flag") or current.get("blank_junk_flag") or "") or "not_blank_junk"
            if own_flag == "duplicate":
                own_flag = "not_blank_junk"
            flag, original, reason = own_flag, None, str(current.get("reason") or "")
            confidence = current.get("raw_confidence", current.get("confidence"))
            subtype = current.get("raw_junk_subtype", current.get("junk_subtype")) if own_flag == "junk" else None
            if out.is_duplicate and out.original is not None:
                original = out.original
                note = (f"duplicate_of_page_id:{out.original} ({out.rule}, score={out.score:.4f}, "
                        f"{out.distance} pages apart, decided by code; {FOUND_AFTER})")
                if out.becomes_junk:  # a Main page copying a Junk page: Junk, like its original
                    flag, subtype = "junk", out.junk_subtype
                    junk_copies[page_id] = out.original
                elif own_flag == "junk":  # a duplicate Junk page stays Junk; the flag only adds "Duplicate of N"
                    flag = "junk"
                else:
                    flag, confidence = "duplicate", out.confidence
                    duplicates[page_id] = out.original
                reason = note if flag == "duplicate" else (f"{reason}; {note}" if reason else note)
            elif out.label == "copy" and out.original is not None:
                original = out.original
                note = (f"{bj_stage.SAME_CONTENT_MARK}{out.original} (Copy of: a 100% text match, "
                        f"not a duplicate: {out.blocked_by}; {FOUND_AFTER})")
                reason = f"{reason}; {note}" if reason else note
            upsert_blank_junk(
                conn, chart_id=chart_id, page_id=page_id, pass_no=PASS_NO, blank_junk_flag=flag,
                ocr_source=_ocr_source(page_id, final2, final1, prelim), junk_subtype=subtype,
                duplicate_of_page_id=original, confidence=confidence, reason=reason or None,
                duplicate_confidence=out.confidence,
                page_match_score=None if out.page_match is None else round(out.page_match, 4),
                encounter_match_score=None if out.encounter_match is None else round(out.encounter_match, 4),
            )
            records[page["page_name"]] = {"record": record, "closest": out.closest and {
                **out.closest, "page_name": (page_by_id.get(out.closest["page_id"]) or {}).get("page_name")},
                "flag": flag, "reason": reason, "confidence": confidence}
        mark_blank_junk_final(conn, chart_id)
        try:
            bj_stage._rewrite_csv(conn, chart_id, chart_name)
        except Exception:  # noqa: BLE001 - the CSV is a convenience; the database is the record
            logger.warning("duplicate check chart=%s: junk CSV not rewritten", chart_name)
    try:
        bj_stage.record_duplicate_check(chart_name, records)
    except Exception as exc:  # noqa: BLE001 - never lose the run over the debug file
        logger.warning("duplicate check chart=%s: blank_junk.json not updated: %s", chart_name, exc)

    for item in inputs:
        if item.page_id in junk_copies:
            item.kind = "junk"
            item.junk_subtype = final[item.page_id].junk_subtype
            item.dos_from = item.dos_to = ""
        elif item.page_id in duplicates:
            item.kind, item.duplicate_of, item.text = "duplicate", duplicates[item.page_id], ""
            item.dos_from = item.dos_to = ""
    llm_dups = sum(1 for v in layer.values() if v.get("method") == "llm" and v.get("duplicate"))
    logger.info("duplicate check chart=%s (after continuity): %d page(s) compared, Final %d duplicate(s), "
                "Final (LLM) %d more, llm %s", chart_name, len(final), len(duplicates), llm_dups, llm_summary)
    return {"compared": len(final), "duplicates": {str(k): v for k, v in duplicates.items()},
            "junk_copies": {str(k): v for k, v in junk_copies.items()},
            "copies": sum(1 for r in records.values() if r["record"].get("label", "").startswith("Copy of")),
            "final_llm": {str(k): v.get("original") for k, v in layer.items() if v.get("duplicate")},
            "llm": llm_summary,
            # every pair's band, case and score (no text), to tune the bands from ground truth.
            "pairs": found.log}
