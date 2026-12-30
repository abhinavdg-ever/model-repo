"""Where one document ends and the next begins.

**Gaps, not pages.** Every gap between two consecutive pages gets a *break score*, a plain
sum of points (``continuity_canon.json`` ``points``: 1 weak, 2 moderate, 3 strong, 5
decisive; + toward a break, - toward joined), from three kinds of evidence:

* **ending** — the earlier page alone (signed in its closing lines, "page N of N", where
  its text stops, "continued");
* **opening** — the later page alone (a title, where its text begins);
* **pair** — the two compared (dates, page numbers running on, page type, sections in
  order, visit number, the same header / footer line, wording across the gap, junk runs).

A page's Break After and the next page's Break Before are that one number. ``score > 0``
breaks, ``< 0`` joins, ``0`` joins and is flagged. A 5-point (decisive) signal settles the
gap unless another 5 opposes it; then a different date wins, at medium confidence, flagged.

**Blank pages, single junk pages and duplicates are transparent**: the gap is scored between
the pages either side (a blank adds +1). A run of two or more junk pages is scored like
content and broken off at both ends, so it becomes its own segment (``Junk J1``).

**The final pass** then looks at whole documents: it splits a document holding two dates
read from a label, and merges neighbours across a *weak* break (same date, an orphan page,
same type with no title, "continued", two junk segments of one kind).

Every page ends up with a tag from its two scores — New / Continue / Last / Standalone —
and every page of a document takes its first page's page type, date of service and
encounter type as Final values (``document_finals``).
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass, field, replace
from typing import Any, Optional, Sequence

from modules import confidence as conf
from modules.canon_store import CANON_DIR, CanonFile

from . import running_header
from .signals import (
    Corpus,
    Semantic,
    clip,
    cut_mid_sentence,
    fill_value,
    fit_corpus,
    furniture,
    head_block,
    normalized_line,
    repeated_line,
    says_continued,
    continued_names,
    names_a_section,
    section_forward,
    section_ranks,
    start_value,
    starts_mid_thought,
    tail_block,
    visit_numbers,
)

# Every signal the engine can produce; the canon's points may name only these.
SIGNALS = (
    "different_dos", "same_dos", "pagination_follows", "signed_in_tail", "signed_anywhere",
    "last_numbered_page", "has_title", "page_type_change", "junk_run", "says_continued",
    "sections_forward", "same_visit_number", "page_fill", "text_start", "same_header_line",
    "wording_char", "same_junk_kind", "blank_between", "same_footer_line", "wording_word",
    "cut_mid_sentence", "starts_mid_thought", "same_page_type", "visit_heading",
)
DECISIVE = frozenset({"different_dos", "same_dos", "pagination_follows", "junk_run"})
# Every decided_by continuity writes (page_continuity_results' CHECK must allow each); the
# last two are the ML mode's (ml/model.py MODEL, ml/viterbi.py VISUAL).
DECIDED_BY = (
    "chart_start", "decisive", "decisive_conflict", "sum", "tie",
    "conflict_a", "conflict_b", "final_pass", "attached",
    "model", "visual_continues",
)


# --- inputs ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Line:
    """One line of page text, lower-cased, with its vertical extent as a fraction of the
    page height when the OCR gave one. ``raw`` keeps the line as read (case kept): only
    starts_mid_thought needs the case, which the lower-cased text has lost."""

    text: str
    top: Optional[float] = None
    bottom: Optional[float] = None
    raw: str = ""


@dataclass
class PageInput:
    page_id: Any
    page_name: str = ""
    page_number: Optional[int] = None
    text: str = ""
    lines: list[Line] = field(default_factory=list)
    # Section headings: [{"text", "matched_canonical", "top"}] from the OCR JSON, plus the
    # extraction's accepted section headings ({"text"}).
    section_headers: list[dict[str, Any]] = field(default_factory=list)
    page_type: str = ""  # the family (L1) the pages are compared on
    page_subtype: str = ""
    # Every name of the page, most specific first (axes.names_of): the full type path.
    names: tuple[str, ...] = ()
    page_confidence: Optional[float] = None
    # 2026-12-30: the L1s of the page model's top 5 paths (page_classification.axes leaf.model_top), best first.
    top5_l1: tuple[str, ...] = ()
    title_hit: bool = False
    dos_from: str = ""
    dos_to: str = ""
    # Points a date found this way is worth (dos_trust): 5 label, 3 edge keyword, 2 keyless.
    dos_trust: Optional[int] = None
    signed: bool = False  # signed anywhere on the page
    signed_in_tail: bool = False  # a signature in the page's closing lines
    printed: Optional[tuple[int, int]] = None  # printed "page N of M"
    # Visit / encounter / FIN / CSN / account numbers (the extraction's encounter-type IDs).
    visit_ids: frozenset[str] = frozenset()
    # main | junk | blank | duplicate
    kind: str = "main"
    junk_subtype: str = ""
    junk_confidence: Optional[float] = None
    duplicate_of: Any = None
    # A Visual page (page-tag document_type visual, few words; blank_junk.method.is_visual).
    visual: bool = False
    # 2026-11-29 (user): a junk page continuity made Main because it carries the page before it on
    # (same date of service and visit number / header line): it always joins that page.
    joins_previous: bool = False
    # Why it joins, when not the carried-on rule (2026-12-05: a short page continuity rejoined).
    joins_why: str = ""
    # 2026-12-06 (user; Overview stage 5, the same-engine rule): the page as each OCR engine read
    # it, {engine: (text, lines, section_headers)}, and the engine text / lines / headers above
    # came from. Two pages are compared on the first engine both read (pair_view).
    by_engine: dict[str, tuple[str, list[Line], list[dict[str, Any]]]] = field(default_factory=dict)
    engine: str = ""

    @property
    def located(self) -> bool:
        return any(line.top is not None for line in self.lines)

    @property
    def dos(self) -> tuple[str, str]:
        return (self.dos_from, self.dos_to or self.dos_from) if self.dos_from else ("", "")


def pair_view(a: PageInput, b: PageInput) -> tuple[PageInput, PageInput]:
    """The two pages on ONE OCR engine, the first both read (Doc Intel, Docling, Tesseract;
    modules/ocr/same_engine.py): their text, lines and section headers from it. Unchanged when
    they share no engine or both already read from it."""
    from modules.ocr import same_engine

    if not a.by_engine or not b.by_engine:  # blank / duplicate pages: as they are
        return a, b
    engine = same_engine.shared((a.by_engine, b.by_engine), has=lambda e, v: bool(v and str(v[0]).strip()))
    if engine is None:
        return a, b

    def on(page: PageInput) -> PageInput:
        if page.engine == engine:
            return page
        text, lines, headers = page.by_engine[engine]
        return replace(page, text=text, lines=list(lines) or text_lines(text), section_headers=list(headers),
                       engine=engine)

    return on(a), on(b)


# --- settings -------------------------------------------------------------------------


@dataclass(frozen=True)
class Rules:
    pagination: tuple[re.Pattern, ...]
    max_total: int
    head_top: float
    foot_bottom: float
    head_lines: int
    foot_lines: int
    text_band_fraction: float
    points: dict[str, dict[str, Any]]
    dos_trust: dict[str, int]
    junk_decisive_at: float
    fill: dict[str, float]
    text_proxy_lines: int
    text_proxy_chars: int
    start: dict[str, float]
    start_apply: bool
    semantic: Semantic
    section_rank: dict[str, int]
    section_steps: int
    default_dos_types: frozenset[str]
    high_at: float
    medium_at: float
    curve_a: float
    curve_b: float
    review_below: float
    conflict_at: float
    conflict_apply: bool
    weak_score: float
    max_passes: int
    final_rules: dict[str, bool]
    progress_note_families: tuple[str, ...]
    review_long_run: int
    # A heading that opens a visit ("Chief Complaint") in the page's top band (2026-10-23).
    visit_headings: tuple[re.Pattern[str], ...]
    visit_heading_top: float
    # A page of these types never shares a document with a page of other types (2026-10-23).
    demographics_types: frozenset[str]
    visit_heading_breaks: bool
    visual_joins: bool
    # 2026-11-01 (user): a signed page ends its document (whatever a sticky header, the
    # date or the printed page numbers say); pages of these families stand apart from
    # pages of any other family (a summary pulls unrelated things together).
    signature_breaks: bool = True
    # 2026-11-01 (user): "<Section> (continued)" at the top of a page whose section the
    # page before names joins the two, over any break but a signed page.
    section_continued: bool = True
    section_continued_top: float = 0.25
    standalone_families: frozenset[str] = frozenset()
    # 2026-11-06 (user): a Consent and Authorization page (its family, or a consent section
    # header) never shares a document with a Progress Note page -- over a "(continued)" banner.
    consent_families: frozenset[str] = frozenset()
    consent_headers: frozenset[str] = frozenset()
    consent_apart_from: frozenset[str] = frozenset()
    # Documents split into Note / Additional by their note-end page (pn_sections): Progress Note,
    # and Operative Note since 2026-12-07 (user).
    note_section_families: tuple[str, ...] = ("Progress Note", "Operative Note")

    def pts(self, name: str) -> float:
        return float(self.points[name]["points"])


def _build(data: dict[str, Any]) -> Rules:
    pag, bands = data["pagination"], data["bands"]
    points = {k: v for k, v in (data.get("points") or {}).items() if isinstance(v, dict)}
    unknown = sorted(set(points) - set(SIGNALS))
    if unknown:
        raise ValueError(f"continuity_canon.json points name signals the engine does not produce: {unknown}")
    missing = sorted(set(SIGNALS) - set(points))
    if missing:
        raise ValueError(f"continuity_canon.json points are missing: {missing}")
    sem = data.get("semantic") or {}
    char, word = sem.get("char") or {}, sem.get("word") or {}
    order = data.get("section_order") or {}
    steps = [step for step in order.get("steps") or [] if isinstance(step, list) and len(step) == 2]
    fill = data.get("page_fill") or {}
    start = data.get("text_start") or {}
    decision = data.get("decision") or {}
    conflict = data.get("conflict_rules") or {}
    final = data.get("final_pass") or {}
    return Rules(
        pagination=tuple(re.compile(p, re.IGNORECASE) for p in [*pag["patterns"], pag["bare_pattern"]]),
        max_total=int(pag["max_total"]),
        head_top=float(bands["head_top"]),
        foot_bottom=float(bands["foot_bottom"]),
        head_lines=int(bands["head_lines"]),
        foot_lines=int(bands["foot_lines"]),
        text_band_fraction=float(bands["text_band_fraction"]),
        points=points,
        dos_trust={k: int(v) for k, v in (data.get("dos_trust") or {}).items() if k != "comment"},
        junk_decisive_at=float((data.get("junk_run") or {}).get("decisive_at", 4.5)),
        fill={k: float(fill[k]) for k in ("full_at", "taper_at", "band_high", "band_low", "empty_at")},
        text_proxy_lines=int(fill.get("text_proxy_lines", 28)),
        text_proxy_chars=int(fill.get("text_proxy_chars", 1800)),
        start={k: float(start[k]) for k in ("straight_at", "near_at", "air_at")},
        start_apply=bool(start.get("apply", False)),
        semantic=Semantic(
            furniture_min_chars=int(sem.get("furniture_min_chars", 12)),
            tail_nth_word=int(sem.get("tail_nth_word", 20)),
            char_ngram=tuple(char.get("ngram", (3, 5))),
            word_ngram=tuple(word.get("ngram", (1, 2))),
            min_df=int(char.get("min_df", 2)),
            char_divisor=float(char.get("norm_divisor", 0.25)),
            word_divisor=float(word.get("norm_divisor", 0.15)),
        ),
        section_rank={name.casefold(): i for i, (_key, names) in enumerate(steps) for name in names},
        section_steps=len(steps),
        default_dos_types=frozenset(
            t.casefold() for t in (data.get("default_final_dos") or {}).get("page_types") or ()
        ),
        high_at=float(decision.get("high_at", 5)),
        medium_at=float(decision.get("medium_at", 2)),
        curve_a=float(decision.get("a", 2.0)),
        curve_b=float(decision.get("b", 0.0)),
        review_below=float(decision.get("review_below", 0.5)),
        conflict_at=float(conflict.get("at", 4)),
        conflict_apply=bool(conflict.get("apply", False)),
        weak_score=float(final.get("weak_score", 2)),
        max_passes=int(final.get("max_passes", 3)),
        final_rules={k: bool(v) for k, v in (final.get("rules") or {}).items()},
        progress_note_families=tuple(final.get("progress_note_families") or ("Progress Note",)),
        note_section_families=tuple(final.get("note_section_families") or ("Progress Note", "Operative Note")),
        review_long_run=int((data.get("review_triggers") or {}).get("long_run_without_pagination", 25)),
        visit_headings=tuple(
            # At the start of a line; a heading of two or more words also at its end, where a
            # two-column page's OCR puts it after the left column's words on the same line.
            re.compile(
                rf"^\W*{re.escape(term)}\b"
                + (rf"|\b{re.escape(term)}\W*$" if len(term.split()) > 1 else ""),
                re.IGNORECASE,
            )
            for term in (data.get("visit_headings") or {}).get("terms") or ()
        ),
        visit_heading_top=float((data.get("visit_headings") or {}).get("top_fraction", 0.33)),
        visit_heading_breaks=bool((data.get("visit_headings") or {}).get("decisive", True)),
        visual_joins=bool((data.get("visual_join") or {}).get("enabled", True)),
        demographics_types=frozenset(
            t.casefold() for t in (data.get("demographics_break") or {}).get("page_types") or ()
        ),
        signature_breaks=bool((data.get("signature_break") or {}).get("enabled", True)),
        section_continued=bool((data.get("section_continued") or {}).get("enabled", True)),
        section_continued_top=float((data.get("section_continued") or {}).get("top", 0.25)),
        standalone_families=frozenset(
            t.casefold() for t in (data.get("standalone_families") or {}).get("families") or ()
        ),
        **_consent_rules(data.get("consent_break") or {}),
    )


def _consent_rules(cfg: dict[str, Any]) -> dict[str, frozenset[str]]:
    if not cfg.get("enabled", True):
        return {"consent_families": frozenset(), "consent_headers": frozenset(), "consent_apart_from": frozenset()}
    return {
        "consent_families": frozenset(t.casefold() for t in cfg.get("page_families") or ()),
        "consent_headers": frozenset(t.casefold() for t in cfg.get("section_headers") or ()),
        "consent_apart_from": frozenset(t.casefold() for t in cfg.get("apart_from") or ()),
    }


_RULES: CanonFile[Rules] = CanonFile(CANON_DIR / "continuity_canon.json", _build)


def load_rules() -> Rules:
    return _RULES.get()


def trust_points(tier: Optional[str], rules: Optional[Rules] = None) -> int:
    """Points a date found by this DOS tier is worth (canon ``dos_trust``)."""
    table = (rules or load_rules()).dos_trust
    return int(table.get((tier or "").strip().casefold(), table.get("default", 3)))


# --- lines, bands, page numbers -------------------------------------------------------


def normalize(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip().lower()


def text_lines(text: str) -> list[Line]:
    return [Line(normalize(line), raw=line.strip()) for line in (text or "").splitlines() if line.strip()]


def head(page: PageInput, rules: Rules) -> list[str]:
    if page.located:
        return [l.text for l in page.lines if l.top is not None and l.top < rules.head_top]
    return [l.text for l in page.lines[: rules.head_lines]]


def foot(page: PageInput, rules: Rules) -> list[str]:
    if page.located:
        return [l.text for l in page.lines if l.bottom is not None and l.bottom > rules.foot_bottom]
    return [l.text for l in page.lines[-rules.foot_lines :]] if page.lines else []


def same_encounter(a: PageInput, b: PageInput, rules: Rules) -> dict[str, bool]:
    """Two pages of one encounter by the pair evidence (as the gap score reads it): the same visit
    / encounter number, the same running header line (not another visit on the same template)."""
    visit = bool((a.visit_ids | visit_numbers(a.text)) & (b.visit_ids | visit_numbers(b.text)))
    ids_a, ids_b = running_header.header_ids(head(a, rules)), running_header.header_ids(head(b, rules))
    other_visit = bool(ids_a and ids_b and not ids_a & ids_b)
    header = repeated_line(head(a, rules), head(b, rules), rules.semantic.furniture_min_chars) and not other_visit
    return {"visit": visit, "header": bool(header)}


def body(page: PageInput, rules: Rules) -> list[Line]:
    """Lines between the header and footer bands, top to bottom."""
    if page.located:
        rows = [
            l for l in page.lines
            if l.top is not None and l.top >= rules.head_top and l.top < rules.foot_bottom
        ]
        return sorted(rows, key=lambda l: (l.top, l.bottom))
    n = len(page.lines)
    return page.lines[min(rules.head_lines, n) : max(min(rules.head_lines, n), n - rules.foot_lines)]


def _pagination_band(page: PageInput, rules: Rules) -> str:
    if page.located:
        return "\n".join(head(page, rules) + foot(page, rules))
    lines = [l.text for l in page.lines]
    k = max(1, int(len(lines) * rules.text_band_fraction))
    return "\n".join(lines[:k] + lines[-k:])


def pagination(page: PageInput, rules: Rules) -> Optional[tuple[int, int]]:
    """(page, total) printed on the page: the extraction's, else read from the bands."""
    if page.printed:
        return page.printed
    band = _pagination_band(page, rules)
    for pattern in rules.pagination:
        for match in pattern.finditer(band):
            number, total = int(match.group(1)), int(match.group(2))
            if 1 <= number <= total <= rules.max_total:
                return number, total
    return None


