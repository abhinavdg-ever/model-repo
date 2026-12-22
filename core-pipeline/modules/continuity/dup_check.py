"""Duplicates after continuity (2026-12-19, user: "Duplicates: logic and LLM calls"; docs/specials/DUPLICATE_LOGIC.md
is the description). Main pages in sequenced order; the code decides every pair it can (R1-R7, hard blocks 1-6, passes
A / B / C at any distance, encounters E1-E5) and hands the dicey pairs to the LLM, call group 9 (DU1-DU6), whose yes /
no applies at 0.90 or more. Every pair ends Yes or No; "Copy of N" is a pointer only. Verdicts are
blank_junk_classification rows with ``pass_no`` 3 (``PASS_NO``); a duplicate joins its original's document.
``DUPLICATE_CHECK_AT=blank_junk`` keeps the old place (dup_rules.find in the blank / junk passes; this module does
nothing). Thresholds: ``blank_junk_context_canon.json`` -> ``duplicate_logic``.
"""
from __future__ import annotations

import difflib
import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional, Sequence

logger = logging.getLogger(__name__)

PASS_NO = 3
FOUND_AFTER = "found after continuity"


def enabled() -> bool:
    from common import config

    return getattr(config, "DUPLICATE_CHECK_AT", "continuity") != "blank_junk"


def clear(conn: Any, chart_id: int, page_ids: Sequence[int]) -> None:
    """Drop the chart's pass-3 (duplicate check) rows and re-stamp the final verdicts."""
    from common.db import delete_blank_junk, mark_blank_junk_final

    delete_blank_junk(conn, chart_id, PASS_NO, list(page_ids))
    mark_blank_junk_final(conn, chart_id)


def _dates(row: dict[str, Any]) -> frozenset[str]:
    return frozenset(str(d) for d in (row.get("final_dos_from"), row.get("final_dos_to")) if d)


def dos_block(inputs: Sequence[Any], rows: Sequence[dict[str, Any]], families: Sequence[str] = ("Progress Note",)):
    """The date-of-service block as a dup_rules hard block: two Progress Note pages whose documents'
    Final DOS differ (2026-11-11, user: Duplicate_Logic.md block 1)."""
    from modules.blank_junk.dup_rules import BLOCK_DOS

    index = {item.page_id: i for i, item in enumerate(inputs)}
    notes = {f.casefold() for f in families}

    def block(original: int, copy: int) -> str:
        a, b = index.get(original), index.get(copy)
        if a is None or b is None:
            return ""
        if not all((inputs[k].page_type or "").casefold() in notes for k in (a, b)):
            return ""
        mine, theirs = _dates(rows[b]), _dates(rows[a])
        return BLOCK_DOS if mine and theirs and mine != theirs else ""

    return block


# --- the comparison (pure: no database) ------------------------------------------------------------
# 2026-12-19 (user: "Duplicates: logic and LLM calls", the spec; where it and older notes differ, it wins).

from modules.ocr.same_engine import ORDER as ENGINES  # noqa: E402 - the one same-engine rule

SCORE_ENGINE = "docling"  # the code's score reads Docling (it runs on every page); else the first shared engine
YES, NO, LLM = "yes", "no", "llm"
MATCH, CONTAINMENT = "match", "containment"
SAME_SCAN = "same scan"
ENCOUNTER_MATCH, ENCOUNTER_CONTAINMENT = "encounter match", "encounter containment"  # E1, E2
PARTIAL_ENCOUNTER = "partial encounter copy"  # E3
# 2026-12-22 (user: "Duplicate encounters but page match not there"): a visit printed again with other page breaks
# (a new header, a signature line, a section more or less) -- no page matches its twin, the whole visit does.
ENCOUNTER_TEXT = "encounter printed again"
ENCOUNTER_TEXT_MIN = 0.90  # the visits matched like for like: the shorter against the best run of as many pages
ENCOUNTER_TEXT_PAGE = 0.50  # a page maps to the original page holding at least this share of its words
# 2026-12-22 (user: "For duplicates in Progress Notes -> if the encounter is matching 100% no need of LLM validation. if
# <90% then [no] match"; "if more than 2 pages of an encounter are doubtful ... send all together for check and apply
# result to all pages").
PN_ENCOUNTER_MIN = 0.90  # a Progress Note visit matching another under this is no duplicate (no LLM either)
PN_ENCOUNTER_FULL = 0.995  # a Progress Note visit matching this much (100% as shown) is a duplicate without the LLM
ENCOUNTER_GROUP_MIN = 3  # an encounter copy with this many page pairs or more is one LLM item (DU9)
ENCOUNTER_GROUP_IMAGES = 4  # DU9 sends the first this-many page pairs (a/b, c/d, e/f, g/h); FACTS name the range
PAIR_ROLES = (("a", "b"), ("c", "d"), ("e", "f"), ("g", "h"))
WITHIN = "within encounter"  # E4, E5
REPEATED = "repeated content"
SHORT_RUN = "short page in a duplicate run"  # 2026-12-21 (user)
BACKWARD_FACTOR = 0.80  # an earlier page made the duplicate of a later one (2026-12-21, user)
PARTIAL = "partial copy of document"
DU1, DU2, DU3, DU4, DU5, DU6, DU7, DU8, DU9 = "DU1", "DU2", "DU3", "DU4", "DU5", "DU6", "DU7", "DU8", "DU9"
# DU7 (2026-12-21, user: "Any identified duplicates go to LLM for verification"): a sure pair (exact, 0.99+, sure
# containment) is asked too; the LLM's no keeps the page Main, no answer keeps the rules' yes.
SCENARIOS = {DU1: "dup.block_misread", DU2: "dup.block_image", DU3: "dup.near", DU4: "dup.contain_near",
             DU5: "dup.repeated_group", DU6: "dup.partial_encounter", DU7: "dup.sure",
             DU8: "dup.encounter_reprint", DU9: "dup.encounter_group"}
GROUP = 9
GROUP_MAX = 4  # DU5: up to 4 pages, earliest first
LETTERS = "ABCD"


def settings(overrides: Optional[dict[str, Any]] = None) -> dict[str, float]:
    """``duplicate_logic`` (dup_rules.DEFAULTS and the canon's numbers)."""
    from modules.blank_junk import dup_rules

    return dup_rules.settings(overrides)


@dataclass
class UnitPage:
    """One Main page. ``position``: its index among the chart's Main pages (sequenced order); ``document``:
    continuity's document; ``texts``: {engine: text}; ``dos``: the document's Final DOS."""

    page_id: int
    position: int
    document: Any
    texts: dict[str, str]
    signed: bool = False
    signature: tuple[str, str] = ("", "")
    needs_image: bool = False
    image: Optional[Path] = None
    dos: frozenset[str] = frozenset()
    page_type: str = ""
    image_sha: str = ""
    provider: str = ""  # the header provider, normalised ("" unknown)
    readable: Optional[bool] = None
    match_rate: Optional[float] = None
    page_number: Optional[int] = None


@dataclass
class Verdict:
    """One compared pair. ``original`` / ``copy``: the page that would stay / go when the pair is a duplicate."""

    original: int
    copy: int
    band: str = NO  # yes / no / llm
    rule: str = "R6"
    kind: str = MATCH
    case: str = ""
    score: float = 0.0
    length_ratio: float = 0.0
    containment: float = 0.0
    exact: bool = False
    blocks: tuple[str, ...] = ()
    differs: tuple[str, ...] = ()  # the differing words (LLM FACTS only; never staged)
    missing: tuple[str, ...] = ()
    ink: Optional[float] = None
    engine: str = ""

    @property
    def strength(self) -> float:
        return 1.0 if self.exact else max(self.score if self.kind == MATCH else 0.0, self.containment)

    def log(self) -> dict[str, Any]:
        """The band, the deciding rule and the score: counts and scores only, no page text."""
        return {"original": self.original, "copy": self.copy, "band": self.band, "rule": self.rule, "kind": self.kind,
                "case": self.case or None, "score": round(self.score, 4), "length_ratio": round(self.length_ratio, 4),
                "containment": round(self.containment, 4) or None, "exact": self.exact, "blocks": list(self.blocks),
                "differing_words": len(self.differs), "ink": None if self.ink is None else round(self.ink, 4),
                "engine": self.engine}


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


