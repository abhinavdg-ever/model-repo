"""Duplicates after continuity, encounter against encounter (2026-12-06, user; Imaging Pipeline Overview
stage 10; replaces the page-by-page check of 2026-12-05).

``DUPLICATE_CHECK_AT=continuity`` (the default): continuity groups the documents first, then this check
compares them. Only Main pages take part (a blank or junk page is never a duplicate nor an original).
Pages are compared on one engine (Doc Intel, else Docling, else Tesseract: the first engine both pages
have), body text only (``dup_rules.body_text``: header / footer lines out), with dup_rules' hard blocks
(a differing date or number, different signatures, a short signed page, images that do not match on a
form / handwritten page, Progress Notes whose documents' Final DOS differ) -- not its length block:

* Limits first: more than ``min_words`` (100) body words (a standalone page; an encounter in total), and
  the shorter at least ``length_min`` (90%) of the longer; for matches and containment alike.
* A standalone page (a document of one Main page) vs the standalone pages within ``vicinity`` (5) Main
  pages either side. Match: exact, or ``match_min`` (98%+) with no hard block; the earlier page is the
  original. Containment: 98%+ of the shorter page's words in the longer, in order, and every date and
  number of the shorter on the longer; the LONGER page is the original, whichever comes first.
* An encounter (a document of 2+ Main pages) vs every earlier encounter with the same Final DOS. Match:
  the same number of Main pages, page k matching page k; the earlier is the original. Containment: every
  page of the shorter encounter matches, or is contained in, a page of the longer, in the same order;
  the longer is the original. Some pages only: review "partial copy of document N".
* One-to-one only: the matches are a graph; a unit matching 2+ others, or a group of 3+, is no
  duplicate (review "repeated content, N pages").
* "Copy of N": an exact page match a hard block stopped (it stays Main).
* Confidence: a standalone page max(0.30, 1 - 10 x (1 - match)); an encounter, its weakest page pair.

Thresholds: ``blank_junk_context_canon.json`` -> ``duplicate_after_continuity``. Verdicts are
blank_junk_classification rows with ``pass_no`` 3 (``PASS_NO``); continuity deletes the chart's pass-3
rows before it starts. A duplicate joins its original's document. ``DUPLICATE_CHECK_AT=blank_junk``
keeps the old place (dup_rules.find in the blank / junk passes; this module does nothing).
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

from modules.ocr.same_engine import ORDER as ENGINES  # noqa: E402 - the one same-engine rule
SETTINGS = {"match_min": 0.98, "contain_min": 0.98, "vicinity": 5, "min_words": 100, "length_min": 0.90}
MATCH, CONTAINMENT = "match", "containment"
ENCOUNTER_MATCH, ENCOUNTER_CONTAINMENT = "encounter match", "encounter containment"
REPEATED = "repeated content"
PARTIAL = "partial copy of document"


def settings(overrides: Optional[dict[str, Any]] = None) -> dict[str, float]:
    out = dict(SETTINGS)
    for key, value in (overrides or {}).items():
        if key in out and isinstance(value, (int, float)) and not isinstance(value, bool):
            out[key] = value
    return out


@dataclass
class UnitPage:
    """One Main page. ``position``: its index among the chart's Main pages; ``document``: continuity's
    document; ``texts``: {engine: text}; ``dos``: the document's Final DOS; ``page_type``: its family."""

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