def body_end(page: PageInput, rules: Rules) -> Optional[float]:
    """Where the page's text stops: the bottom of its last line starting above the footer
    band, as a share of the page height; None without line positions."""
    bottoms = [
        l.bottom for l in page.lines
        if l.top is not None and l.bottom is not None and l.top < rules.foot_bottom
    ]
    return max(bottoms) if bottoms else None


def same_type_probability(previous: PageInput, current: PageInput) -> Optional[float]:
    """How likely ``current`` is the previous page's type: the classifier's confidence when
    the types (L1) agree, one minus it when they differ; None without either."""
    if not previous.page_type or not current.page_type or current.page_confidence is None:
        return None
    confidence = float(current.page_confidence)
    return confidence if current.page_type == previous.page_type else 1.0 - confidence


# --- one gap --------------------------------------------------------------------------


@dataclass
class Gap:
    """The decision about the space between two scored pages (``before`` / ``after`` are
    indexes into the chart's pages)."""

    before: int
    after: int
    ending: dict[str, float] = field(default_factory=dict)
    opening: dict[str, float] = field(default_factory=dict)
    pair: dict[str, float] = field(default_factory=dict)
    # Computed but not allowed to move the score (text_start until measured, conflicts).
    recorded: dict[str, Any] = field(default_factory=dict)
    decisive: list[str] = field(default_factory=list)
    total: float = 0.0
    is_break: bool = False
    decided_by: str = "sum"
    level: str = "low"
    confidence: float = 0.0
    flags: list[str] = field(default_factory=list)
    final_pass: str = ""
    # What a signal found, in words (the visit heading's text), for continuity.json.
    evidence: dict[str, str] = field(default_factory=dict)

    @property
    def sections(self) -> tuple[float, float, float]:
        return (
            round(sum(self.ending.values()), 2),
            round(sum(self.opening.values()), 2),
            round(sum(self.pair.values()), 2),
        )

    @property
    def decisive_break(self) -> bool:
        return self.decided_by in ("decisive", "decisive_conflict") and self.is_break

    def parts(self) -> dict[str, float]:
        return {**self.ending, **self.opening, **self.pair}

    def summary(self) -> str:
        top = sorted(self.parts().items(), key=lambda kv: -abs(kv[1]))[:4]
        signals = ", ".join(f"{n} {v:+g}" for n, v in top) or "no signal"
        if "model" in self.evidence:  # the clue model decided (the hybrid): its top clues
            signals = self.evidence["model"] or "no signal"
        verdict = "break" if self.is_break else "joined"
        text = f"{self.total:+g} {verdict}, {self.level} ({signals})"
        if self.final_pass:
            text += f"; final pass: {self.final_pass}"
        return text

    def to_dict(self) -> dict[str, Any]:
        e, o, p = self.sections
        return {
            "score": self.total,
            "decision": "break" if self.is_break else "joined",
            "decided_by": self.decided_by,
            "confidence": self.confidence,
            "level": self.level,
            "ending": self.ending, "opening": self.opening, "pair": self.pair,
            "sub_scores": {"ending": e, "opening": o, "pair": p},
            "recorded": self.recorded,
            "flags": self.flags,
            "final_pass": self.final_pass or None,
            "evidence": self.evidence,
        }