class Comparer:
    """Pair verdicts, bodies cached. ``ink``: (image a, image b) -> the share of ink on the other's, or None."""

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
        self._pairs: dict[tuple[int, int], Optional[Verdict]] = {}

    def engine(self, a: UnitPage, b: UnitPage) -> Optional[str]:
        if (a.texts.get(SCORE_ENGINE) or "").strip() and (b.texts.get(SCORE_ENGINE) or "").strip():
            return SCORE_ENGINE
        return shared_engine(a, b)

    def body(self, pid: int, engine: str) -> Any:
        key = (pid, engine)
        if key not in self._bodies:
            text = self.by_id[pid].texts.get(engine) or ""
            self._bodies[key] = self.r.folded(self.r.body_text(text, self.repeated[engine], self.cfg))
        return self._bodies[key]

    def words(self, pid: int) -> int:
        """Body words on the page's score engine (Docling, else its first engine with text)."""
        page = self.by_id[pid]
        engine = next((e for e in (SCORE_ENGINE, *ENGINES) if (page.texts.get(e) or "").strip()), None)
        return self.body(pid, engine).count if engine else 0

    def blocks(self, a: UnitPage, b: UnitPage, ba: Any, bb: Any, *, numbers: bool) -> tuple[list[str], set[str], set[str], Optional[float]]:
        """Hard blocks 1-4 and 6 (block 5, the Final DOS, is checked first in ``judge``)."""
        r, cfg = self.r, self.cfg
        out: list[str] = []
        mine, theirs = set(ba.words - bb.words), set(bb.words - ba.words)
        if numbers and (any(ba.numeric(w) for w in mine) or any(bb.numeric(w) for w in theirs)):
            out.append(r.BLOCK_NUMBERS)
        if a.signed != b.signed or (a.signed and a.signature != b.signature):
            out.append(r.BLOCK_SIGNATURE)
        short = int(cfg["short_words"])
        if (a.signed and ba.count < short) or (b.signed and bb.count < short):
            out.append(r.BLOCK_SHORT_SIGNED)
        if a.provider and b.provider and a.provider != b.provider:
            out.append(r.BLOCK_PROVIDER)
        ink = None
        if min(ba.count, bb.count) < short or a.needs_image or b.needs_image:
            ink = self.ink(a.image, b.image)
            if ink is None or ink < float(cfg["ink_match"]):
                out.append(r.BLOCK_IMAGE)
        return out, mine, theirs, ink

    def _misread(self, a: UnitPage, b: UnitPage, mine: set[str], theirs: set[str], blocks: list[str]) -> bool:
        cap = int(self.cfg["misread_max_edits"])
        if self.r.BLOCK_NUMBERS in blocks and not self.r.misread_only(sorted(mine), sorted(theirs), cap):
            return False
        if self.r.BLOCK_SIGNATURE in blocks:
            if not (a.signed and b.signed):
                return False
            return all(self.r.edits(x, y, cap) <= cap for x, y in zip(a.signature, b.signature))
        return True

    def judge(self, x: int, y: int) -> Optional[Verdict]:
        """The pair's verdict (``x`` the earlier page); None when the pages share no engine or no words."""
        key = (x, y)
        if key not in self._pairs:
            self._pairs[key] = self._judge(x, y)
        return self._pairs[key]

    def _judge(self, x: int, y: int) -> Optional[Verdict]:
        cfg, r = self.cfg, self.r
        a, b = self.by_id[x], self.by_id[y]
        # Block 5 / R6 / E9: documents with different Final DOS never pair, not even on an image hash.
        if a.dos and b.dos and a.dos != b.dos:
            return Verdict(x, y, NO, "R6", blocks=(r.BLOCK_DOS,))
        if self.extra_block is not None:
            found = self.extra_block(x, y)
            if found:
                return Verdict(x, y, NO, "R6", blocks=(found,))
        if a.image_sha and a.image_sha == b.image_sha:  # step 5: the same scan
            return Verdict(x, y, YES, SAME_SCAN, score=1.0, length_ratio=1.0, exact=True)
        engine = self.engine(a, b)
        if engine is None:
            return None
        ba, bb = self.body(x, engine), self.body(y, engine)
        if not ba.tokens or not bb.tokens:
            return None
        small, big = sorted((ba.count, bb.count))
        ratio = small / big if big else 0.0
        exact = bool(ba.exact_key) and ba.exact_key == bb.exact_key
        share = r.word_share(ba, bb)
        s = 1.0 if exact else (share if share < float(cfg["word_gate"]) else r.gram_score(ba, bb))
        v = Verdict(x, y, NO, "R6", score=round(s, 4), length_ratio=round(ratio, 4), exact=exact, engine=engine)
        sure, low = float(cfg["sure"]), float(cfg["dicey_low"])
        if ratio >= float(cfg["length_min"]) and s >= low:
            blocks, mine, theirs, ink = self.blocks(a, b, ba, bb, numbers=True)
            read = {w for x in mine for w in ba.raw.get(x, (x,))} | {w for x in theirs for w in bb.raw.get(x, (x,))}
            v.blocks, v.ink, v.differs = tuple(blocks), ink, tuple(sorted(read))[:12]  # the words as read
            if not blocks:
                v.band, v.rule, v.case = (YES, "R5", "") if exact or s >= sure else (LLM, "R7", DU3)
                return v
            if (exact or s >= sure) and set(blocks) <= {r.BLOCK_NUMBERS, r.BLOCK_SIGNATURE} \
                    and self._misread(a, b, mine, theirs, blocks):
                v.band, v.rule, v.case = LLM, "R4", DU1
                return v
            if blocks == [r.BLOCK_IMAGE] and ink is not None and float(cfg["ink_dicey_low"]) <= ink < float(cfg["ink_match"]):
                v.band, v.rule, v.case = LLM, "R4", DU2
                return v
            # 2026-12-21 (user: "I dont want any partial to appear any more.. partial greater than whatever should go to
            # llm for check"): a sure match (exact or 0.99+) a hard block stopped goes to the LLM (DU7), no Copy of N.
            if exact or s >= sure:
                v.band, v.rule, v.case = LLM, "R4", DU7
                return v
            v.rule = "R4"
        contained = self._containment(x, y, a, b, ba, bb, engine)
        if contained is not None and contained.band != NO:
            contained.score = v.score
            return contained
        if contained is not None:
            v.containment = contained.containment
        if v.rule == "R6" and ratio < float(cfg["length_min"]):
            v.rule = "R3"
        return v

    def _containment(self, x: int, y: int, a: UnitPage, b: UnitPage, ba: Any, bb: Any, engine: str) -> Optional[Verdict]:
        """The shorter page inside the longer, in order (the date / number block not applied; the longer is the original)."""
        cfg = self.cfg
        (sid, sb), (lid, lb) = sorted(((x, ba), (y, bb)), key=lambda t: (t[1].count, t[0] == y))
        if not sb.count or sb.count >= lb.count:
            return None
        low, sure = float(cfg["dicey_low"]), float(cfg["sure"])
        if len(sb.words & lb.words) / len(sb.words) < low:
            return None
        share = in_order_share(sb.tokens, lb.tokens)
        if share < low:
            return None
        missing = tuple(sorted(w for w in sb.words - lb.words if sb.numeric(w)))
        blocks, _mine, _theirs, ink = self.blocks(a, b, ba, bb, numbers=False)
        v = Verdict(lid, sid, NO, "R4" if blocks else "R6", kind=CONTAINMENT, containment=round(share, 4),
                    length_ratio=round(sb.count / lb.count, 4), blocks=tuple(blocks), missing=missing[:6], ink=ink,
                    engine=engine)
        if blocks:
            return v
        # 2026-12-20 (user: "short page should be minimum 90% of long page"; "below it is not a duplicate"): a page
        # under containment_min_ratio of the longer page's length is no duplicate -- no LLM either (R3, length).
        if sb.count / lb.count < float(cfg.get("containment_min_ratio", 0.9)):
            v.rule = "R3"
            return v
        if share >= sure and not missing:
            v.band, v.rule = YES, "R5"
        elif (share < sure and not missing) or (share >= sure and len(missing) == 1):
            v.band, v.rule, v.case = LLM, "R7", DU4
        return v

    def better(self, p: int, q: int) -> Optional[int]:
        """The page that clearly reads better (readable over not; else OCR match 0.10+ higher), or None."""
        a, b = self.by_id[p], self.by_id[q]
        if a.readable is not None and b.readable is not None and a.readable != b.readable:
            return p if a.readable else q
        if a.match_rate is not None and b.match_rate is not None and abs(a.match_rate - b.match_rate) >= 0.10:
            return p if a.match_rate > b.match_rate else q
        return None