@dataclass
class PairResult:
    engine: str
    words: tuple[int, int]
    exact: bool = False
    similarity: float = 0.0
    block: str = ""
    match: bool = False
    contained_in: Optional[int] = None  # the page id of the longer page, when one holds the other
    containment: float = 0.0
    copy: bool = False
    limit: str = ""  # why the pair was not compared (min_words / length)

    @property
    def strength(self) -> float:
        return 1.0 if self.exact else (self.similarity if self.match else self.containment)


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
    """Pair comparisons on one engine per pair, bodies cached."""

    def __init__(self, pages: Sequence[UnitPage], all_texts: dict[str, Sequence[str]], cfg: dict[str, float],
                 dup_cfg: dict[str, float], image_match: Optional[Callable[[Any, Any], bool]] = None,
                 extra_block: Optional[Callable[[int, int], str]] = None) -> None:
        from modules.blank_junk import dup_rules

        self.r = dup_rules
        self.cfg, self.dup_cfg = cfg, dup_cfg
        self.by_id = {p.page_id: p for p in pages}
        self.repeated = {e: dup_rules.repeated_band_lines(list(all_texts.get(e) or []), dup_cfg) for e in ENGINES}
        self.image_match = image_match or (lambda a, b: dup_rules.images_match(a, b, float(dup_cfg["image_min_match"])))
        self.extra_block = extra_block
        self._bodies: dict[tuple[int, str], Any] = {}
        self._pairs: dict[tuple[int, int], Optional[PairResult]] = {}

    def body(self, pid: int, engine: str) -> Any:
        key = (pid, engine)
        if key not in self._bodies:
            text = self.by_id[pid].texts.get(engine) or ""
            self._bodies[key] = self.r.body(self.r.body_text(text, self.repeated[engine], self.dup_cfg))
        return self._bodies[key]

    def words(self, pid: int) -> int:
        """Body words on the page's best engine (for an encounter's total)."""
        page = self.by_id[pid]
        engine = next((e for e in ENGINES if (page.texts.get(e) or "").strip()), None)
        return self.body(pid, engine).count if engine else 0

    def _block(self, a: UnitPage, b: UnitPage, ba: Any, bb: Any, *, numbers: bool) -> str:
        r, short = self.r, int(self.dup_cfg["short_words"])
        if numbers and any(r.is_date_or_number(w) for w in ba.words ^ bb.words):
            return r.BLOCK_NUMBERS
        if a.signed != b.signed or (a.signed and a.signature != b.signature):
            return r.BLOCK_SIGNATURE
        if (a.signed and ba.count < short) or (b.signed and bb.count < short):
            return r.BLOCK_SHORT_SIGNED
        if self.extra_block is not None:
            found = self.extra_block(a.page_id, b.page_id)
            if found:
                return found
        if (min(ba.count, bb.count) < short or a.needs_image or b.needs_image) and not self.image_match(a.image, b.image):
            return r.BLOCK_IMAGE
        return ""

    def pair(self, x: int, y: int, *, check_limits: bool = True) -> Optional[PairResult]:
        """Compare two pages (``x`` the earlier). None when they share no engine."""
        key = (x, y)
        if key in self._pairs:
            return self._pairs[key]
        a, b = self.by_id[x], self.by_id[y]
        engine = shared_engine(a, b)
        if engine is None:
            self._pairs[key] = None
            return None
        ba, bb = self.body(x, engine), self.body(y, engine)
        out = PairResult(engine=engine, words=(ba.count, bb.count))
        small, big = sorted((ba.count, bb.count))
        if check_limits and small <= int(self.cfg["min_words"]):
            out.limit = "min_words"
        elif check_limits and (big == 0 or small / big < float(self.cfg["length_min"])):
            out.limit = "length"
        if not out.limit:
            out.exact = ba.exact_key == bb.exact_key and bool(ba.exact_key)
            out.similarity = 1.0 if out.exact else self.r.score(ba, bb)
            if out.exact or out.similarity >= float(self.cfg["match_min"]):
                out.block = self._block(a, b, ba, bb, numbers=True)
                out.match = not out.block
                out.copy = out.exact and bool(out.block)
            if not out.match:
                (short_id, sb), (long_id, lb) = sorted(((x, ba), (y, bb)), key=lambda t: (t[1].count, t[0] == y))
                if sb.count < lb.count or sb.tokens != lb.tokens:
                    share = in_order_share(sb.tokens, lb.tokens)
                    numbers_kept = all(w in lb.words for w in sb.words if self.r.is_date_or_number(w))
                    if share >= float(self.cfg["contain_min"]) and numbers_kept:
                        block = self._block(a, b, ba, bb, numbers=False)
                        if not block:
                            out.contained_in, out.containment = long_id, round(share, 4)
                        elif not out.block:
                            out.block = block
        self._pairs[key] = out
        return out


@dataclass
class Unit:
    document: Any
    pages: list[int]
    dos: frozenset[str] = frozenset()

    @property
    def standalone(self) -> bool:
        return len(self.pages) == 1


@dataclass
class Edge:
    original: Any  # document
    duplicate: Any  # document
    pairs: list[tuple[int, int, float]]  # (duplicate page, original page, strength)
    rule: str