@dataclass
class _Context:
    rules: Rules
    corpus: Corpus
    run_length: dict[int, int]
    run_confidence: dict[int, float]


def _run_value(index: int, ctx: _Context) -> tuple[float, bool]:
    """(points, decisive) for the edge of the junk run ``index`` belongs to."""
    spec = ctx.rules.points["junk_run"]
    length = ctx.run_length.get(index, 0)
    base = float(spec.get("points_three_or_more", 5)) if length >= 3 else float(spec["points"])
    value = round(base * ctx.run_confidence.get(index, 1.0), 2)
    return value, length >= 3 and value >= ctx.rules.junk_decisive_at


def score_gap(
    pages: Sequence[PageInput],
    a_index: int,
    b_index: int,
    *,
    open_dos: tuple[str, str],
    open_trust: Optional[int],
    blanks: int,
    ctx: _Context,
    a_opens: bool = False,
) -> Gap:
    rules = ctx.rules
    a, b = pair_view(pages[a_index], pages[b_index])
    gap = Gap(a_index, b_index)
    E, O, P = gap.ending, gap.opening, gap.pair
    pts = rules.pts
    proxy_fill = False

    a_body, b_body = body(a, rules), body(b, rules)
    a_body_text = [l.text for l in a_body]
    b_body_text = [l.text for l in b_body]
    pa, pb = pagination(a, rules), pagination(b, rules)

    # ending: the earlier page alone
    if a.signed_in_tail:
        E["signed_in_tail"] = pts("signed_in_tail")
    if a.signed:
        E["signed_anywhere"] = pts("signed_anywhere")
    if pa and pa[0] == pa[1]:
        E["last_numbered_page"] = pts("last_numbered_page")
    if says_continued((a_body_text or [l.text for l in a.lines])[-2:]):
        E["says_continued"] = pts("says_continued")
    end = body_end(a, rules)
    if end is not None:
        value = round(pts("page_fill") * fill_value(end, rules.fill), 2)
        if value:
            E["page_fill"] = value
    elif len(a.lines) >= rules.text_proxy_lines or len(a.text) >= rules.text_proxy_chars:
        # Without line positions only the join side is known (a full page).
        E["page_fill"] = -pts("page_fill")
        proxy_fill = True

    # opening: the later page alone
    if b.title_hit:
        O["has_title"] = pts("has_title")
    heading = visit_heading(b, rules)
    if heading:
        O["visit_heading"] = pts("visit_heading")
        gap.evidence["visit_heading"] = heading
    if b.located and b_body:
        head_bottoms = [l.bottom for l in b.lines if l.top is not None and l.top < rules.head_top and l.bottom]
        base = max(head_bottoms) if head_bottoms else 0.0
        start = round(pts("text_start") * start_value(max(0.0, (b_body[0].top or 0.0) - base), rules.start), 2)
        if rules.start_apply and start:
            O["text_start"] = start
        else:
            gap.recorded["text_start"] = start

    # pair: the two compared
    if b.kind == "main" and b.dos_from and open_dos[0]:
        trust = min(int(b.dos_trust or 3), int(open_trust or 3))
        if b.dos == open_dos:
            P["same_dos"] = -float(trust)
        else:
            P["different_dos"] = float(trust)
        if trust >= 5:
            gap.decisive.append("same_dos" if b.dos == open_dos else "different_dos")
    if pa and pb and pa[1] == pb[1] and pb[0] == pa[0] + 1:
        P["pagination_follows"] = pts("pagination_follows")
        gap.decisive.append("pagination_follows")
    same = same_type_probability(a, b)
    if same is not None:
        change = (1.0 - same) * float(b.page_confidence or 0.0)
        if change >= 0.05:
            P["page_type_change"] = round(pts("page_type_change") * change, 2)
    if a.names and a.names == b.names:
        P["same_page_type"] = pts("same_page_type")
    forward = section_forward(
        section_ranks(a.section_headers, rules.section_rank),
        section_ranks(b.section_headers, rules.section_rank),
        rules.section_steps,
    )
    if forward > 0:
        P["sections_forward"] = round(pts("sections_forward") * forward, 2)
    if (a.visit_ids | visit_numbers(a.text)) & (b.visit_ids | visit_numbers(b.text)):
        P["same_visit_number"] = pts("same_visit_number")
    min_chars = rules.semantic.furniture_min_chars
    ids_a, ids_b = running_header.header_ids(head(a, rules)), running_header.header_ids(head(b, rules))
    other_visit = bool(ids_a and ids_b and not ids_a & ids_b)  # 2026-11-24: same template, another visit
    if repeated_line(head(a, rules), head(b, rules), min_chars) and not other_visit:
        P["same_header_line"] = pts("same_header_line")
    if repeated_line(foot(a, rules), foot(b, rules), min_chars) and not other_visit:
        P["same_footer_line"] = pts("same_footer_line")
    shared = furniture([l.text for l in a.lines], [l.text for l in b.lines], min_chars)
    a_rest = [t for t in a_body_text if normalized_line(t) not in shared]
    b_rest_lines = [l for l in b_body if normalized_line(l.text) not in shared]
    b_rest = [l.text for l in b_rest_lines]
    tail, top = tail_block(a_rest, rules.semantic.tail_nth_word), head_block(b_rest, rules.semantic.tail_nth_word)
    if tail and top:
        sem = rules.semantic
        char = clip(ctx.corpus.char.cosine(tail, top) / sem.char_divisor) if ctx.corpus.char else 0.0
        word = clip(ctx.corpus.word.cosine(tail, top) / sem.word_divisor) if ctx.corpus.word else 0.0
        if char >= 0.05:
            P["wording_char"] = round(pts("wording_char") * char, 2)
            # Tie-breakers only beside a wording signal that already fires.
            if a_rest and cut_mid_sentence(a_rest[-1]):
                E["cut_mid_sentence"] = pts("cut_mid_sentence")
            # On the line as read: every lower-cased line would start lower case
            # (2026-10-28, the signal fired on nearly every gap).
            if b_rest_lines and starts_mid_thought(b_rest_lines[0].raw):
                O["starts_mid_thought"] = pts("starts_mid_thought")
        if word >= 0.05:
            P["wording_word"] = round(pts("wording_word") * word, 2)
    a_junk, b_junk = a.kind == "junk", b.kind == "junk"
    if a_junk and b_junk and a.junk_subtype and a.junk_subtype == b.junk_subtype:
        P["same_junk_kind"] = pts("same_junk_kind")
    if a_junk != b_junk:
        value, decisive = _run_value(a_index if a_junk else b_index, ctx)
        P["junk_run"] = value
        if decisive:
            gap.decisive.append("junk_run")
    if blanks:
        P["blank_between"] = pts("blank_between")

    _decide(gap, rules, proxy_fill)
    # Demographics never shares a document with another kind of page (2026-10-23, user):
    # a break whatever the score, which no later pass merges back.
    if a.kind == "main" and b.kind == "main" and is_demographics(a, rules) != is_demographics(b, rules):
        gap.is_break, gap.decided_by, gap.level = True, "decisive", "high"
        gap.confidence = _ruled_confidence(gap, rules)
        gap.evidence["demographics_boundary"] = "Demographics page beside another kind of page"
        gap.flags.append("Demographics boundary: always a break")
    # A signed page ends its document (2026-11-01, user): the note is finished; what comes
    # after (lab results, orders, attachments printed with the visit) is its own, whatever
    # the sticky visit header, the date or the printed page numbers say. A signature on a
    # document's first page does not count (2026-11-01, user): many notes print the signer
    # in the header of page 1, and the note runs on.
    if rules.signature_breaks and a.kind == "main" and b.kind == "main" and a.signed and not a_opens:
        gap.is_break, gap.decided_by, gap.level = True, "decisive", "high"
        gap.confidence = _ruled_confidence(gap, rules)
        gap.evidence["signature_break"] = "the earlier page is signed: its document ends there"
        gap.flags.append("signed page: always a break after it")
    # A summary page stands apart from pages of another family (2026-11-01, user).
    fa, fb = (a.page_type or "").casefold(), (b.page_type or "").casefold()
    if (
        a.kind == "main" and b.kind == "main" and fa != fb
        and (fa in rules.standalone_families or fb in rules.standalone_families)
    ):
        gap.is_break, gap.decided_by, gap.level = True, "decisive", "high"
        gap.confidence = _ruled_confidence(gap, rules)
        gap.evidence["standalone_family"] = f"{a.page_type or '-'} / {b.page_type or '-'}: a summary stands apart"
        gap.flags.append("summary page beside another kind of page: always a break")
    # A visit heading at the top (Reason for Appointment, HPI, ...) opens a new Progress
    # Note (2026-10-23, user) -- unless the printed page N of M says it runs on.
    if (
        rules.visit_heading_breaks and heading and a.kind == "main" and b.kind == "main"
        and "pagination_follows" not in P
    ):
        gap.is_break, gap.decided_by, gap.level = True, "decisive", "high"
        gap.confidence = _ruled_confidence(gap, rules)
        gap.flags.append(f"visit heading '{heading}': always a break")
    # A Visual page that is not junk belongs to the page before it (2026-10-23, user).
    if rules.visual_joins and b.visual and b.kind == "main" and a.kind == "main":
        gap.is_break, gap.decided_by, gap.level = False, "decisive", "high"
        gap.confidence = _ruled_confidence(gap, rules)
        gap.evidence["visual_join"] = "Visual page joins the page before it"
        gap.flags.append("Visual page: always joins the previous page")
    # "<Section> (continued)" at the top of b, and a names that section (its heading, or
    # its own "(continued)" line): the print runs on (2026-11-01, user). Over a visit
    # heading, a date change, a Demographics or summary boundary -- never over a signed
    # page, which ends its document.
    carried = continued_section(a, b, rules) if a.kind == "main" and b.kind == "main" else None
    if carried and "signature_break" not in gap.evidence:
        gap.is_break, gap.decided_by, gap.level = False, "decisive", "high"
        gap.confidence = _ruled_confidence(gap, rules)
        gap.evidence["section_continued"] = f"'{carried} (continued)' at the top; the page before has it"
        gap.flags.append("section continued: always joins the previous page")
    # A consent page and a Progress Note page are never one document (2026-11-06, user):
    # last, so a sticky "(continued)" visit banner cannot join them.
    if a.kind == "main" and b.kind == "main":
        a_consent, b_consent = is_consent(a, rules), is_consent(b, rules)
        if a_consent != b_consent and (fb if a_consent else fa) in rules.consent_apart_from:
            gap.is_break, gap.decided_by, gap.level = True, "decisive", "high"
            gap.confidence = _ruled_confidence(gap, rules)
            gap.evidence.pop("section_continued", None)
            gap.evidence["consent_boundary"] = f"{a.page_type or '-'} / {b.page_type or '-'}: consent apart from a note"
            gap.flags.append("consent page beside a Progress Note: always a break")
    return gap