@dataclass
class Unit:
    document: Any
    pages: list[int]
    dos: frozenset[str] = frozenset()

    @property
    def standalone(self) -> bool:
        return len(self.pages) == 1


@dataclass
class EncounterEdge:
    original: Any  # document
    duplicate: Any  # document
    pairs: list[Verdict]
    rule: str  # ENCOUNTER_MATCH (E1), ENCOUNTER_CONTAINMENT (E2), PARTIAL_ENCOUNTER (E3), ENCOUNTER_TEXT
    match: float = 0.0  # the visit's match (0-1)
    sure: bool = False  # a Progress Note visit matching 100%: a duplicate without the LLM


@dataclass
class Ask:
    """One LLM item: the case, its pair (or DU5's pages) and who it is keyed on (the copy page)."""

    case: str
    key: int
    verdict: Optional[Verdict] = None
    group: list[int] = field(default_factory=list)
    sure_pairs: list[tuple[int, int]] = field(default_factory=list)
    ref: Optional[int] = None
    same_encounter: bool = False
    encounter: Optional[tuple[int, int]] = None  # DU6: (page k, pages) in the copy's encounter
    edge: Optional[EncounterEdge] = None  # DU9: the whole encounter copy, one answer for all its pages


@dataclass
class Plan:
    comparer: Comparer
    units: dict[Any, Unit]
    page_pairs: list[Verdict]  # standalone and within-encounter pairs that matched (yes / llm), one-to-one
    groups: list[list[int]]  # DU5
    edges: list[EncounterEdge]
    asks: dict[int, Ask]
    judged: dict[int, list[Verdict]]  # every page's verdicts (for its closest page, Copy of N, No confidence)
    review: dict[int, str]
    log: list[dict[str, Any]]
    # 2026-12-21 (user: "Short page with 100% match - check if previous page is duplicate if it is mark it as duplicate
    # also. else no and send to LLM"): a short standalone page (R1) that matches an earlier page exactly.
    short_pairs: list[Verdict] = field(default_factory=list)
    encounter_match: dict[int, float] = field(default_factory=dict)  # page -> its encounter's best match (2026-12-22)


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


def plan(pages: Sequence[UnitPage], all_texts: dict[str, Sequence[str]], *, cfg: Optional[dict[str, float]] = None,
         image_match: Optional[Callable[[Any, Any], bool]] = None,
         extra_block: Optional[Callable[[int, int], str]] = None,
         ink: Optional[Callable[[Any, Any], Optional[float]]] = None) -> Plan:
    """Steps 4-9: candidates in three passes, scored and banded, units and groups built, the LLM items queued."""
    cfg = cfg or settings()
    c = Comparer(pages, all_texts, cfg, image_match, extra_block, ink)
    units: dict[Any, Unit] = {}
    for p in pages:
        units.setdefault(p.document, Unit(p.document, [], p.dos)).pages.append(p.page_id)
    pos = {p.page_id: p.position for p in pages}
    doc_of = {p.page_id: p.document for p in pages}
    judged: dict[int, list[Verdict]] = {p.page_id: [] for p in pages}
    log: list[dict[str, Any]] = []
    seen: set[tuple[int, int]] = set()

    def judge(x: int, y: int) -> Optional[Verdict]:
        x, y = (x, y) if pos[x] < pos[y] else (y, x)
        v = c.judge(x, y)
        if v is not None and (x, y) not in seen:
            seen.add((x, y))
            judged[x].append(v)
            judged[y].append(v)
            if v.band != NO or v.strength >= 0.80 or v.blocks:
                log.append(v.log())
        return v

    # R1: a standalone Main page with min_words body words or fewer never takes part (pages of an encounter do).
    short = {u.pages[0] for u in units.values() if u.standalone and c.words(u.pages[0]) <= int(cfg["min_words"])}
    standalone = [u.pages[0] for u in units.values() if u.standalone and u.pages[0] not in short]
    standalone.sort(key=lambda pid: pos[pid])
    candidates: set[tuple[int, int]] = set()
    # Pass A: whole chart, sure copies only -- the image hash and the body fingerprint.
    index: dict[Any, list[int]] = {}
    for p in pages:
        if p.page_id in short:
            continue
        if p.image_sha:
            index.setdefault(("sha", p.image_sha), []).append(p.page_id)
        engine = SCORE_ENGINE if (p.texts.get(SCORE_ENGINE) or "").strip() else next(
            (e for e in ENGINES if (p.texts.get(e) or "").strip()), None)
        if engine:
            key = c.body(p.page_id, engine).exact_key
            if key:
                index.setdefault(("text", engine, key), []).append(p.page_id)
    for found in index.values():
        for i, y in enumerate(found):
            for x in found[:i]:
                same = doc_of[x] == doc_of[y]
                if same or (units[doc_of[x]].standalone and units[doc_of[y]].standalone):
                    candidates.add((x, y))
    # Pass B: every Main page against every other (2026-12-21, user: "first page and 15 page of a chart not compared";
    # was standalone pages only), the distance lowering the confidence, never the reach. The Final DOS, length and
    # middle-of-encounter rules still apply; a short standalone page (R1) only on a 100% match (short_pairs).
    every = sorted((p.page_id for p in pages if p.page_id not in short), key=lambda pid: pos[pid])
    for i, y in enumerate(every):
        for x in every[:i]:
            candidates.add((x, y))
    # Within one encounter (E4, E5): each page against the others of its encounter.
    encounters = [u for u in units.values() if not u.standalone]
    for u in encounters:
        for i, y in enumerate(u.pages):
            for x in u.pages[:i]:
                candidates.add((x, y))
    # 2026-12-21 (user: "Middle of progress note never marked duplicate"): a page inside a Progress Note encounter (not
    # its first or last page) is never a page-level duplicate; only a whole-encounter copy (E1-E3) takes it.
    def pn_middle(pid: int) -> bool:
        ordered = sorted(units[doc_of[pid]].pages, key=lambda q: pos[q])
        return (len(ordered) > 2 and pid not in (ordered[0], ordered[-1])
                and str(c.by_id[ordered[0]].page_type or "").strip() == "Progress Note")

    page_edges: list[Verdict] = []
    for x, y in sorted(candidates, key=lambda t: (pos[t[1]], pos[t[0]])):
        if pn_middle(x) or pn_middle(y):
            continue
        v = judge(x, y)
        if v is not None and v.band != NO:
            page_edges.append(v)

    # Pass C: each encounter against every earlier encounter with the same Final DOS (or by content when either has none).
    encounters.sort(key=lambda u: pos[u.pages[0]])
    edges: list[EncounterEdge] = []
    review: dict[int, str] = {}
    visit_match: dict[int, float] = {}  # page -> its visit's best end-to-end match to another visit (2026-12-22)
    for i, u in enumerate(encounters):
        for v in encounters[:i]:
            if u.dos and v.dos and u.dos != v.dos:
                continue  # E8 / E9
            share = visit_share(v, u, c)
            if share is not None:
                for pid in (*u.pages, *v.pages):
                    visit_match[pid] = max(visit_match.get(pid, 0.0), share)
            edge = _encounter_edge(judge, v, u, c)
            if edge is not None:
                edges.append(edge)
    # One-to-one for encounters: 2026-12-19 (user: "Encounter matching 2 or more encounters -> not a duplicate. No
    # need of reviewer"): an encounter in edges with 2+ others is not a duplicate, and no review flag.
    count: dict[Any, int] = {}
    for e in edges:
        count[e.original] = count.get(e.original, 0) + 1
        count[e.duplicate] = count.get(e.duplicate, 0) + 1
    found_edges = list(edges)  # every encounter pair found, for encounter_match_score
    edges = [e for e in edges if count[e.original] == 1 and count[e.duplicate] == 1]
    # Progress Note visits (2026-12-22, user): under 90% no duplicate; 100% a duplicate without the LLM.
    held: set[int] = set()  # pages of a Progress Note visit pair under 90%: no page-level pairing either
    kept_edges: list[EncounterEdge] = []
    for e in edges:
        e.match = _encounter_match(e, units)
        if _progress_note(e, units, c):
            if e.match < PN_ENCOUNTER_MIN:
                held.update(pid for d in (e.original, e.duplicate) for pid in units[d].pages)
                continue
            if e.match >= PN_ENCOUNTER_FULL and e.rule != PARTIAL_ENCOUNTER:
                e.sure = True
                for v in e.pairs:
                    v.band = YES
        kept_edges.append(e)
    edges = kept_edges
    encounter_match: dict[int, float] = dict(visit_match)
    for e in found_edges:
        e.match = e.match or _encounter_match(e, units)
        for pid in (*units[e.original].pages, *units[e.duplicate].pages):
            encounter_match[pid] = max(encounter_match.get(pid, 0.0), e.match)
    for e in edges:  # E3 until the LLM settles it pair by pair
        if e.rule in (PARTIAL_ENCOUNTER, ENCOUNTER_TEXT):
            for pid in units[e.duplicate].pages:
                review.setdefault(pid, f"{PARTIAL} {e.original}")
    in_edge = {pid for e in edges for d in (e.original, e.duplicate) for pid in units[d].pages} | held

    # Page-level graph (standalone + within one encounter): two pages pair one-to-one; 3+ go to DU5.
    # An encounter matching 2+ others is no duplicate (2026-12-19): its pages do not pair page by page either.
    multi = {d for d, n in count.items() if n > 1}
    page_edges = [v for v in page_edges if v.original not in in_edge and v.copy not in in_edge
                  and doc_of[v.original] not in multi and doc_of[v.copy] not in multi]
    nodes = sorted({pid for v in page_edges for pid in (v.original, v.copy)}, key=lambda pid: pos[pid])
    one_to_one: list[Verdict] = []
    groups: list[list[int]] = []
    for comp in _component_groups(nodes, [(v.original, v.copy) for v in page_edges]):
        comp.sort(key=lambda pid: pos[pid])
        if len(comp) == 2:
            one_to_one += [v for v in page_edges if {v.original, v.copy} == set(comp)]
        else:
            groups.append(comp[:GROUP_MAX])
            for pid in comp:  # until the LLM (DU5) says which pages copy which; past 4 pages, never settled
                review[pid] = f"{REPEATED}, {len(comp)} pages"

    # The LLM items (step 10), keyed on the copy page; a known sure copy of the original goes along (ref).
    sure_copy: dict[int, int] = {}
    for v in page_edges:
        if v.band == YES:
            sure_copy.setdefault(v.original, v.copy)
    asks: dict[int, Ask] = {}

    def queue(v: Verdict, case: str, **extra: Any) -> None:
        if v.copy in asks:
            return
        ref = sure_copy.get(v.original)
        asks[v.copy] = Ask(case, v.copy, verdict=v, ref=None if ref == v.copy else ref,
                           same_encounter=doc_of[v.original] == doc_of[v.copy] and not units[doc_of[v.copy]].standalone,
                           **extra)

    for e in edges:
        if e.sure:
            continue  # a Progress Note visit matching 100%: no LLM
        if len(e.pairs) >= ENCOUNTER_GROUP_MIN:  # DU9: the whole copy in one item, its answer for every page
            first = e.pairs[0].copy
            if first not in asks:
                asks[first] = Ask(DU9, first, edge=e)
            continue
        for k, v in enumerate(e.pairs):
            dup_doc = units[e.duplicate].pages
            where = (dup_doc.index(v.copy) + 1 if v.copy in dup_doc else k + 1, len(dup_doc))
            if e.rule == PARTIAL_ENCOUNTER:
                queue(v, DU6, encounter=where)
            elif e.rule == ENCOUNTER_TEXT:
                queue(v, DU8, encounter=where)
            elif v.band == LLM:
                queue(v, v.case)
            elif v.band == YES:
                queue(v, DU7)
    for v in one_to_one:
        if v.band == LLM:
            queue(v, v.case)
        elif v.band == YES:
            queue(v, DU7)
    for g in groups:
        sure = [(v.original, v.copy) for v in page_edges if v.band == YES and v.original in g and v.copy in g]
        if g[-1] not in asks:
            asks[g[-1]] = Ask(DU5, g[-1], group=g, sure_pairs=sure)
    # A short standalone page (R1) with a 100% match to an earlier page: a duplicate when the page before it is one,
    # else the LLM decides (DU7) -- settled in decide (2026-12-21, user).
    short_pairs: list[Verdict] = []
    first_of: dict[Any, int] = {}
    for p in sorted(pages, key=lambda q: pos[q.page_id]):
        engine = SCORE_ENGINE if (p.texts.get(SCORE_ENGINE) or "").strip() else next(
            (e for e in ENGINES if (p.texts.get(e) or "").strip()), None)
        key = c.body(p.page_id, engine).exact_key if engine else None
        if not key:
            continue
        x = first_of.setdefault((engine, key), p.page_id)
        if p.page_id not in short or x == p.page_id or (c.by_id[x].dos and p.dos and c.by_id[x].dos != p.dos):
            continue
        v = Verdict(x, p.page_id, LLM, SHORT_RUN, score=1.0, length_ratio=1.0, exact=True, engine=engine)
        v.case = DU7
        short_pairs.append(v)
        judged[x].append(v)
        judged[p.page_id].append(v)
        log.append(v.log())
        if p.page_id not in asks:
            asks[p.page_id] = Ask(DU7, p.page_id, verdict=v)
    return Plan(c, units, one_to_one, groups, edges, asks, judged, review, log, short_pairs, encounter_match)