def _encounter_edge(c: Comparer, a: Unit, b: Unit, total: dict[Any, int], cfg: dict[str, float]) -> tuple[Optional[Edge], bool]:
    """Encounter ``b`` (later) against ``a`` (earlier): (an edge, a partial copy)."""
    small, big = sorted((total[a.document], total[b.document]))
    if small <= int(cfg["min_words"]) or big == 0 or small / big < float(cfg["length_min"]):
        return None, False
    if not a.dos or a.dos != b.dos:
        return None, False
    if len(a.pages) == len(b.pages):
        found = [c.pair(x, y, check_limits=False) for x, y in zip(a.pages, b.pages)]
        if all(f is not None and f.match for f in found):
            return Edge(a.document, b.document, [(y, x, f.strength) for x, y, f in zip(a.pages, b.pages, found)],  # type: ignore[union-attr]
                        ENCOUNTER_MATCH), False
    longer, shorter = (a, b) if (len(a.pages), total[a.document]) >= (len(b.pages), total[b.document]) else (b, a)
    mapped: list[tuple[int, int, float]] = []
    start = 0
    for page in shorter.pages:
        for k in range(start, len(longer.pages)):
            other = longer.pages[k]
            x, y = (other, page) if c.by_id[other].position < c.by_id[page].position else (page, other)
            f = c.pair(x, y, check_limits=False)
            if f is not None and (f.match or f.contained_in == other):
                mapped.append((page, other, f.strength))
                start = k + 1
                break
    if mapped and len(mapped) == len(shorter.pages):
        return Edge(longer.document, shorter.document, mapped, ENCOUNTER_CONTAINMENT), False
    return None, bool(mapped)