# 2026-11-29 (user): Progress Note pages with the same DOS join (_join_rules).
UNTITLED_SAME_DOS_JOINS = True


def is_consent(page: "PageInput", rules: Rules) -> bool:
    """A Consent and Authorization page: its family is one of the canon's
    ``consent_break.page_families``, or a section header (stage 6) is one of its
    ``section_headers``."""
    if (page.page_type or "").casefold() in rules.consent_families:
        return True
    for header in page.section_headers:
        for name in (header.get("matched_canonical"), header.get("canonical"), header.get("text")):
            if name and str(name).strip().casefold() in rules.consent_headers:
                return True
    return False


def _top_lines(page: "PageInput", top: float) -> list[str]:
    located = [line for line in page.lines if line.top is not None]
    return [line.text for line in located if line.top < top] if located else [line.text for line in page.lines[:8]]


def continued_section(a: "PageInput", b: "PageInput", rules: Rules) -> Optional[str]:
    """The section b's top says carries on ("Problem List (continued)") when a names it."""
    if not rules.section_continued:
        return None
    a_lines = [line.text for line in a.lines]
    a_carried = set(continued_names(a_lines))
    for name in continued_names(_top_lines(b, rules.section_continued_top)):
        if name in a_carried or names_a_section(a_lines, name):
            return name
    return None


def is_demographics(page: "PageInput", rules: Rules) -> bool:
    """The page is a Demographics page: any of its names (or its family) is one of the
    canon's ``demographics_break.page_types``."""
    names = {name.casefold() for name in (*page.names, page.page_type) if name}
    return bool(names & rules.demographics_types)


def visit_heading(page: "PageInput", rules: Rules) -> Optional[str]:
    """A heading that opens a visit ("Chief Complaint", "Reason for Visit") among the
    page's lines in its top band -- the first lines when the OCR gave no positions -- or
    among its section headings there. The matched text, or None."""
    if not rules.visit_headings:
        return None
    located = [line for line in page.lines if line.top is not None]
    lines = (
        [line.text for line in located if line.top < rules.visit_heading_top]
        if located else [line.text for line in page.lines[:8]]
    )
    lines += [
        str(header.get("text") or "")
        for header in page.section_headers
        if header.get("top") is None or float(header.get("top") or 0) < rules.visit_heading_top
    ]
    for text in lines:
        for pattern in rules.visit_headings:
            if pattern.search(text.strip()):
                return text.strip()[:60]
    return None


def _score_confidence(gap: Gap, rules: Rules) -> float:
    """How sure the score alone is of the gap's decision: |2 sigmoid((total - b) / a) - 1|
    when the score points the way the gap was decided, else 0."""
    probability = 1.0 / (1.0 + math.exp(-(gap.total - rules.curve_b) / rules.curve_a))
    agrees = (gap.total > 0) == gap.is_break or gap.total == 0
    return abs(2.0 * probability - 1.0) if agrees else 0.0


DECISIVE_STRENGTH = 0.9  # how strongly a decisive signal or rule backs the gap's decision


def _ruled_confidence(gap: Gap, rules: Rules, *reasons: str) -> float:
    """A gap a decisive signal or rule decided: the score's own certainty, at least the
    rule's strength (0.9) when the score agrees or is silent; when the score points the
    other way (beyond medium_at), the rule's strength x ``keywords_disagree``."""
    against = (gap.total > 0) != gap.is_break and abs(gap.total) >= rules.medium_at
    if against:
        return conf.score(DECISIVE_STRENGTH, "keywords_disagree", *reasons, module="continuity")
    return conf.score(max(_score_confidence(gap, rules), DECISIVE_STRENGTH), *reasons, module="continuity")


def _overturned(gap: Gap) -> float:
    """A final-pass split or merge reversed the gap: the score's belief in the new
    decision ((1 - confidence) / 2), backed by the final-pass rule, x ``overturned``."""
    return conf.score(conf.backed((1.0 - float(gap.confidence or 0.0)) / 2.0, DECISIVE_STRENGTH), "overturned",
                      module="continuity")


def _level(total: float, rules: Rules) -> str:
    size = abs(total)
    return "high" if size >= rules.high_at else "medium" if size >= rules.medium_at else "low"


_DOWN = {"high": "medium", "medium": "low", "low": "low"}


def _decide(gap: Gap, rules: Rules, proxy_fill: bool) -> None:
    parts = gap.parts()
    gap.total = round(sum(parts.values()), 2)
    pushes = {name: parts[name] for name in gap.decisive}
    breaks = [n for n, v in pushes.items() if v > 0]
    joins = [n for n, v in pushes.items() if v < 0]
    e, o, p = gap.sections
    at = rules.conflict_at
    pattern = "A" if e >= at and p <= -at else "B" if o >= at and p <= -at else ""

    if breaks and joins:
        # A date is a fact about the care; a page number about the printing.
        gap.is_break = "different_dos" in breaks or not joins
        gap.decided_by, gap.level = "decisive_conflict", "medium"
        gap.flags.append("decisive signals disagree: " + ", ".join(sorted(breaks + joins)))
    elif breaks or joins:
        gap.is_break = bool(breaks)
        gap.decided_by, gap.level = "decisive", "high"
    else:
        gap.is_break = gap.total > 0
        gap.decided_by = "sum" if gap.total else "tie"
        gap.level = _level(gap.total, rules)
        if not gap.total:
            gap.flags.append("score 0: joined")
        if pattern:
            gap.recorded["conflict"] = pattern
            if rules.conflict_apply:
                gap.is_break = pattern == "A"
                gap.decided_by, gap.level = f"conflict_{pattern.lower()}", "medium"
    if pattern:
        if gap.decided_by not in ("conflict_a", "conflict_b"):
            gap.level = _DOWN[gap.level]
        gap.flags.append(
            "finished, but still matching (pattern A)" if pattern == "A"
            else "suspected title misfire (pattern B)"
        )

    # How sure (modules/confidence.py): one curve over the score (a, b to be fitted on
    # the labelled gaps) gives the score's own certainty; sub-scores that disagree, two
    # decisive signals that disagree, or a pattern A / B conflict multiply it by the
    # conflict penalty; a decisive signal backs it (_ruled_confidence).
    signs = {s > 0 for s in (e, o, p) if s}
    reasons = ["conflict" if len(signs) > 1 or pattern or gap.decided_by == "decisive_conflict" else ""]
    if gap.decided_by == "decisive":
        gap.confidence = _ruled_confidence(gap, rules, *reasons)
    else:
        gap.confidence = conf.score(_score_confidence(gap, rules), *reasons, module="continuity")
    if gap.confidence < rules.review_below or gap.level == "low":
        gap.flags.append("low confidence")
    if proxy_fill:
        without = gap.total - parts.get("page_fill", 0.0)
        if (without > 0) != gap.is_break or without == 0:
            gap.flags.append("page fill from the text proxy decided it")