def _encounter_edge(judge: Callable[[int, int], Optional[Verdict]], a: Unit, b: Unit, c: Comparer) -> Optional[EncounterEdge]:
    """Encounter ``b`` (later) against ``a`` (earlier): E1 (page k matches page k), E2 (the shorter inside the
    longer, in order) or E3 (some pages map)."""
    if len(a.pages) == len(b.pages):
        found = [judge(x, y) for x, y in zip(a.pages, b.pages)]
        if all(f is not None and f.kind == MATCH and f.band != NO for f in found):
            pairs = [Verdict(**{**f.__dict__, "original": x, "copy": y}) for f, x, y in zip(found, a.pages, b.pages)]  # type: ignore[union-attr]
            return EncounterEdge(a.document, b.document, pairs, ENCOUNTER_MATCH)
    total = {d.document: sum(c.words(p) for p in d.pages) for d in (a, b)}
    longer, shorter = (a, b) if (len(a.pages), total[a.document]) >= (len(b.pages), total[b.document]) else (b, a)
    mapped: list[Verdict] = []
    start = 0
    for page in shorter.pages:
        for k in range(start, len(longer.pages)):
            other = longer.pages[k]
            f = judge(other, page)
            if f is None or f.band == NO:
                continue
            if f.kind == CONTAINMENT and f.original != other:
                continue  # the shorter encounter's page must sit inside the longer's
            mapped.append(Verdict(**{**f.__dict__, "original": other, "copy": page}))
            start = k + 1
            break
    if mapped and len(mapped) == len(shorter.pages):
        return EncounterEdge(longer.document, shorter.document, mapped, ENCOUNTER_CONTAINMENT)
    reprint = _encounter_text_edge(a, b, c)
    if reprint is not None and len(reprint.pairs) > len(mapped):
        return reprint
    if mapped:
        return EncounterEdge(longer.document, shorter.document, mapped, PARTIAL_ENCOUNTER)
    return None


def _encounter_match(e: EncounterEdge, units: dict[Any, Unit]) -> float:
    """The visit's match: the end-to-end word match (ENCOUNTER_TEXT), else the page pairs' mean over the copy's pages."""
    if not e.pairs:
        return 0.0
    if e.rule == ENCOUNTER_TEXT:
        return e.pairs[0].score
    pages = max(len(units[e.duplicate].pages), len(e.pairs))
    return sum(v.strength for v in e.pairs) / pages


def _progress_note(e: EncounterEdge, units: dict[Any, Unit], c: Comparer) -> bool:
    """Either visit's first page is a Progress Note."""
    return any(str(c.by_id[units[d].pages[0]].page_type or "").strip() == "Progress Note"
               for d in (e.original, e.duplicate) if units[d].pages)


def _encounter_engine(a: Unit, b: Unit, c: Comparer) -> Optional[str]:
    """The one engine every page of both visits read (Docling first)."""
    for engine in (SCORE_ENGINE, *ENGINES):
        if all((c.by_id[pid].texts.get(engine) or "").strip() for pid in (*a.pages, *b.pages)):
            return engine
    return None


def _stream(u: Unit, pages: Sequence[int], c: Comparer, engine: str) -> list[str]:
    return [w for pid in pages for w in c.body(pid, engine).tokens]