def find_units(pages: Sequence[UnitPage], all_texts: dict[str, Sequence[str]], *,
               cfg: Optional[dict[str, float]] = None, dup_cfg: Optional[dict[str, float]] = None,
               image_match: Optional[Callable[[Any, Any], bool]] = None,
               extra_block: Optional[Callable[[int, int], str]] = None) -> dict[int, Any]:
    """Every Main page's ``dup_rules.Outcome`` (label duplicate / copy, original, rule, score, review).
    ``pages``: the Main pages in chart order."""
    from modules.blank_junk import dup_rules

    cfg = cfg or settings()
    dup_cfg = dup_cfg or dup_rules.settings()
    c = Comparer(pages, all_texts, cfg, dup_cfg, image_match, extra_block)
    outcomes = {p.page_id: dup_rules.Outcome(p.page_id) for p in pages}
    units: dict[Any, Unit] = {}
    for p in pages:
        units.setdefault(p.document, Unit(p.document, [], p.dos)).pages.append(p.page_id)
    order = list(units)
    total = {d: sum(c.words(pid) for pid in u.pages) for d, u in units.items()}
    edges: list[Edge] = []
    partial: dict[Any, Any] = {}

    standalone = [u for u in units.values() if u.standalone]
    for i, u in enumerate(standalone):
        y = u.pages[0]
        for v in standalone[:i]:
            x = v.pages[0]
            if c.by_id[y].position - c.by_id[x].position > int(cfg["vicinity"]):
                continue
            f = c.pair(x, y)
            if f is None:
                continue
            out = outcomes[y]
            out.compared.append({"page_id": x, "similarity": round(max(f.similarity, f.containment), 4),
                                 "exact": f.exact, "blocked_by": f.block or f.limit})
            if f.match:
                edges.append(Edge(v.document, u.document, [(y, x, f.strength)], MATCH))
            elif f.contained_in is not None:
                longer, shorter = (v, u) if f.contained_in == x else (u, v)
                dup_page, orig_page = shorter.pages[0], longer.pages[0]
                edges.append(Edge(longer.document, shorter.document, [(dup_page, orig_page, f.strength)], CONTAINMENT))
            elif f.copy and not out.label:
                out.label, out.original, out.score, out.blocked_by = "copy", x, 1.0, f.block
    encounters = [units[d] for d in order if not units[d].standalone]
    for i, u in enumerate(encounters):
        for v in encounters[:i]:
            edge, is_partial = _encounter_edge(c, v, u, total, cfg)
            if edge is not None:
                edges.append(edge)
            elif is_partial:
                partial.setdefault(u.document, v.document)

    # One-to-one: a component of exactly two units joined by one edge.
    parent = {d: d for d in units}

    def root(d: Any) -> Any:
        while parent[d] != d:
            parent[d] = parent[parent[d]]
            d = parent[d]
        return d

    for e in edges:
        parent[root(e.original)] = root(e.duplicate)
    members: dict[Any, list[Any]] = {}
    for d in units:
        members.setdefault(root(d), []).append(d)
    edge_count: dict[Any, int] = {}
    for e in edges:
        edge_count[root(e.original)] = edge_count.get(root(e.original), 0) + 1
    for e in edges:
        group = root(e.original)
        if len(members[group]) == 2 and edge_count[group] == 1:
            for dup_page, orig_page, strength in e.pairs:
                out = outcomes[dup_page]
                out.label, out.original, out.rule, out.blocked_by = "duplicate", orig_page, e.rule, ""
                out.score = min(strength for _d, _o, strength in e.pairs) if e.rule.startswith("encounter") else strength
                out.distance = abs(c.by_id[dup_page].position - c.by_id[orig_page].position)
    for group, docs in members.items():
        if len(docs) > 2 or edge_count.get(group, 0) > 1:
            n = sum(len(units[d].pages) for d in docs)
            for d in docs:
                for pid in units[d].pages:
                    outcomes[pid].review = f"{REPEATED}, {n} pages"
    for d, other in partial.items():
        for pid in units[d].pages:
            if not outcomes[pid].label and not outcomes[pid].review:
                outcomes[pid].review = f"{PARTIAL} {other}"
    for out in outcomes.values():
        if out.compared:
            out.compared.sort(key=lambda item: -item["similarity"])
            out.closest = dict(out.compared[0])
    return outcomes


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
    ``short_words`` body words also needs its image to match (as any duplicate)."""
    from modules.blank_junk import dup_rules

    junk = [pid for pid in order if str((bj.get(pid) or {}).get("blank_junk_flag") or "") in ("junk", "blank")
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
        for original in junk:
            if position[original] >= position[pid]:
                break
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


def run(chart_id: int, chart_name: str, pages: list[dict[str, Any]], inputs: list[Any],
        rows: list[dict[str, Any]], bj: dict[int, dict[str, Any]], *,
        families: Sequence[str] = ("Progress Note",)) -> dict[str, Any]:
    """Compare the Main pages (find_units), write their pass-3 verdicts, and mark the duplicates in ``inputs``
    (kind ``duplicate``, no text). Returns {"duplicates": {page_id: original}, "records": ...}."""
    from common.config import page_image_path
    from common.db import (
        connect, get_ocr_texts, list_manifest_members, mark_blank_junk_final, non_printed_page_ids,
        set_blank_junk_llm, upsert_blank_junk,
    )
    from apps.worker.stages._support import unwrap_ocr_content
    from modules import confidence as conf
    from modules.blank_junk import stage as bj_stage
    from modules.continuity.signature import signed_page_names

    dup_rules = bj_stage.dup_rules
    method = bj_stage.method
    with connect() as conn:
        final1 = get_ocr_texts(conn, chart_id, "docling")
        final2 = get_ocr_texts(conn, chart_id, "azuredocintel")
        prelim = get_ocr_texts(conn, chart_id, "tesseract")
        needs_image = set(non_printed_page_ids(conn, chart_id))
        manifest_rows = list_manifest_members(conn, chart_id=chart_id)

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
    page_by_id = {page["id"]: page for page in pages}
    by_input = {item.page_id: (item, row) for item, row in zip(inputs, rows)}
    texts = {page["id"]: texts_of(page["id"]) for page in pages}
    main_pages = []
    for page in pages:
        item, row = by_input.get(page["id"], (None, {}))
        if item is None or item.kind != "main" or row.get("document_seq") is None:
            continue
        main_pages.append(UnitPage(
            page_id=page["id"], position=len(main_pages), document=row["document_seq"], texts=texts[page["id"]],
            signed=page["id"] in signed, signature=bj_stage._signature_key(details.get(page["page_name"])),
            needs_image=page["id"] in needs_image, image=page_image_path(chart_name, page["page_name"]),
            dos=_dates(row), page_type=item.page_type or ""))
    canon_raw = method.canon().raw
    outcomes = find_units(main_pages, {e: [t[e] for t in texts.values()] for e in ENGINES},
                          cfg=settings(canon_raw.get("duplicate_after_continuity")),
                          dup_cfg=dup_rules.settings(canon_raw.get("duplicate_logic")),
                          extra_block=dos_block(inputs, rows, families))

    dup_cfg = dup_rules.settings(canon_raw.get("duplicate_logic"))
    follows_junk = junk_copies([p["id"] for p in pages], {u.page_id for u in main_pages}, bj, texts, dup_cfg,
                               images={p["id"]: page_image_path(chart_name, p["page_name"]) for p in pages})

    duplicates: dict[int, int] = {}
    records: dict[str, dict[str, Any]] = {}
    # 2026-12-10 (user: "even extracted shows No while I can see blank"): a page the LLM made Main
    # keeps the blank / junk stage's own verdict on its pass-3 row and the LLM's answer beside it
    # (llm_*), as on pass 2 -- the row was written "not_blank_junk" with no LLM answer, so Extracted,
    # Extracted (LLM) and Final all read No.
    keep_llm: dict[int, dict[str, Any]] = {}
    with connect() as conn:
        for page_id, out in outcomes.items():
            page = page_by_id[page_id]
            final = bj.get(page_id) or {}
            record = bj_stage.duplicate_record(out, page_by_id)
            record["checked"] = FOUND_AFTER
            similarity = (out.closest or {}).get("similarity")
            own_flag = str(final.get("raw_blank_junk_flag") or "") or "not_blank_junk"
            if own_flag == "duplicate":
                own_flag = "not_blank_junk"
            flag, original, reason = own_flag, None, str(final.get("reason") or "")
            confidence = final.get("raw_confidence", final.get("confidence"))
            subtype = final.get("raw_junk_subtype") if own_flag == "junk" else None
            if final.get("llm_method") == "llm" and final.get("llm_blank_junk_flag"):
                keep_llm[page_id] = final
            if page_id in follows_junk:
                source = bj.get(follows_junk[page_id]) or {}
                flag, original = str(source.get("blank_junk_flag")), follows_junk[page_id]
                subtype, confidence = source.get("junk_subtype"), source.get("confidence")
                reason = (f"duplicate_of_page_id:{original} (100% text match of a {flag} page: "
                          f"{flag} as its original; {FOUND_AFTER})")
            elif out.is_duplicate and out.original is not None:
                flag, original = "duplicate", out.original
                reason = (f"duplicate_of_page_id:{out.original} ({out.rule}, score={out.score:.4f}, "
                          f"{out.distance} Main pages apart; {FOUND_AFTER})")
                confidence = conf.duplicate_match(out.score)
                duplicates[page_id] = out.original
            elif out.label == "copy" and out.original is not None:
                original = out.original
                note = (f"{bj_stage.SAME_CONTENT_MARK}{out.original} (Copy of: 100% text match, "
                        f"blocked by {out.blocked_by}; {FOUND_AFTER})")
                reason = f"{reason}; {note}" if reason else note
            elif out.review:
                note = f"{bj_stage.REVIEW_MARK}{out.review} ({FOUND_AFTER})"
                reason = f"{reason}; {note}" if reason else note
            upsert_blank_junk(
                conn, chart_id=chart_id, page_id=page_id, pass_no=PASS_NO, blank_junk_flag=flag,
                ocr_source=_ocr_source(page_id, final2, final1, prelim), junk_subtype=subtype,
                duplicate_of_page_id=original, confidence=confidence, reason=reason or None,
                duplicate_confidence=similarity,
            )
            records[page["page_name"]] = {"record": record, "closest": out.closest and {
                **out.closest, "page_name": (page_by_id.get(out.closest["page_id"]) or {}).get("page_name")},
                "flag": flag, "reason": reason, "confidence": confidence}
        mark_blank_junk_final(conn, chart_id)
        for page_id, final in keep_llm.items():
            if page_id in duplicates or page_id in follows_junk:
                continue
            set_blank_junk_llm(conn, chart_id=chart_id, page_id=page_id,
                               blank_junk_flag=str(final["llm_blank_junk_flag"]),
                               junk_subtype=final.get("llm_junk_subtype"),
                               confidence=None if final.get("llm_confidence") in (None, "")
                               else float(final["llm_confidence"]))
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
    logger.info("duplicate check chart=%s (after continuity): %d page(s) compared, %d duplicate(s)",
                chart_name, len(outcomes), len(duplicates))
    return {"compared": len(outcomes), "duplicates": {str(k): v for k, v in duplicates.items()},
            "junk_copies": {str(k): v for k, v in follows_junk.items()},
            "copies": sum(1 for r in records.values() if r["record"].get("label", "").startswith("Copy of")),
            "conflicts": sum(1 for r in records.values() if r["record"].get("review"))}