# --- the chart ------------------------------------------------------------------------


@dataclass
class _Segment:
    kind: str  # main | junk
    pages: list[int]  # scored pages, in order


def _junk_runs(pages: Sequence[PageInput]) -> tuple[dict[int, int], dict[int, float]]:
    """Each junk page's run length (consecutive junk pages; blanks and duplicates in between
    do not break a run) and the run's mean junk confidence."""
    lengths: dict[int, int] = {}
    confidence: dict[int, float] = {}
    run: list[int] = []

    def close() -> None:
        if run:
            values = [float(pages[i].junk_confidence) for i in run if pages[i].junk_confidence is not None]
            mean = sum(values) / len(values) if values else 1.0
            for i in run:
                lengths[i], confidence[i] = len(run), mean
            run.clear()

    for i, page in enumerate(pages):
        if page.kind == "junk":
            run.append(i)
        elif page.kind == "main":
            close()
    close()
    return lengths, confidence


def _corpus(pages: Sequence[PageInput], scored: list[int], rules: Rules) -> Corpus:
    blocks: list[str] = []
    n = rules.semantic.tail_nth_word
    for a, b in zip(scored, scored[1:]):
        blocks += [tail_block([l.text for l in body(pages[a], rules)], n),
                   head_block([l.text for l in body(pages[b], rules)], n)]
    return fit_corpus(blocks, rules.semantic)


def text_continuity(pages: Sequence[PageInput], pairs: Sequence[tuple[int, int]],
                    rules: Optional[Rules] = None) -> dict[tuple[int, int], dict[str, Any]]:
    """2026-11-28 (user): how the first page's closing paragraph runs into the second page's
    opening paragraph, for ANY two pages (junked short pages too, which the gaps skip). The same
    measure as the wording signal, on every line (not the body band -- a short page's text sits in
    the header / footer bands): lines on both pages (running header / footer) removed, the
    tail block of A against the head block of B, character 3-5 grams and word 1-2 grams TF-IDF
    cosine (fitted on these blocks), normalised and clipped to 0..1; the points they would add
    (negative = runs on); A ends mid-sentence / B starts mid-thought. Index pairs -> record."""
    rules = rules or load_rules()
    sem = rules.semantic
    blocks: dict[tuple[int, int], tuple[str, str, list[str], list[Line]]] = {}
    for a_index, b_index in pairs:
        a, b = pair_view(pages[a_index], pages[b_index])
        # Every line, not the body band: a short page's text sits in the header / footer bands.
        a_lines, b_lines = a.lines or text_lines(a.text), b.lines or text_lines(b.text)
        shared = furniture([l.text for l in a_lines], [l.text for l in b_lines], sem.furniture_min_chars)
        a_rest = [l.text for l in a_lines if l.text.strip() and normalized_line(l.text) not in shared]
        b_rest = [l for l in b_lines if l.text.strip() and normalized_line(l.text) not in shared]
        blocks[(a_index, b_index)] = (tail_block(a_rest, sem.tail_nth_word),
                                      head_block([l.text for l in b_rest], sem.tail_nth_word), a_rest, b_rest)
    corpus = fit_corpus([t for v in blocks.values() for t in v[:2]], sem)
    out: dict[tuple[int, int], dict[str, Any]] = {}
    for key, (tail, top, a_rest, b_rest) in blocks.items():
        char = word = None
        if tail and top:
            char = round(clip(corpus.char.cosine(tail, top) / sem.char_divisor), 4) if corpus.char else 0.0
            word = round(clip(corpus.word.cosine(tail, top) / sem.word_divisor), 4) if corpus.word else 0.0
        points = round(rules.pts("wording_char") * (char or 0.0) + rules.pts("wording_word") * (word or 0.0), 2)
        out[key] = {
            "char_similarity": char, "word_similarity": word, "wording_points": points,
            "ends_mid_sentence": bool(a_rest and cut_mid_sentence(a_rest[-1])),
            "starts_mid_thought": bool(b_rest and starts_mid_thought(b_rest[0].raw)),
            "closing_words": len(tail.split()) if tail else 0, "opening_words": len(top.split()) if top else 0,
        }
    return out


def _doc_dos(pages: Sequence[PageInput], seg: _Segment) -> tuple[tuple[str, str], Optional[int]]:
    for i in seg.pages:
        if pages[i].kind == "main" and pages[i].dos_from:
            return pages[i].dos, pages[i].dos_trust
    return ("", ""), None


def _doc_type(pages: Sequence[PageInput], seg: _Segment) -> tuple[str, ...]:
    for i in seg.pages:
        if pages[i].kind == "main":
            return pages[i].names or ((pages[i].page_type,) if pages[i].page_type else ())
    return ()


def _final_pass(pages: Sequence[PageInput], segments: list[_Segment], gaps: dict[tuple[int, int], Gap], rules: Rules) -> list[_Segment]:
    on = rules.final_rules

    def boundary(left: _Segment, right: _Segment) -> Gap:
        return gaps[(left.pages[-1], right.pages[0])]

    def weak(gap: Gap) -> bool:
        return not gap.decisive_break and (gap.level == "low" or gap.total <= rules.weak_score)

    # Split: a document holding two different dates read from a label.
    if on.get("split_two_dates", True):
        out: list[_Segment] = []
        for seg in segments:
            current = ""
            start = 0
            for k, i in enumerate(seg.pages):
                page = pages[i]
                if page.kind != "main" or not page.dos_from or int(page.dos_trust or 0) < 5:
                    continue
                if not current:
                    current = page.dos_from
                elif page.dos_from != current and k > start and "section_continued" not in gaps[(seg.pages[k - 1], i)].evidence:
                    gap = gaps[(seg.pages[k - 1], i)]
                    if not gap.is_break:
                        gap.confidence = _overturned(gap)
                    gap.is_break, gap.final_pass, gap.level = True, "split: two dates in one document", "medium"
                    gap.flags.append("final pass split")
                    out.append(_Segment(seg.kind, seg.pages[start:k]))
                    start, current = k, page.dos_from
            out.append(_Segment(seg.kind, seg.pages[start:]))
        segments = out

    def merge(left: int, rule: str) -> None:
        gap = boundary(segments[left], segments[left + 1])
        if gap.is_break:
            gap.confidence = _overturned(gap)
        gap.is_break, gap.final_pass = False, f"merged: {rule}"
        segments[left] = _Segment(segments[left].kind, segments[left].pages + segments[left + 1].pages)
        del segments[left + 1]

    for _ in range(rules.max_passes):
        changed = False
        i = 0
        while i < len(segments) - 1:
            a, b = segments[i], segments[i + 1]
            gap = boundary(a, b)
            if not weak(gap):
                i += 1
                continue
            (a_dos, a_trust), (b_dos, b_trust) = _doc_dos(pages, a), _doc_dos(pages, b)
            two_dates = a_dos[0] and b_dos[0] and a_dos != b_dos
            if a.kind == b.kind == "junk":
                kinds = {pages[j].junk_subtype for j in a.pages + b.pages}
                if on.get("junk_rejoin", True) and len(kinds) == 1:
                    merge(i, "junk_rejoin")
                    changed = True
                    continue
            elif a.kind == b.kind == "main" and not two_dates:
                rule = ""
                last_lines = [l.text for l in body(pages[a.pages[-1]], rules)][-2:]
                if on.get("same_date", True) and a_dos[0] and a_dos == b_dos:
                    rule = "same_date"
                elif on.get("continued_across", True) and says_continued(last_lines):
                    rule = "continued_across"
                elif (
                    on.get("same_type_untitled", True)
                    and _doc_type(pages, a) and _doc_type(pages, a) == _doc_type(pages, b)
                    and not pages[a.pages[0]].title_hit and not pages[b.pages[0]].title_hit
                ):
                    rule = "same_type_untitled"
                elif (
                    on.get("orphan_page", True) and i + 2 < len(segments)
                    and len(b.pages) == 1 and not b_dos[0]
                    and segments[i + 2].kind == "main"
                    and _doc_type(pages, a) and _doc_type(pages, a) == _doc_type(pages, segments[i + 2])
                    and weak(boundary(b, segments[i + 2]))
                ):
                    merge(i + 1, "orphan_page")  # the orphan joins forward
                    changed = True
                    continue
                if rule:
                    merge(i, rule)
                    changed = True
                    continue
            i += 1
        if not changed:
            break

    # A document that opens on a Progress Note runs on over the documents after it until
    # a new strong date (read from a label), a signature on its last page, a decisive
    # break, or a junk group. A lab table or a questionnaire after the note stays in it.
    if on.get("progress_note_runs_on", True):
        families = {f.casefold() for f in rules.progress_note_families}
        i = 0
        while i < len(segments) - 1:
            a, b = segments[i], segments[i + 1]
            first = next((pages[j] for j in a.pages if pages[j].kind == "main"), None)
            if a.kind != "main" or first is None or (first.page_type or "").casefold() not in families:
                i += 1
                continue
            gap = boundary(a, b)
            last = pages[a.pages[-1]]
            b_first = next((pages[j] for j in b.pages if pages[j].kind == "main"), None)
            (a_dos, _), (b_dos, b_trust) = _doc_dos(pages, a), _doc_dos(pages, b)
            new_date = (
                b_first is not None and b_first.dos_from and int(b_first.dos_trust or 0) >= 5
                and b_first.dos != a_dos
            )
            if (
                b.kind == "junk" or gap.decisive_break or new_date
                or last.signed or last.signed_in_tail
            ):
                i += 1
                continue
            merge(i, "progress_note_runs_on")

    # A page that is only a signature (its L2 is Signature) is never a document of its
    # own (2026-11-01, user): it joins the document before it when that one shares its
    # date (or it has none), else the one after it with its date -- over a visit heading
    # on the next page, never across a junk group or a different date.
    if on.get("signature_page_joins", True):
        i = 0
        while i < len(segments):
            seg = segments[i]
            page = pages[seg.pages[0]]
            if not (seg.kind == "main" and len(seg.pages) == 1 and is_signature_page(page)):
                i += 1
                continue
            before = segments[i - 1] if i > 0 and segments[i - 1].kind == "main" else None
            after = segments[i + 1] if i + 1 < len(segments) and segments[i + 1].kind == "main" else None
            own = page.dos
            if before is not None and (not own[0] or _doc_dos(pages, before)[0] in (own, ("", ""))):
                merge(i - 1, "signature_page_joins")
                continue
            if after is not None and own[0] and _doc_dos(pages, after)[0] == own:
                merge(i, "signature_page_joins")
            i += 1
    return segments