def like_for_like(a: Unit, b: Unit, c: Comparer, engine: str, gate: float = 0.5) -> Optional[float]:
    """The two visits matched like for like (2026-12-22, user: "if one has 7 pages and other 5.. then compare only 5
    with 5"): the shorter visit against each run of as many pages in the longer, the best run kept; the score is the
    words matched in order over the larger side of that pair (0-1). None under ``gate`` of distinct words in common."""
    short, long_ = (a, b) if len(a.pages) <= len(b.pages) else (b, a)
    ts = _stream(short, short.pages, c, engine)
    if not ts:
        return None
    n, best = len(short.pages), None
    for k in range(len(long_.pages) - n + 1):
        tw = _stream(long_, long_.pages[k:k + n], c, engine)
        if not tw:
            continue
        ss, sw = set(ts), set(tw)
        if len(ss & sw) / min(len(ss), len(sw)) < gate:
            continue
        blocks = difflib.SequenceMatcher(None, ts, tw, autojunk=False).get_matching_blocks()
        score = sum(m.size for m in blocks) / max(len(ts), len(tw))
        best = score if best is None else max(best, score)
    return best


def visit_share(a: Unit, b: Unit, c: Comparer, gate: float = 0.5) -> Optional[float]:
    """The visits' like-for-like match (``like_for_like``) on the one engine every page read; None when none."""
    engine = _encounter_engine(a, b, c)
    return None if engine is None else like_for_like(a, b, c, engine, gate)


def _encounter_text_edge(a: Unit, b: Unit, c: Comparer) -> Optional[EncounterEdge]:
    """Visit ``b`` (later) is visit ``a`` printed again: the two visits' body words, end to end, match in order
    (ENCOUNTER_TEXT_MIN) though the page breaks moved. Each page of ``b`` pairs with the page of ``a`` holding most
    of its words; every pair is the LLM's question (DU8), and the run from b's first page decides (``decide``)."""
    engine = _encounter_engine(a, b, c)
    if engine is None:
        return None
    spans: dict[Any, list[tuple[int, int, int]]] = {}
    stream: dict[Any, list[str]] = {}
    for u in (a, b):
        tokens: list[str] = []
        spans[u.document] = []
        for pid in u.pages:
            body = c.body(pid, engine).tokens
            spans[u.document].append((pid, len(tokens), len(tokens) + len(body)))
            tokens += list(body)
        stream[u.document] = tokens
    ta, tb = stream[a.document], stream[b.document]
    if not ta or not tb:
        return None
    small, big = sorted((len(ta), len(tb)))
    share = like_for_like(a, b, c, engine, gate=ENCOUNTER_TEXT_MIN)  # like pages only (2026-12-22, user)
    if share is None or share < ENCOUNTER_TEXT_MIN:
        return None
    blocks = difflib.SequenceMatcher(None, ta, tb, autojunk=False).get_matching_blocks()
    owner_a = [0] * len(ta)  # token index in a -> page id
    for pid, start, end in spans[a.document]:
        for i in range(start, end):
            owner_a[i] = pid
    pairs: list[Verdict] = []
    for pid, start, end in spans[b.document]:
        if end <= start:
            continue
        votes: dict[int, int] = {}
        for m in blocks:
            lo, hi = max(start, m.b), min(end, m.b + m.size)
            for j in range(lo, hi):
                owner = owner_a[m.a + (j - m.b)]
                votes[owner] = votes.get(owner, 0) + 1
        if not votes:
            continue
        original, n = max(votes.items(), key=lambda t: (t[1], -c.by_id[t[0]].position))
        if n / (end - start) < ENCOUNTER_TEXT_PAGE:
            continue
        pairs.append(Verdict(original, pid, LLM, ENCOUNTER_TEXT, case=DU8, score=round(share, 4),
                             length_ratio=round(small / big, 4), containment=round(n / (end - start), 4),
                             engine=engine))
    if not pairs:
        return None
    return EncounterEdge(a.document, b.document, pairs, ENCOUNTER_TEXT)


# --- the decision (step 10-12) ---------------------------------------------------------------------


def llm_items(p: Plan, *, page_number: Callable[[int], Any], dos_text: Callable[[int], str]) -> list[Any]:
    """The plan's asks as call-group-9 items: FACTS (scores, blocks, differing words, DOS, signed, page numbers;
    never page text) and the page images, the original first."""
    from modules.llm_assist import batch

    by_id = p.comparer.by_id
    items = []
    for key, ask in p.asks.items():
        sid = SCENARIOS[ask.case]
        if ask.case == DU5:
            letters = dict(zip(ask.group, LETTERS))
            facts = {"pairs": "; ".join(f"{letters[v.original]}-{letters[v.copy]} {v.strength:.2f}"
                                        for pid in ask.group for v in p.judged.get(pid, [])
                                        if v.original in letters and v.copy in letters and v.original == pid) or "none",
                     "sure_pairs": ", ".join(f"{letters[x]}-{letters[y]}" for x, y in ask.sure_pairs) or "none",
                     "dos_list": "; ".join(f"{letters[pid]} {dos_text(pid)}" for pid in ask.group),
                     "pages": ", ".join(f"{letters[pid]} = page {page_number(pid)}" for pid in ask.group)}
            images = {role: by_id[pid].image for role, pid in zip("abcd", ask.group) if by_id[pid].image is not None}
            if len(images) < len(ask.group):
                continue
            items.append(batch.Item(page_id=key, asked=[sid], facts={sid: facts}, images=images, as_image=True))
            continue
        if ask.case == DU9 and ask.edge is not None:
            e = ask.edge
            shown = e.pairs[:ENCOUNTER_GROUP_IMAGES]
            images = {}
            for (ra, rb), v in zip(PAIR_ROLES, shown):
                if by_id[v.original].image is None or by_id[v.copy].image is None:
                    break
                images[ra], images[rb] = by_id[v.original].image, by_id[v.copy].image
            if len(images) < 2 * len(shown):
                continue
            o = sorted(p.units[e.original].pages, key=lambda q: by_id[q].position)
            d = sorted(p.units[e.duplicate].pages, key=lambda q: by_id[q].position)
            facts = {"range_a": f"pages {page_number(o[0])}-{page_number(o[-1])}",
                     "range_b": f"pages {page_number(d[0])}-{page_number(d[-1])}",
                     "visit_match": f"{e.match:.2f}", "pairs": len(e.pairs), "shown": len(shown),
                     "pair_scores": "; ".join(f"{page_number(v.original)}-{page_number(v.copy)} {v.strength:.2f}"
                                              for v in e.pairs),
                     "dos": dos_text(d[0])}
            items.append(batch.Item(page_id=key, asked=[sid], facts={sid: facts}, images=images, as_image=True))
            continue
        v = ask.verdict
        a, b = by_id[v.original], by_id[v.copy]
        if a.image is None or b.image is None:
            continue
        facts = {"score": f"{v.score:.2f}", "block": ", ".join(v.blocks) or "none",
                 "diffs": ", ".join(v.differs) or "none", "dos_a": dos_text(v.original), "dos_b": dos_text(v.copy),
                 "signed_a": "yes" if a.signed else "no", "signed_b": "yes" if b.signed else "no",
                 "page_a": page_number(v.original), "page_b": page_number(v.copy),
                 "same_encounter": "yes" if ask.same_encounter else "no",
                 "ink_overlap": "unknown" if v.ink is None else round(v.ink * 100),
                 "page_kind": "form or handwritten" if (a.needs_image or b.needs_image) else "short page",
                 "length_ratio": f"{v.length_ratio:.2f}", "containment": f"{v.containment:.2f}",
                 "missing_on_longer": ", ".join(v.missing) or "none", "dos": dos_text(v.copy),
                 "k_in_encounter": (ask.encounter or (1, 1))[0], "encounter_pages": (ask.encounter or (1, 1))[1]}
        images = {"a": a.image, "b": b.image}
        if ask.ref is not None and by_id.get(ask.ref) is not None and by_id[ask.ref].image is not None \
                and ask.case in (DU1, DU2, DU3, DU7):
            images["ref"] = by_id[ask.ref].image
        items.append(batch.Item(page_id=key, asked=[sid], facts={sid: facts}, images=images, as_image=True))
    return items


def _answer(answers: dict[int, Any], key: int, cfg: dict[str, float]) -> tuple[Optional[dict[str, Any]], Optional[float]]:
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