def is_signature_page(page: "PageInput") -> bool:
    """A page classified as only a signature (Progress Note / Signature ...)."""
    return any((name or "").casefold() == "signature" for name in (page.page_subtype, *page.names))


def assign(pages: Sequence[PageInput], rules: Optional[Rules] = None,
           model: Optional[dict[tuple[Any, Any], dict[str, Any]]] = None) -> list[dict[str, Any]]:
    """One row per page, in the order given (which must be page order).

    ``model`` (the hybrid, 2026-11-22; the only mode since 2026-12-05): (page_id before, page_id after) -> the continuity
    clue model's decision for a meeting point of two content pages (``ml/model.py``). It replaces
    the rules' decision there (decided_by decisive / visual_continues / model, score 2 ln(p / (1 - p)),
    the top clues as evidence), and the rules' final pass is skipped: the whole-chart pass already
    ran. Everything else -- junk runs, rows, final DOS, labels -- is the engine's, unchanged."""
    rules = rules or load_rules()
    run_length, run_conf = _junk_runs(pages)
    scored = [
        i for i, p in enumerate(pages)
        if p.kind == "main" or (p.kind == "junk" and run_length.get(i, 0) >= 2)
    ]
    ctx = _Context(rules, _corpus(pages, scored, rules), run_length, run_conf)

    gaps: dict[tuple[int, int], Gap] = {}
    segments: list[_Segment] = []
    open_dos: tuple[str, str] = ("", "")
    open_trust: Optional[int] = None
    for k, i in enumerate(scored):
        page = pages[i]
        kind = "junk" if page.kind == "junk" else "main"
        if k == 0:
            segments.append(_Segment(kind, [i]))
        else:
            prev = scored[k - 1]
            blanks = sum(1 for j in range(prev + 1, i) if pages[j].kind == "blank")
            # prev is its document's first page (no main page before it in the open segment).
            a_opens = not any(pages[j].kind == "main" for j in segments[-1].pages if j != prev)
            gap = score_gap(pages, prev, i, open_dos=open_dos, open_trust=open_trust, blanks=blanks, ctx=ctx,
                            a_opens=a_opens)
            decision = (model or {}).get((pages[prev].page_id, page.page_id))
            if decision is not None:
                _apply_model(gap, decision)
            pa_view, pb_view = pair_view(pages[prev], page)
            _join_rules(gap, pa_view, pb_view, rules, a_opens)
            _running_header_rule(gap, pa_view, pb_view, rules, a_opens)
            _note_start_rule(gap, pages[prev], page)
            _apart_families_rule(gap, pa_view, pb_view, rules)
            _invoice_apart_rule(gap, pa_view, pb_view, rules)
            gaps[(prev, i)] = gap
            if gap.is_break:
                segments.append(_Segment(kind, [i]))
                # A junk segment owns no date: the last document's date stays open across it,
                # so the first page after a records request is still compared with it.
                if kind == "main":
                    open_dos, open_trust = ("", ""), None
            else:
                segments[-1].pages.append(i)
                if kind == "main" and segments[-1].kind == "junk":
                    segments[-1].kind = "main"
        if page.kind == "main" and page.dos_from and not open_dos[0]:
            open_dos, open_trust = page.dos, page.dos_trust

    if model is None:
        segments = _final_pass(pages, segments, gaps, rules)
    return _rows(pages, scored, segments, gaps, rules)


PAGE_N_OF_N = re.compile(r"\bpage\s*(\d{1,3})\s*(?:of|/)\s*(\d{1,3})\b", re.IGNORECASE)


# 2026-11-29: the first word of a page carrying the previous one on is at least this long. On the
# 2,007 reviewed meeting points the rule fired 49 times with 3+ letters (10 real breaks: short OCR
# fragments), 16 times with 7+ (none a break).
MID_SENTENCE_MIN_LETTERS = 7


def mid_sentence_carry(a: PageInput, b: PageInput, rules: Rules) -> Optional[str]:
    """2026-11-29 (user): b carries a's text on -- b's first line of its own (the running header /
    footer lines both share left out) starts with a lower-case word of MID_SENTENCE_MIN_LETTERS+
    letters ("healthy."), a's last line of its own
    ends with no sentence end ("Diet", a heading cut from its content), and the two share a running
    header or footer line. Returns why, else None."""
    min_chars = rules.semantic.furniture_min_chars
    shared = furniture([l.text for l in a.lines], [l.text for l in b.lines], min_chars)
    def ordered(page: PageInput) -> list[Line]:
        if page.located:
            return sorted((l for l in page.lines if l.top is not None), key=lambda l: (l.top, l.bottom or l.top))
        return list(page.lines)

    a_rest = [l for l in ordered(a) if normalized_line(l.text) not in shared and l.text.strip()]
    b_rest = [l for l in ordered(b) if normalized_line(l.text) not in shared and l.text.strip()]
    if not a_rest or not b_rest:
        return None
    first = (b_rest[0].raw or "").strip()
    if not first or not starts_mid_thought(first) or not re.match(rf"[a-z]{{{MID_SENTENCE_MIN_LETTERS},}}", first):
        return None
    if not cut_mid_sentence(a_rest[-1].raw or a_rest[-1].text):
        return None
    if not (repeated_line(foot(a, rules), foot(b, rules), min_chars)
            or repeated_line(head(a, rules), head(b, rules), min_chars)):
        return None
    return "the page carries the previous page's text on (starts mid-sentence, the same running header / footer)"


def ends_printed_run(page: PageInput) -> bool:
    """2026-11-29 (user): the page is the last of a printed run -- its printed "page N of N" (or
    any "Page N of N" in its text, e.g. "Page 3 of 3" beside a bundle's "Page 7 of 20"): its
    document ends there."""
    if page.printed and page.printed[0] == page.printed[1]:
        return True
    return any(int(n) == int(m) for n, m in PAGE_N_OF_N.findall(page.text or ""))


def both_progress_notes(a: PageInput, b: PageInput) -> bool:
    """Both pages typed Progress Note (the family)."""
    return all((p.page_type or "").strip().casefold() == "progress note" for p in (a, b))


SUPERBILL_TITLE = re.compile(r"\bsuper\s*bill\b", re.IGNORECASE)


def is_superbill(page: PageInput) -> bool:
    """The page is a superbill (2026-12-13, user): typed Administrative > Superbill, or "Superbill" in
    its first lines (a superbill the classifier read as the note it bills)."""
    if any("superbill" in (name or "").casefold() for name in (*page.names, page.page_type, page.page_subtype)):
        return True
    return bool(SUPERBILL_TITLE.search("\n".join((page.text or "").splitlines()[:15])))


def _join_rules(gap: Gap, a: PageInput, b: PageInput, rules: Rules, a_opens: bool) -> None:
    """2026-11-29 (user): b carries a's document on -- over the rules' score and the clue model
    alike (as the running header's rules; the running header may still break it after):
      * b is a junk page continuity made Main because it carries a on (``joins_previous``:
        stage._unjunk_inside_notes, same DOS and visit number / header line);
      * a and b are Progress Note pages with the same date of service (2026-11-29, user: same date,
        same type -> one note), b with no visit heading, a not ending a printed run ("Page 3 of
        3"). Progress Notes only: on the 2,007 reviewed meeting points it fixed 1 model error and
        broke none; across all families (consents, labs, letters of one day) it broke 5 the model
        had right.
      * b starts mid-sentence after a's cut-off last line, with the same running header / footer
        (``mid_sentence_carry``, 2026-11-29, user).
    Never after a signed page (it ends its document), across a Demographics / summary / consent
    boundary, onto a visit heading or a printed "page 1 of N"."""
    if a.kind != "main" or b.kind != "main" or not gap.is_break:
        return
    # 2026-12-13 (user: "why is superbill separate encounter?"; 52759284_47616517 page 4): a superbill
    # bills the visit before it -- it joins that page, even after the note's signature, when its date
    # of service is the same (or it shows none).
    if is_superbill(b) and not is_superbill(a) and (not b.dos_from or (a.dos_from and a.dos == b.dos)):
        gap.is_break, gap.decided_by, gap.level = False, "decisive", "high"
        gap.confidence = _ruled_confidence(gap, rules)
        why = "a superbill joins the visit it bills (same date of service)"
        gap.evidence["superbill"] = why
        gap.flags.append(f"{why}: always joins the previous page")
        return
    if rules.signature_breaks and a.signed and not a_opens:
        return
    if is_demographics(a, rules) != is_demographics(b, rules):
        return
    fa, fb = (a.page_type or "").casefold(), (b.page_type or "").casefold()
    if fa != fb and (fa in rules.standalone_families or fb in rules.standalone_families):
        return
    a_consent, b_consent = is_consent(a, rules), is_consent(b, rules)
    if a_consent != b_consent and (fb if a_consent else fa) in rules.consent_apart_from:
        return
    carried = None if ends_printed_run(a) else mid_sentence_carry(a, b, rules)
    if b.joins_previous:
        key, why = "carried_on", b.joins_why or "a junk page carrying the page before it on (same DOS and visit / header)"
    elif carried:
        key, why = "mid_sentence", carried
    elif (UNTITLED_SAME_DOS_JOINS and both_progress_notes(a, b) and not visit_heading(b, rules)
          and a.dos_from and b.dos_from and a.dos == b.dos and not (b.printed and b.printed[0] == 1)
          and not ends_printed_run(a)):
        key, why = "same_dos_note", f"Progress Note pages with the same date of service ({b.dos_from})"
    else:
        return
    gap.is_break, gap.decided_by, gap.level = False, "decisive", "high"
    gap.confidence = _ruled_confidence(gap, rules)
    gap.evidence[key] = why
    gap.flags.append(f"{why}: always joins the previous page")


def _running_header_rule(gap: Gap, a: PageInput, b: PageInput, rules: Rules, a_opens: bool) -> None:
    """The running header / footer's hard rules (2026-11-24, user; running_header.py): the
    encounter id or date in the header changes -> a break; a bare footer page number restarts at
    1 -> a break, follows -> joined. Over the rules' score and the clue model alike."""
    if a.kind != "main" or b.kind != "main":
        return
    feet = (foot(a, rules), foot(b, rules)) if a.located and b.located else (None, None)
    signed_ends = bool(rules.signature_breaks and a.signed and not a_opens)
    ruled = running_header.decision(head(a, rules), head(b, rules), feet[0], feet[1], signed_ends)
    if ruled is None:
        return
    brk, rule, why = ruled
    if not brk and gap.evidence.get("consent_boundary"):
        return  # a consent page and a note are never one document
    gap.is_break, gap.decided_by, gap.level = brk, "decisive", "high"
    gap.confidence = _ruled_confidence(gap, rules)
    gap.evidence["running_header"] = f"{rule}: {why}"
    gap.flags.append(f"{why}: always a {'break' if brk else 'join'}")


DISCHARGE_SUMMARY = "discharge summary"
NOT_WITH_DISCHARGE = ("progress note", "procedure note")


def _apart_families_rule(gap: Gap, a: PageInput, b: PageInput, rules: Rules) -> None:
    """2026-12-17 (user: "Discharge Summary can't be continued with Progress Note or Procedure Note. they should
    split into different notes"): a Discharge Summary page next to a Progress Note or Procedure Note page (either
    order) starts a new document. Over the rules, the clue model and the LLM's answer alike. On the 2,007 reviewed
    meeting points it fires on 7, all real breaks: it fixes 1 the model joined and breaks none."""
    if a.kind != "main" or b.kind != "main" or gap.is_break:
        return
    fa, fb = (a.page_type or "").strip().casefold(), (b.page_type or "").strip().casefold()
    if not ((fa == DISCHARGE_SUMMARY and fb in NOT_WITH_DISCHARGE) or (fb == DISCHARGE_SUMMARY and fa in NOT_WITH_DISCHARGE)):
        return
    # 2026-12-30 (user: page 13, a Discharge Summary's Hospital Course / Physical Exam page typed Progress Note, was
    # split off): when either page's model also had the other page's family in its top 5, the type is in doubt, so
    # the rules and the clue model decide. Measured on the reviewed meeting points: all 9 this rule fires on are real
    # breaks and none has the other family in its top 5 (0 or unknown), so this breaks none of them.
    if fa in _top5(b) or fb in _top5(a):
        gap.evidence["discharge_apart_skipped"] = "the other page's family is in this page's model top 5"
        return
    gap.is_break, gap.decided_by, gap.level = True, "decisive", "high"
    gap.confidence = _ruled_confidence(gap, rules)
    why = f"{a.page_type} / {b.page_type}: a Discharge Summary is never one note with a Progress / Procedure Note"
    gap.evidence["discharge_apart"] = why
    gap.flags.append(f"{why}: always a break")


def _top5(page: PageInput) -> set[str]:
    return {name.strip().casefold() for name in page.top5_l1 if name}


INVOICE_NAMES = frozenset({"invoice", "invoice page"})


def is_invoice(page: PageInput) -> bool:
    """An Invoice page (Administrative > Billing & Invoices > Invoice Page, or the invoice step's Invoice)."""
    return any(str(n or "").strip().casefold() in INVOICE_NAMES for n in (page.page_type, page.page_subtype, *page.names))


def _invoice_apart_rule(gap: Gap, a: PageInput, b: PageInput, rules: Rules) -> None:
    """2026-12-23 (user: "Invoice should come separate in the encounter"): an Invoice page never shares a document
    with a page that is not an Invoice (either order); Invoice pages in a row still join. Over the rules and the
    clue model alike."""
    if a.kind != "main" or b.kind != "main" or gap.is_break or is_invoice(a) == is_invoice(b):
        return
    gap.is_break, gap.decided_by, gap.level = True, "decisive", "high"
    gap.confidence = _ruled_confidence(gap, rules)
    why = f"{a.page_type or '-'} / {b.page_type or '-'}: an Invoice page stands apart"
    gap.evidence["invoice_apart"] = why
    gap.flags.append(f"{why}: always a break")


def _note_start_rule(gap: Gap, a: PageInput, b: PageInput) -> None:
    """2026-12-09 (user: "Its a new encounter"): a page on which a new note starts partway down
    (the ending note's signed-by line / Visit Diagnoses, then the next note's banner and "Encounter
    Date: ...", modules/continuity/note_start.py) starts a new document. Over the rules and the clue
    model alike."""
    if a.kind != "main" or b.kind != "main":
        return
    from modules.continuity import note_start

    found = note_start.find(b.text)
    if found is None:
        return
    gap.is_break, gap.decided_by, gap.level = True, "decisive", "high"
    gap.confidence = max(float(gap.confidence or 0.0), 0.9)
    gap.evidence["note_start"] = f"a new note starts on the page (line {found.line_no + 1}, date {found.dos})"
    gap.flags.append("a new note starts partway down the page: always a break before it")


def _apply_model(gap: Gap, decision: dict[str, Any]) -> None:
    """The clue model's decision for this meeting point (the hybrid)."""
    p = float(decision["p_break"])
    gap.is_break = bool(decision["break"])
    gap.decided_by = str(decision["decided_by"])
    gap.total = float(decision["score"])
    gap.confidence = round(max(p, 1 - p), 4)
    gap.level = "high" if gap.confidence >= 0.8 else "medium" if gap.confidence >= 0.6 else "low"
    gap.evidence = {"model": str(decision.get("evidence") or "")}
    gap.flags = [f for f in gap.flags if "low confidence" not in f] + (["low confidence"] if gap.level == "low" else [])