def decide(p: Plan, answers: Optional[dict[int, Any]] = None) -> dict[int, Any]:
    """Every Main page's ``dup_rules.Outcome``. ``answers``: {item key: {"json": ...}} from call group 9 (none: the
    LLM was off -- every dicey pair ends No)."""
    from modules import confidence as conf
    from modules.blank_junk import dup_rules

    answers = answers or {}
    cfg, c = p.comparer.cfg, p.comparer
    llm_min = float(cfg["llm_min"])
    pos = {pid: page.position for pid, page in c.by_id.items()}
    outcomes = {pid: dup_rules.Outcome(pid) for pid in c.by_id}
    dup: dict[int, tuple[int, str, float, str, str, float]] = {}  # copy -> (original, rule, confidence, by, case, score)
    said_no: dict[int, tuple[float, str]] = {}  # page -> (the LLM's no confidence, case)

    def factor(x: int, y: int) -> float:
        return dup_rules.distance_factor(abs(pos[x] - pos[y]), cfg)

    def settle(v: Verdict) -> tuple[bool, Optional[float], str]:
        """(duplicate?, base confidence, decided by) for one pair."""
        if v.band == YES:
            # DU7 (2026-12-21, user): the LLM verifies a sure pair; its no (sure enough) keeps the page Main.
            asked = p.asks.get(v.copy)
            if asked is not None and asked.case == DU7 and asked.verdict is v:
                found, confidence = _answer(answers, v.copy, cfg)
                if found is not None and confidence is not None and confidence >= llm_min:
                    if str(found.get("duplicate")) == "no":
                        said_no[v.copy] = (confidence, DU7)
                        return False, None, "llm"
                    if str(found.get("duplicate")) == "yes":
                        return True, max(confidence, conf.duplicate_match(v.strength)), "llm"
            return True, conf.duplicate_match(v.strength), "code"
        if v.band == LLM:
            asked = p.asks.get(v.copy)
            if asked is None or asked.verdict is None or asked.verdict.original != v.original:
                return False, None, ""  # another pair of this page was asked: this one ends No
            found, confidence = _answer(answers, v.copy, cfg)
            if found is not None and confidence is not None and confidence >= llm_min:
                if str(found.get("duplicate")) == "yes":
                    return True, confidence, "llm"
                said_no[v.copy] = (confidence, v.case)
            return False, None, "llm" if found is not None else ""
        return False, None, "code"

    for v in p.page_pairs:  # standalone pairs and pairs inside one encounter (E4, E5)
        ok, base, by = settle(v)
        if not ok:
            continue
        original, copy = v.original, v.copy
        if v.kind == MATCH:  # the copy that reads better is the original; else the earlier
            best = c.better(original, copy)
            if best == copy:
                original, copy = copy, original
        rule = v.rule if v.kind == MATCH else CONTAINMENT
        dup[copy] = (original, WITHIN if c.by_id[copy].document == c.by_id[original].document
                     and not p.units[c.by_id[copy].document].standalone else rule,
                     max(0.30, float(base) * factor(original, copy)), by, v.case, v.strength)

    for g in p.groups:  # DU5: the LLM says which pages copy which
        found, confidence = _answer(answers, g[-1], cfg)
        if found is None or confidence is None or confidence < llm_min:
            continue
        letters = dict(zip(LETTERS, g))
        for item in found.get("copies") or []:
            page, of = letters.get(str((item or {}).get("page") or "").strip().upper()), \
                letters.get(str((item or {}).get("copy_of") or "").strip().upper())
            if page is None or of is None or page == of or page in dup:
                continue
            dup[page] = (of, REPEATED, max(0.30, confidence * factor(of, page)), "llm", DU5, 1.0)

    for e in p.edges:  # encounters: all or nothing for E1 / E2; E3 pair by pair
        group = p.asks.get(e.pairs[0].copy) if e.pairs else None
        if group is not None and group.case == DU9 and group.edge is e:  # one answer for every page (2026-12-22)
            found, confidence = _answer(answers, group.key, cfg)
            if found is not None and confidence is not None and confidence >= llm_min:
                if str(found.get("duplicate")) == "yes":
                    first_o, first_d = e.pairs[0].original, e.pairs[0].copy
                    for v in e.pairs:
                        if v.copy not in dup:
                            dup[v.copy] = (v.original, e.rule, max(0.30, confidence * factor(first_o, first_d)),
                                           "llm", DU9, v.strength)
                else:
                    for v in e.pairs:
                        said_no[v.copy] = (confidence, DU9)
            continue
        settled = [(v, *settle(v)) for v in e.pairs]
        if e.rule == ENCOUNTER_TEXT:  # DU8: the LLM's yes per page; the run from the first page decides below
            for v, ok, base, by in settled:
                if ok and v.copy not in dup:
                    dup[v.copy] = (v.original, ENCOUNTER_TEXT, max(0.30, float(base) * factor(v.original, v.copy)),
                                   by, DU8, v.strength)
            continue
        if e.rule == PARTIAL_ENCOUNTER:  # E3: only the LLM's yes (DU6) takes a page out, even on a sure pair
            for v, ok, base, by in settled:
                if v.band == YES:
                    found, confidence = _answer(answers, v.copy, cfg) if (p.asks.get(v.copy) or Ask("", 0)).verdict is v \
                        else (None, None)
                    ok = bool(found and confidence is not None and confidence >= llm_min and found.get("duplicate") == "yes")
                    base, by = confidence, "llm"
                if ok and v.copy not in dup:
                    dup[v.copy] = (v.original, PARTIAL_ENCOUNTER, max(0.30, float(base) * factor(v.original, v.copy)),
                                   by, DU6, v.strength)
            continue
        if not all(ok for _v, ok, _b, _by in settled):
            continue  # any pair No: the whole encounter stays its own
        original_doc, duplicate_doc = e.original, e.duplicate
        pairs = [(v.original, v.copy) for v in e.pairs]
        if e.rule == ENCOUNTER_MATCH:  # the encounter that reads better, else the earlier
            ups = sum(1 for x, y in pairs if c.better(x, y) == y)
            downs = sum(1 for x, y in pairs if c.better(x, y) == x)
            if ups > downs:
                original_doc, duplicate_doc = duplicate_doc, original_doc
                pairs = [(y, x) for x, y in pairs]
        first_o, first_d = p.units[original_doc].pages[0], p.units[duplicate_doc].pages[0]
        weakest = min(float(base) for _v, _ok, base, _by in settled)
        confidence = max(0.30, weakest * factor(first_o, first_d))
        by = "llm" if any(b == "llm" for _v, _ok, _b, b in settled) else "code"
        for (x, y), (v, _ok, _base, _by) in zip(pairs, settled):
            dup[y] = (x, e.rule, confidence, by, v.case, v.strength)

    # Short standalone pages with a 100% match (2026-12-21, user): in page order, a duplicate when the Main page just
    # before is one; else the LLM's yes (DU7); no answer -> No.
    at_position = {page.position: pid for pid, page in c.by_id.items()}
    for v in sorted(p.short_pairs, key=lambda q: pos[q.copy]):
        if v.copy in dup:
            continue
        before = at_position.get(pos[v.copy] - 1)
        if before is not None and before in dup:
            dup[v.copy] = (v.original, SHORT_RUN, max(0.30, conf.duplicate_match(1.0) * factor(v.original, v.copy)),
                           "code", "", 1.0)
            continue
        asked = p.asks.get(v.copy)
        found, confidence = _answer(answers, v.copy, cfg) if asked is not None and asked.verdict is v else (None, None)
        if found is not None and confidence is not None and confidence >= llm_min:
            if str(found.get("duplicate")) == "yes":
                dup[v.copy] = (v.original, SHORT_RUN, max(0.30, confidence * factor(v.original, v.copy)), "llm", DU7, 1.0)
            else:
                said_no[v.copy] = (confidence, DU7)

    # 2026-12-21 (user: "middle of encounter dont start marking duplicates"): in an encounter of 2+ pages a page is a
    # duplicate only when every page before it in the encounter is one too -- the run starts at its first page; any
    # other (a page-level, partial-encounter or LLM match in the middle) is undone.
    for unit in p.units.values():
        if unit.standalone:
            continue
        broken = False
        for pid in sorted(unit.pages, key=lambda q: pos[q]):
            if pid not in dup:
                broken = True
            elif broken:
                del dup[pid]

    def root(pid: int) -> int:
        seen: set[int] = set()
        while pid in dup and pid not in seen:
            seen.add(pid)
            pid = dup[pid][0]
        return pid

    for pid in list(dup):
        if root(pid) == pid:  # a cycle (A copy of B, B copy of A): the earlier page stays
            del dup[pid]
    for pid, (original, rule, confidence, by, case, score) in dup.items():
        out = outcomes[pid]
        out.label, out.original, out.rule, out.score = "duplicate", root(original), rule, round(score, 4)
        out.distance = abs(pos[pid] - pos[out.original])
        # 2026-12-21 (user: "if an earlier page duplicate of latter then reduce confidence"): x BACKWARD_FACTOR.
        if pos[pid] < pos[out.original]:
            confidence = max(0.30, confidence * BACKWARD_FACTOR)
        out.confidence, out.decided_by, out.case = round(confidence, 4), by, case
    for pid, out in outcomes.items():
        verdicts = sorted(p.judged.get(pid) or [], key=lambda v: -v.strength)
        out.compared = [{"page_id": v.copy if v.original == pid else v.original, "similarity": round(v.strength, 4),
                         "exact": v.exact, "blocked_by": ", ".join(v.blocks), "band": v.band, "rule": v.rule,
                         **({"case": v.case} if v.case else {})} for v in verdicts[:3]]
        out.closest = dict(out.compared[0]) if out.compared else None
        out.page_match = verdicts[0].strength if verdicts else None
        out.encounter_match = p.encounter_match.get(pid)
        if out.is_duplicate:
            continue
        out.review = p.review.get(pid, "")
        if pid in said_no:
            out.confidence, out.decided_by, out.case = round(said_no[pid][0], 4), "llm", said_no[pid][1]
        else:
            out.confidence, out.decided_by = conf.duplicate_no(verdicts[0].strength if verdicts else None), "code"
        # No "Copy of N" (2026-12-21, user: "I dont want any partial to appear any more"): a blocked sure match went
        # to the LLM (DU7); a page it did not make a duplicate is plainly No.
    return outcomes


def find_units(pages: Sequence[UnitPage], all_texts: dict[str, Sequence[str]], *,
               cfg: Optional[dict[str, float]] = None, dup_cfg: Optional[dict[str, float]] = None,
               image_match: Optional[Callable[[Any, Any], bool]] = None,
               extra_block: Optional[Callable[[int, int], str]] = None,
               answers: Optional[dict[int, Any]] = None,
               ink: Optional[Callable[[Any, Any], Optional[float]]] = None) -> dict[int, Any]:
    """Every Main page's Outcome, the LLM's ``answers`` applied (none: the dicey pairs end No)."""
    merged = settings({**(dup_cfg or {}), **(cfg or {})})
    return decide(plan(pages, all_texts, cfg=merged, image_match=image_match, extra_block=extra_block, ink=ink), answers)


def _is_short(row: dict[str, Any]) -> bool:
    votes = row.get("votes") if isinstance(row.get("votes"), dict) else {}
    return bool(votes.get("is_short"))


def junk_copies(order: Sequence[int], main_ids: set[int], bj: dict[int, dict[str, Any]],
                texts: dict[int, dict[str, str]], dup_cfg: dict[str, Any], *,
                images: Optional[dict[int, Any]] = None,
                image_match: Optional[Callable[[Any, Any], bool]] = None) -> dict[int, int]:
    """2026-12-08 (user: "Original is Junk - its duplicate 100% should become Junk ... for 100%
    duplicates consider the junk pages too, if not short page"): {Main page: the earlier Blank /
    Junk page whose body text it repeats exactly}. Neither page may be a short page; a page under
    ``short_words`` body words also needs its image to match (as any duplicate).

    2026-12-22 (user: "Junk pages not blank and not short or short but visual - duplicates keep on"):
    the original is a Junk page, never a Blank one. A short visual page counts: the short-page rule
    skips visual pages (blank_junk.stage.short_verdict), so they never carry ``is_short``."""
    from modules.blank_junk import dup_rules

    junk = [pid for pid in order if str((bj.get(pid) or {}).get("blank_junk_flag") or "") == "junk"
            and not _is_short(bj.get(pid) or {})]
    if not junk:
        return {}
    repeated = {e: dup_rules.repeated_band_lines([(texts.get(pid) or {}).get(e) or "" for pid in order], dup_cfg)
                for e in ENGINES}
    cache: dict[tuple[int, str], Any] = {}

    def body(pid: int, engine: str) -> Any:
        if (pid, engine) not in cache:
            text = (texts.get(pid) or {}).get(engine) or ""
            cache[(pid, engine)] = dup_rules.body(dup_rules.body_text(text, repeated[engine], dup_cfg))
        return cache[(pid, engine)]

    match = image_match or (lambda a, b: dup_rules.images_match(a, b, float(dup_cfg["image_min_match"])))
    position = {pid: i for i, pid in enumerate(order)}
    found: dict[int, int] = {}
    for pid in order:
        if pid not in main_ids or _is_short(bj.get(pid) or {}):
            continue
        # 2026-12-19 (user): a junk page earlier OR later in the chart.
        for original in sorted(junk, key=lambda j: abs(position[j] - position[pid])):
            if original == pid:
                continue
            engine = next((e for e in ENGINES if ((texts.get(pid) or {}).get(e) or "").strip()
                           and ((texts.get(original) or {}).get(e) or "").strip()), None)
            if engine is None:
                continue
            mine, theirs = body(pid, engine), body(original, engine)
            if not mine.exact_key or mine.exact_key != theirs.exact_key:
                continue
            if mine.count < int(dup_cfg["short_words"]) and not match((images or {}).get(pid), (images or {}).get(original)):
                continue
            found[pid] = original
            break
    return found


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


def record_checks(chart_name: str, found: Plan, answers: dict[int, Any], page_number: dict[int, Any],
                  outcomes: dict[int, Any]) -> None:
    """The duplicate questions in llm_checks.csv / llm_assist.csv and their tokens in llm_usage.csv (2026-12-20), written
    after the decision (2026-12-21, user: "DuplicateLLM seems off.. the extracted should show yes if that is what was
    fed"): extracted = the pair the code fed (duplicate yes, its original page); kept = the page's final verdict;
    agrees = the final verdict is the LLM's."""
    from common import llm_checks, llm_usage

    rows = []
    for key, a in answers.items():
        ask = found.asks[key]
        j = a.get("json") if isinstance(a.get("json"), dict) else {}
        said_yes = str(j.get("duplicate") or "").strip().lower() == "yes" or bool(j.get("copies"))
        original = getattr(getattr(ask, "verdict", None), "original", None)
        if original is None and getattr(ask, "edge", None) is not None and ask.edge.pairs:  # DU9: the visit's first page
            original = ask.edge.pairs[0].original
        out = outcomes.get(key)
        final_yes = bool(out is not None and out.is_duplicate)
        if final_yes:
            kept = f"duplicate of page {page_number.get(out.original)}"
        elif said_yes:
            kept = ("no: a page in the middle of its encounter (the encounter's earlier pages are no duplicates)"
                    if key in _middle_of_encounter(found) else "no: the LLM's yes was not used (confidence or rules)")
        else:
            kept = "no"
        rows.append(llm_checks.row(
            "duplicates", {"page_number": page_number.get(key), "page_name": ""}, "duplicates", case=ask.case, sent=True,
            extracted={"duplicate": "yes", "original_page": page_number.get(original) if original is not None else None,
                       "group": [page_number.get(g) for g in (getattr(ask, "group", None) or [])]
                       or [page_number.get(v.copy) for v in (ask.edge.pairs if getattr(ask, "edge", None) else [])]
                       or None},
            answer={**a, "prompt_version": a.get("version")}, kept=kept,
            method="rejected" if "error" in a else "llm",
            agrees=None if "error" in a else final_yes == said_yes))
    llm_checks.record(chart_name, "duplicates", rows)
    llm_usage.record(chart_name, "duplicates", "duplicates", llm_checks.usage_rows(rows, "duplicates", "duplicates"))


def _middle_of_encounter(found: Plan) -> set[int]:
    """Pages of a 2+ page encounter that are not its first page."""
    pos = {pid: page.position for pid, page in found.comparer.by_id.items()}
    out: set[int] = set()
    for unit in found.units.values():
        if not unit.standalone:
            out.update(sorted(unit.pages, key=lambda q: pos[q])[1:])
    return out