def _rows(
    pages: Sequence[PageInput],
    scored: list[int],
    segments: list[_Segment],
    gaps: dict[tuple[int, int], Gap],
    rules: Rules,
) -> list[dict[str, Any]]:
    # One numbering for documents and junk groups, so document_seq carries both
    # ('New (Doc 3)', 'New (Junk 4)').
    seg_of: dict[int, int] = {}
    numbers: list[tuple[str, int]] = []
    for s, seg in enumerate(segments):
        numbers.append(("junk" if seg.kind == "junk" else "main", s + 1))
        for i in seg.pages:
            seg_of[i] = s

    # Transparent pages (blank, single junk, duplicate) sit inside a segment or between two.
    members: dict[int, list[int]] = {s: list(seg.pages) for s, seg in enumerate(segments)}
    between: set[int] = set()
    gap_before: dict[int, Gap] = {gap.after: gap for gap in gaps.values()}
    gap_after: dict[int, Gap] = {gap.before: gap for gap in gaps.values()}
    position = {i: k for k, i in enumerate(scored)}
    for i, page in enumerate(pages):
        if i in seg_of or page.kind == "duplicate":
            continue
        prev = next((j for j in reversed(scored) if j < i), None)
        nxt = next((j for j in scored if j > i), None)
        # 2026-12-23 (user: "Invoice still getting grouped with junk"): a single junk page never joins an Invoice
        # page's document -- it stands on its own (an Invoice is its own encounter).
        if prev is not None and nxt is not None:
            joined = seg_of[prev] == seg_of[nxt]
            if joined and not (page.kind == "junk" and is_invoice(pages[prev])):
                seg_of[i] = seg_of[prev]  # inside
            elif page.kind == "junk" and not is_invoice(pages[prev]):
                seg_of[i] = seg_of[prev]  # a single junk page ends the document before
            else:
                between.add(i)
        elif page.kind == "junk" and (prev is not None or nxt is not None) \
                and not is_invoice(pages[prev if prev is not None else nxt]):
            seg_of[i] = seg_of[prev if prev is not None else nxt]
        else:
            between.add(i)
        if i in seg_of:
            members[seg_of[i]].append(i)
    by_id = {p.page_id: i for i, p in enumerate(pages)}
    for i, page in enumerate(pages):
        if page.kind == "duplicate":
            original = by_id.get(page.duplicate_of)
            if original is not None and original in seg_of:
                seg_of[i] = seg_of[original]
                members[seg_of[i]].append(i)
            else:
                between.add(i)
    for s in members:
        members[s].sort()

    # Final values per document, from its content pages.
    finals: dict[int, dict[str, Any]] = {}
    for s, seg in enumerate(segments):
        if seg.kind != "main":
            continue
        content = [pages[i] for i in members[s] if pages[i].kind == "main"]
        if content:
            finals[s] = document_finals([
                {"page_type": p.page_type, "page_subtype": p.page_subtype, "names": p.names,
                 "dos_from": p.dos_from, "dos_to": p.dos_to}
                for p in content
            ])

    rows: list[dict[str, Any]] = []
    for i, page in enumerate(pages):
        s = seg_of.get(i)
        kind, number = numbers[s] if s is not None else ("", None)
        inside = members.get(s, []) if s is not None else []
        seq = inside.index(i) + 1 if s is not None else None
        tag = ""
        if s is not None:
            first, last = inside[0] == i, inside[-1] == i
            tag = "standalone" if first and last else "new" if first else "last" if last else "continue"
        before, after = gap_before.get(i), gap_after.get(i)
        transparent = i not in position
        unsure = any(g is not None and g.level == "low" for g in (before, after))
        rows.append({
            "page_id": page.page_id,
            "page_name": page.page_name,
            "page_number": page.page_number,
            "kind": page.kind,
            "segment_kind": kind or None,
            "segment_seq": number,
            # Every page of a document or junk group, blank and duplicate pages included.
            # imaging_final carries a document's Final values to its content pages only.
            "document_seq": number,
            "seq": seq,
            "tag": tag or None,
            "position": {"new": "first", "standalone": "single"}.get(tag, tag) or None,
            "label": _label(page, tag, kind, number, unsure, i in between),
            "relation": "" if s is None else "new_document" if inside[0] == i else "continue",
            "decided_by": (
                "attached" if transparent and s is not None
                else ("final_pass" if before.final_pass else before.decided_by) if before is not None
                else "chart_start" if s is not None else ""
            ),
            "break_before": before.total if before is not None else None,
            "break_after": after.total if after is not None else None,
            "score": before.total if before is not None else None,
            "confidence": (
                before.confidence if before is not None
                else 1.0 if s is not None and not transparent else None
            ),
            # The confidence's band (modules/confidence.py): high / medium / low.
            "confidence_level": (
                conf.level(before.confidence) if before is not None
                else "high" if s is not None and not transparent else ""
            ),
            "review_required": bool((before and before.flags) or (after and after.flags)),
            "evidence": (
                before.summary() if before is not None
                else "first page of the chart" if s is not None and not transparent
                else f"{page.kind} page" if page.kind != "main" else ""
            ),
            "signals": {
                "before": before.to_dict() if before is not None else None,
                "after": after.to_dict() if after is not None else None,
            },
            "page_type": page.page_type,
            "dos_from": page.dos_from,
            "dos_to": page.dos_to,
            "section_headers": page.section_headers,
            # 2026-12-09 (user): a new note starts partway down this page (_note_start_rule) -- it
            # starts this document and also ends the previous one (the encounters overlap on it).
            "is_shared_start": bool(before is not None and before.is_break and "note_start" in before.evidence
                                    and tag in ("new", "standalone")),
            "_segment": s,
        })
    _finish(rows, pages, members, segments, finals, gaps, rules)
    for row in rows:
        row.pop("_segment", None)
    return rows


def _label(page: PageInput, tag: str, kind: str, number: Optional[int], unsure: bool, between: bool) -> str:
    """'New (Doc 3)', 'Continue? (Doc 3)', 'Last (Junk 4)', 'Blank (in Doc 3)'."""
    where = f"Doc {number}" if kind == "main" else f"Junk {number}"
    if page.kind == "blank":
        return "Blank" if number is None or between else f"Blank (in {where})"
    if not tag or number is None:
        return ""
    return f"{tag.capitalize()}{'?' if unsure else ''} ({where})"


def _finish(
    rows: list[dict[str, Any]],
    pages: Sequence[PageInput],
    members: dict[int, list[int]],
    segments: list[_Segment],
    finals: dict[int, dict[str, Any]],
    gaps: dict[tuple[int, int], Gap],
    rules: Rules,
) -> None:
    """Printed page numbers, link strength, start confirmation, long-run flag, Final values."""
    gap_before = {gap.after: gap for gap in gaps.values()}
    for row, page in zip(rows, pages):
        printed = pagination(page, rules) if page.kind == "main" else None
        row["page_no"], row["page_total"] = printed if printed else (None, None)
        row["link_strength"] = None
        row["start_confirmed"] = False
        row["final_page_type"] = row["final_dos_from"] = row["final_dos_to"] = None

    for s, seg in enumerate(segments):
        inside = members[s]
        first = pages[inside[0]]
        printed = pagination(first, rules)
        confirmed = first.title_hit or bool(printed and printed[0] == 1)
        content = [i for i in inside if pages[i].kind == "main"]
        long_unpaginated = (
            seg.kind == "main" and len(content) > rules.review_long_run
            and not any(rows[i]["page_no"] for i in content)
        )
        carried = finals.get(s)
        if carried and carried.get("dos_default") and rows[inside[0]]["evidence"]:
            rows[inside[0]]["evidence"] += (
                f"; {first.page_subtype or first.page_type} is not a visit: "
                f"each page keeps its own DOS"
            )
        chain = "strong"
        for k, i in enumerate(inside):
            row = rows[i]
            row["start_confirmed"] = confirmed
            if k:
                gap = gap_before.get(i)
                link = (
                    gap is not None and not gap.is_break
                    and any(gap.parts().get(n, 0) <= -5 for n in ("pagination_follows", "same_dos"))
                )
                chain = "strong" if chain == "strong" and link else "weak"
                row["link_strength"] = chain
            if carried and pages[i].kind == "main":
                row["final_page_type"] = carried["page_type"]
                if carried.get("dos_default"):
                    # 2026-12-01 (user): a non-visit document -- each page its own date, or none.
                    row["final_dos_from"] = pages[i].dos_from or None
                    row["final_dos_to"] = pages[i].dos_to or pages[i].dos_from or None
                else:
                    row["final_dos_from"] = carried["dos_from"]
                    row["final_dos_to"] = carried["dos_to"]
            if long_unpaginated:
                row["review_required"] = True


def document_finals(members: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """The values a document's pages share, from its pages in order.

    Each member has ``page_type``, ``dos_from``, ``dos_to`` and, optionally,
    ``page_subtype``, ``names`` (its names), ``classification_category``
    and ``encounter_type``. Every page takes the first page's page type, category and
    encounter type, and the DOS of the first page that has one (the first page's when it
    is dated; a later page's when the document opens undated). A stand-alone
    non-visit document — every page a ``default_final_dos`` type — shares no DOS (``dos_default``:
    each page keeps its own date or none, 2026-12-01, user; was 2222-02-22); such a page inside a
    visit's document takes the visit's DOS.
    """
    opener = members[0]
    finals = {
        "page_type": opener.get("page_type") or None,
        "classification_category": opener.get("classification_category") or None,
        "encounter_type": opener.get("encounter_type") or None,
        "dos_default": False,
    }
    # 2026-12-01 (user): no 2222-02-22 any more -- a stand-alone non-visit document shares no DOS;
    # each of its pages keeps its own Extracted date, or none (imaging_final reads ``dos_default``).
    if all(
        uses_default_final_dos(*(m.get("names") or (m.get("page_type"), m.get("page_subtype"))))
        for m in members
    ):
        return {**finals, "dos_from": None, "dos_to": None, "dos_default": True}
    dated = next((m for m in members if m.get("dos_from")), opener)
    return {
        **finals,
        "dos_from": dated.get("dos_from") or None,
        "dos_to": (dated.get("dos_to") or dated.get("dos_from")) or None,
    }


def uses_default_final_dos(*page_types: Optional[str]) -> bool:
    """A non-visit page type or sub-type: its stand-alone document's Final DOS is the default date."""
    listed = load_rules().default_dos_types
    return any((name or "").strip().casefold() in listed for name in page_types)