def ask_llm(chart_id: int, chart_name: str, found: Plan, page_number: dict[int, Any],
            dos_text: Callable[[int], str]) -> tuple[dict[int, Any], dict[str, Any]]:
    """Step 10: call group 9 on the plan's dicey pairs. ({item key: answer}, a summary). Off or not configured:
    no call, and the dicey pairs end No (the summary says so)."""
    from common import llm_answers
    from modules.llm_assist import batch
    from modules.llm_assist.stage import status

    state = status("duplicates")
    summary: dict[str, Any] = {"dicey": len(found.asks), "llm_on": bool(state["ready"]), "asked": 0}
    if not found.asks:
        return {}, summary
    if not state["ready"]:
        summary["not_asked"] = f"{state['reason']}: the {len(found.asks)} dicey pair(s) end No"
        return {}, summary
    items = llm_items(found, page_number=lambda pid: page_number.get(pid) or "?", dos_text=dos_text)
    got = batch.ask_items(GROUP, items, chart_id=chart_id, chart_name=chart_name) if items else {}
    answers = {key: next(iter(v.values())) for key, v in got.items() if v}
    summary["asked"] = len(items)
    summary["unanswered"] = sum(1 for a in answers.values() if "error" in a)
    kept = {}
    for key, a in answers.items():
        j = a.get("json") if isinstance(a.get("json"), dict) else {}
        kept[key] = {"case": found.asks[key].case, "duplicate": j.get("duplicate"),
                     "copies": len(j.get("copies") or []) if "copies" in j else None,
                     "confidence": j.get("confidence"), "model": a.get("model"), "prompt_version": a.get("version"),
                     **({"error": a["error"]} if "error" in a else {}), **({"cached": True} if a.get("cached") else {})}
    llm_answers.record(chart_name, "duplicates", kept)
    return answers, summary


def run(chart_id: int, chart_name: str, pages: list[dict[str, Any]], inputs: list[Any],
        rows: list[dict[str, Any]], bj: dict[int, dict[str, Any]], *,
        families: Sequence[str] = ("Progress Note",)) -> dict[str, Any]:
    """Steps 1-13 of "Duplicates: logic and LLM calls" (2026-12-19, user): compare the Main pages (``plan``), ask
    the LLM on the dicey pairs (call group 9), decide (``decide``), write their pass-3 verdicts, and mark the
    duplicates in ``inputs`` (kind ``duplicate``, no text). ``pages``: the sequenced order.
    Returns {"duplicates": {page_id: original}, ...}. ``families`` is kept for the callers (block 5 now applies
    to every page type)."""
    from common.config import page_image_path
    from common.db import (
        connect, get_ocr_texts, get_quality_map, list_manifest_members, mark_blank_junk_final,
        non_printed_page_ids, upsert_blank_junk,
    )
    from apps.worker.stages._support import unwrap_ocr_content
    from modules.blank_junk import stage as bj_stage
    from modules.continuity.signature import signed_page_names

    method = bj_stage.method
    with connect() as conn:
        final1 = get_ocr_texts(conn, chart_id, "docling")
        final2 = get_ocr_texts(conn, chart_id, "azuredocintel")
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
    main_pages = []
    for page in pages:
        item, row = by_input.get(page["id"], (None, {}))
        if item is None or item.kind != "main" or row.get("document_seq") is None:
            continue
        readable, rate = _reading(quality.get(page["id"]) or {})
        main_pages.append(UnitPage(
            page_id=page["id"], position=len(main_pages), document=row["document_seq"], texts=texts[page["id"]],
            signed=page["id"] in signed, signature=bj_stage._signature_key(details.get(page["page_name"])),
            needs_image=page["id"] in needs_image, image=page_image_path(chart_name, page["page_name"]),
            dos=_dates(row), page_type=item.page_type or "", image_sha=str(page.get("image_sha256") or "").strip(),
            provider=providers.get(page["id"], ""), readable=readable, match_rate=rate,
            page_number=page.get("page_number")))
    cfg = settings(method.canon().raw.get("duplicate_logic"))
    found = plan(main_pages, {e: [t[e] for t in texts.values()] for e in ENGINES}, cfg=cfg)
    number = {p["id"]: p.get("page_number") for p in pages}
    unit_dos = {u.page_id: u.dos for u in main_pages}
    try:
        answers, llm_summary = ask_llm(chart_id, chart_name, found, number,
                                       lambda pid: ", ".join(sorted(unit_dos.get(pid) or ())) or "none")
    except Exception as exc:  # noqa: BLE001 - one bad call must not sink the chart: the dicey pairs end No
        logger.exception("duplicate check chart=%s: LLM failed", chart_name)
        answers, llm_summary = {}, {"dicey": len(found.asks), "error": str(exc)[:200]}
    outcomes = decide(found, answers)
    record_checks(chart_name, found, answers, number, outcomes)

    follows_junk = junk_copies([p["id"] for p in pages], {u.page_id for u in main_pages}, bj, texts, cfg,
                               images={p["id"]: page_image_path(chart_name, p["page_name"]) for p in pages})

    duplicates: dict[int, int] = {}
    records: dict[str, dict[str, Any]] = {}
    # 2026-12-10 (user): a page the LLM made Main keeps the blank / junk stage's own verdict on its pass-3 row.
    with connect() as conn:
        for page_id, out in outcomes.items():
            page = page_by_id[page_id]
            final = bj.get(page_id) or {}
            record = bj_stage.duplicate_record(out, page_by_id)
            record["checked"] = FOUND_AFTER
            record.update({k: v for k, v in (("decided_by", out.decided_by), ("case", out.case),
                                             ("duplicate_confidence", out.confidence),
                                             ("page_match", out.page_match and round(out.page_match, 4)),
                                             ("encounter_match", out.encounter_match and round(out.encounter_match, 4)))
                           if v not in ("", None)})
            own_flag = str(final.get("raw_blank_junk_flag") or "") or "not_blank_junk"
            if own_flag == "duplicate":
                own_flag = "not_blank_junk"
            flag, original, reason = own_flag, None, str(final.get("reason") or "")
            confidence = final.get("raw_confidence", final.get("confidence"))
            subtype = final.get("raw_junk_subtype") if own_flag == "junk" else None
            if page_id in follows_junk:
                source = bj.get(follows_junk[page_id]) or {}
                flag, original = str(source.get("blank_junk_flag")), follows_junk[page_id]
                subtype, confidence = source.get("junk_subtype"), source.get("confidence")
                reason = (f"duplicate_of_page_id:{original} (100% text match of a {flag} page: "
                          f"{flag} as its original; {FOUND_AFTER})")
            elif out.is_duplicate and out.original is not None:
                flag, original = "duplicate", out.original
                by = f"the LLM ({out.case})" if out.decided_by == "llm" else "code"
                reason = (f"duplicate_of_page_id:{out.original} ({out.rule}, score={out.score:.4f}, "
                          f"{out.distance} Main pages apart, decided by {by}; {FOUND_AFTER})")
                confidence = out.confidence
                duplicates[page_id] = out.original
            elif out.label == "copy" and out.original is not None:
                original = out.original
                note = (f"{bj_stage.SAME_CONTENT_MARK}{out.original} (Copy of: a 0.99+ text match, "
                        f"not a duplicate: {out.blocked_by}; {FOUND_AFTER})")
                reason = f"{reason}; {note}" if reason else note
            elif out.review:
                note = f"{bj_stage.REVIEW_MARK}{out.review} ({FOUND_AFTER})"
                reason = f"{reason}; {note}" if reason else note
            if not out.is_duplicate and out.decided_by == "llm" and out.case and page_id not in follows_junk:
                # 2026-12-22 (user): the LLM's no is recorded too, so review-ui greys the verdict it decided.
                note = f"not a duplicate, decided by the LLM ({out.case}; {FOUND_AFTER})"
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
        if item.page_id in follows_junk:
            source = bj.get(follows_junk[item.page_id]) or {}
            item.kind = "blank" if source.get("blank_junk_flag") == "blank" else "junk"
            item.junk_subtype = source.get("junk_subtype")
            item.dos_from = item.dos_to = ""
        elif item.page_id in duplicates:
            item.kind, item.duplicate_of, item.text = "duplicate", duplicates[item.page_id], ""
            item.dos_from = item.dos_to = ""
    logger.info("duplicate check chart=%s (after continuity): %d page(s) compared, %d duplicate(s), llm %s",
                chart_name, len(outcomes), len(duplicates), llm_summary)
    return {"compared": len(outcomes), "duplicates": {str(k): v for k, v in duplicates.items()},
            "junk_copies": {str(k): v for k, v in follows_junk.items()},
            "copies": sum(1 for r in records.values() if r["record"].get("label", "").startswith("Copy of")),
            "conflicts": sum(1 for r in records.values() if r["record"].get("review")),
            "llm": llm_summary,
            # Step 8: every pair's band, deciding rule and score (no text), to tune 0.95 / 0.99 from ground truth.
            "pairs": found.log}
