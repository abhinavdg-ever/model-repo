"""Blank / junk decision: rules R1-R4, the short page R6, then DistilBERT.

Inputs per page (``PageInputs``): the OCR text, its word boxes when the pass has them,
DistilBERT's probabilities (model_bridge.model_scores), the page type and handwritten
share from the page-tag model, and Provider Signature from KV extraction.

No keyword scoring or voting (removed 2026-10-20): keywords survive only as the fixed
phrases R1 (cover term), R2 and R3 look for. R4 reads only kv_extract's Electronic
Signature (no signature phrases since 2026-10-21). The ladder, first rule that fires decides:

  R1 blank / tiny   no ink -> Blank. Not Visual: 0 characters, or the word "blank" in
                    < 30 characters -> Blank; else < 15 characters -> Junk / Cover Page
                    when a Cover Page term is there, Junk / Others otherwise
  R1 cover mark     Accept / Unaccept / Cover on a page of < 10 words -> Junk / Cover Page
  R1E end of report "End of Report" on a page of < 10 words -> Junk / Cover Page (2026-11-08)
  R2 placeholder    "intentionally left blank" on a page of <= 25 words -> Blank
  R3 card           pass 2, page-tag printed, visual or uncertain: an ID or insurance card by
                    card_rules.detect (card or no card; no form / letter words, no section
                    header but the card's own, <= 150 words) -> Junk / Cards, after the
                    handwritten and signed keeps (2026-11-05, user)
  R3V visual        a visual page under 20 words that is not a card (a picture: an
                    ECG strip, an X-ray print) -> Main, either pass (2026-11-01, user)
  pass 1 (Tesseract text) stops here:
    R5 keep         DistilBERT p(keep) > 0.95 -> Main, final: pass 2 does not judge it again
    R5 junk         DistilBERT p(junk) > 0.95 -> Junk (DistilBERT's subtype), final: pass 2
                    does not judge it again (2026-10-22). Not on a page more than 30%
                    handwritten. Like every page pass 1 settles, it gets Final OCR 1 (stored
                    only: no quality re-grade) and no Final OCR 2 or later stage
    otherwise       Main for now; Final OCR, then pass 2 decides
  pass 2 (Final OCR text):
    R4 signature    Electronic Signature found by kv_extract -> Main, unless DistilBERT's
                    p(junk) > 0.95 (a signed records-request letter is still junk), and not when
                    the same signature (region + sentence / signer) is on the previous / next non-blank page:
                    a repeated stamp (2026-11-15, user; replaced "a neighbour is signed too")
    INDEX contents  "Index" / "Contents" as a title and 3+ lines with page numbers ->
                    Junk / Others (2026-11-08, user)
    short page      content in the top 20%: stage._classify (a signature carried on from
                    the page before -> Main; only its own section header new -> Junk / Others;
                    < 5 new words when the previous page's last section header is Visit
                    Diagnosis, Encounter, Summary or a Progress Note header -> Main; else < 5 words not on the
                    previous / next non-blank page -> Junk / Others; 2026-11-08 / 2026-11-15, user)
    R5 DistilBERT   p(junk) >= 0.70 -> Junk (DistilBERT's subtype); below -> Main (2026-11-03,
                    user: no review band; canon junk_at = review_junk_at = 0.7)
    handwritten     a page more than 30% handwritten is never junked by R5: Main for review

Pass 2 also has, right after the signature rule (2026-11-08, user: part of the ladder, not
after it): LAB (Lab, Reference Range and Value on the page) -> Main and CLINICAL_CONTENT
(2+ ICD-10 codes or a Social History header) -> Main; the classifier's Invoice is Main (Invoice
page), except a terms page (T&C, Terms and Conditions, Payment Terms) -> Junk / Others. The full logic
for people: docs/specials/BLANK_JUNK_LOGIC.md.

So junk is decided in pass 1 by R1-R3 and DistilBERT's sure calls (p(junk) > 0.95); the rest
of its junk calls wait for the Final OCR.
Confidence (2026-11-14, user; docs/specials/CONFIDENCE_LOGIC.md section 12, ``verdict_confidence``):
the DistilBERT service's raw probability for the verdict's class (Main p(keep), Blank p(blank),
Junk p(junk); an Invoice kept Main p(junk)) when the model's top class agrees; ``confidence.flipped``
when a rule or the service's veto went against it; ``confidence.backup`` when no model ran. No ink /
stage-1 Blank / no text: 1.0 (measured); the other pass-1 text-pattern rules: ``confidence.pass1_rule``
(0.95). The older rule strengths (RULE_SUPPORT, rule_strength) are kept as ``Verdict.strength``, the
weight continuity reads for junk runs, so no decision changes. Thresholds live in ``resources/canon/blank_junk_context_canon.json``
(``distilbert``), which reloads on change.
"""
from __future__ import annotations

import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

# card_rules / classify live beside this file and are imported by bare name (stage.py puts this
# folder on sys.path); importing method first must work too.
if str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent))

from card_rules import card_word, detect as detect_card  # noqa: E402
from classify import (
    CODE_BLANK,
    CODE_CARDS,
    CODE_COVER_PAGE,
    CODE_INSTRUCTIONS,
    CODE_INVOICE,
    CODE_LETTER_FAX,
    CODE_MAIN,
    CODE_OTHERS,
    CODE_RECORD_REQUEST,
)
from apps.worker.stages._support import FINAL_JUNK, INVOICE_MARK, INVOICE_PAGE_SUBTYPE, INVOICE_PAGE_TYPE, is_invoice_page  # noqa: F401
from apps.worker.stages._support import (  # noqa: F401
    SIGNATURE_LOG_MARK, SIGNATURE_LOG_MIN_HW_PCT, SIGNATURE_LOG_PAGE_SUBTYPE, SIGNATURE_LOG_PAGE_TYPE,
)
from modules import confidence as conf
from modules.canon_store import CANON_DIR, CanonFile


# Subtype names in the canon and in the schema -> classify.py codes.
SUBTYPE_CODE = {
    "Invoice": CODE_INVOICE,
    "Cover Page": CODE_COVER_PAGE,
    "Record Request/Transmittal": CODE_RECORD_REQUEST,
    "Instructions": CODE_INSTRUCTIONS,
    "Letter/Fax": CODE_LETTER_FAX,
    "Others": CODE_OTHERS,
    "Cards": CODE_CARDS,
}

# Page-tag types the card rule R3 reads (2026-10-31, user; uncertain added 2026-11-15, user).
CARD_DOCUMENT_TYPES = frozenset({"printed", "visual", "uncertain"})
# DistilBERT labels -> subtype.
MODEL_SUBTYPE = {
    "JUNK_INVOICE": "Invoice",
    "JUNK_INSURANCE_ID": "Cards",       # 2026-11-07 (user): a card is never an invoice
    "JUNK_COVER_PAGE": "Cover Page",
    "JUNK_RECORD_REQUEST": "Record Request/Transmittal",
    "JUNK_COVER_REQUEST": "Record Request/Transmittal",
    "JUNK_INSTRUCTIONS": "Instructions",
    "JUNK_LETTER_FAX": "Letter/Fax",
    "JUNK_FAX_TRANSMISSION": "Letter/Fax",
}
# Junk evidence that is retrieval or billing paperwork, not something a face sheet carries.
RETRIEVAL_GROUPS = ("record_request", "roi_vendors")
# id_card (visual pages only): an insurance / ID card or driver's licence prints a name
# and DOB, which must not rescue it as a face sheet. These groups are also the R3 card check.
HARD_JUNK_GROUPS = ("record_request", "roi_vendors", "invoice", "id_card")

# How strongly each rule backs its verdict: the pre-2026-11-14 confidence, now only the
# ``Verdict.strength`` weight (rule_strength), never the stored confidence. R1-R2 judge a page
# with (almost) no text -- empty, a placeholder -- where DistilBERT has
# nothing to read: their confidence is this strength. R4 and R6 back DistilBERT's
# probability for their verdict; R5 is DistilBERT alone.
RULE_SUPPORT = {"RC": 1.0, "R1": 1.0, "R2": 0.99, "R3": 0.95, "R4": 0.95, "R6": 0.95, "CONTENT": 0.95, "FAX": 0.85, "LAB": 0.95, "INVOICE": 0.95, "INDEX": 0.95, "R1E": 1.0}
NO_TEXT_RULES = ("R1", "R2")
MIN_TEXT_CHARS = 15
BLANK_WORD_MAX_CHARS = 30
BLANK_WORD = re.compile(r"\bblank\b", re.IGNORECASE)
PLACEHOLDER_MAX_WORDS = 25


# --- canon -----------------------------------------------------------------------


@dataclass(frozen=True)
class Group:
    context: str
    name: str
    weight: float
    cap: float
    subtype: str
    zone: str
    # Counted only on pages of this page-tag type ("visual"); "" = every page.
    document_type: str = ""


@dataclass(frozen=True)
class Canon:
    raw: dict[str, Any]
    groups: dict[tuple[str, str], Group]
    # Per context: one alternation of every plain term (longest first), one of the
    # line-start terms, and the regex patterns. Matched text -> (group, term).
    term_re: dict[str, Optional[re.Pattern[str]]]
    line_re: dict[str, Optional[re.Pattern[str]]]
    # The line-start terms found anywhere in a heading line (a line of at most
    # heading_words[context] words): 'Allergies and Adverse Reactions' counts 'allergies'.
    heading_re: dict[str, Optional[re.Pattern[str]]]
    heading_words: dict[str, int]
    term_of: dict[str, dict[str, tuple[str, str]]]
    patterns: dict[str, list[tuple[str, re.Pattern[str]]]]
    thresholds: dict[str, float]
    ignore_lines: tuple[re.Pattern[str], ...]


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", text.strip().casefold())


def _term_pattern(term: str) -> str:
    return r"\s+".join(re.escape(word) for word in term.split())


def _alternation(terms: list[str], *, line_start: bool) -> Optional[re.Pattern[str]]:
    if not terms:
        return None
    body = "|".join(_term_pattern(t) for t in sorted(set(terms), key=len, reverse=True))
    if line_start:
        return re.compile(rf"^[ \t]*({body})[ \t]*(?=[:\-]|$)", re.IGNORECASE | re.MULTILINE)
    return re.compile(rf"(?<![a-z0-9])({body})(?![a-z0-9])", re.IGNORECASE)


def _build(data: dict[str, Any]) -> Canon:
    groups: dict[tuple[str, str], Group] = {}
    term_of: dict[str, dict[str, tuple[str, str]]] = {}
    term_re: dict[str, Optional[re.Pattern[str]]] = {}
    line_re: dict[str, Optional[re.Pattern[str]]] = {}
    heading_re: dict[str, Optional[re.Pattern[str]]] = {}
    heading_words: dict[str, int] = {}
    patterns: dict[str, list[tuple[str, re.Pattern[str]]]] = {}
    for context, by_name in data["contexts"].items():
        plain: list[str] = []
        starts: list[str] = []
        term_of[context] = {}
        patterns[context] = []
        for name, spec in by_name.items():
            groups[(context, name)] = Group(
                context=context,
                name=name,
                weight=float(spec["weight"]),
                cap=float(spec.get("cap", spec["weight"])),
                subtype=str(spec.get("subtype") or "Others"),
                zone=str(spec.get("zone") or "any"),
                document_type=str(spec.get("document_type") or ""),
            )
            for term in spec.get("terms") or []:
                term_of[context][_norm(term)] = (name, term)
                (starts if spec.get("line_start") else plain).append(term)
            if spec.get("line_start"):
                heading_words[context] = max(
                    heading_words.get(context, 0), int(spec.get("heading_line_max_words") or 0)
                )
            for pattern in spec.get("patterns") or []:
                patterns[context].append((name, re.compile(pattern, re.IGNORECASE | re.MULTILINE)))
        term_re[context] = _alternation(plain, line_start=False)
        line_re[context] = _alternation(starts, line_start=True)
        heading_re[context] = _alternation(starts, line_start=False) if heading_words.get(context) else None
    return Canon(
        raw=data,
        groups=groups,
        term_re=term_re,
        line_re=line_re,
        heading_re=heading_re,
        heading_words=heading_words,
        term_of=term_of,
        patterns=patterns,
        thresholds={k: float(v) for k, v in data["thresholds"].items()},
        ignore_lines=tuple(
            re.compile(p, re.IGNORECASE) for p in data["short_page"].get("ignore_line_patterns") or []
        ),
    )


_CANON: CanonFile[Canon] = CanonFile(CANON_DIR / "blank_junk_context_canon.json", _build)


def canon() -> Canon:
    return _CANON.get()


# --- page geometry ------------------------------------------------------------------


@dataclass(frozen=True)
class Line:
    text: str
    top: float  # fraction of the page height, 0 = top
    bottom: float


def text_area(words: list[dict[str, Any]], width: Any, height: Any) -> Optional[float]:
    """The share of the page inside the box round every OCR word (0-1), None when unknown."""
    try:
        w, h = float(width or 0), float(height or 0)
    except (TypeError, ValueError):
        return None
    xs: list[float] = []
    ys: list[float] = []
    for word in words or []:
        polygon = word.get("polygon") or []
        if len(polygon) < 8 or not str(word.get("content") or "").strip():
            continue
        xs += [float(v) for v in polygon[0::2]]
        ys += [float(v) for v in polygon[1::2]]
    if not xs or w <= 0 or h <= 0:
        return None
    area = (min(max(xs), w) - max(min(xs), 0.0)) * (min(max(ys), h) - max(min(ys), 0.0)) / (w * h)
    return round(max(0.0, min(1.0, area)), 4)


def lines_from_words(words: list[dict[str, Any]], height: float) -> list[Line]:
    """OCR word boxes (``{content, polygon}``, top-left origin) grouped into text lines."""
    boxes = []
    for word in words or []:
        polygon = word.get("polygon") or []
        text = str(word.get("content") or "").strip()
        if not text or len(polygon) < 8 or not height:
            continue
        ys = [float(v) for v in polygon[1::2]]
        xs = [float(v) for v in polygon[0::2]]
        boxes.append((min(ys), max(ys), min(xs), text))
    if not boxes:
        return []
    heights = sorted(b[1] - b[0] for b in boxes)
    half = max(heights[len(heights) // 2] / 2.0, 1.0)
    boxes.sort(key=lambda b: ((b[0] + b[1]) / 2.0, b[2]))
    rows: list[list[tuple[float, float, float, str]]] = []
    for box in boxes:
        centre = (box[0] + box[1]) / 2.0
        if rows and abs(centre - sum((b[0] + b[1]) / 2.0 for b in rows[-1]) / len(rows[-1])) <= half:
            rows[-1].append(box)
        else:
            rows.append([box])
    return [
        Line(
            text=" ".join(b[3] for b in sorted(row, key=lambda b: b[2])),
            top=min(b[0] for b in row) / height,
            bottom=max(b[1] for b in row) / height,
        )
        for row in rows
    ]


def content_bottom(lines: list[Line]) -> Optional[float]:
    """Where the page's content ends (fraction of height), footers and stamps left out."""
    prof = canon()
    footer = float(prof.raw["zones"]["footer_band"])
    kept = [
        line for line in lines
        if line.top < 1.0 - footer and not any(p.search(line.text.strip()) for p in prof.ignore_lines)
    ]
    return max((line.bottom for line in kept), default=None)


# --- keyword scoring ----------------------------------------------------------------


@dataclass
class Scores:
    clinical: float = 0.0
    junk: float = 0.0
    demographic: float = 0.0
    groups: dict[str, float] = field(default_factory=dict)  # "junk.invoice" -> score
    hits: dict[str, list[str]] = field(default_factory=dict)  # "junk.invoice" -> terms
    # Junk terms only the Tesseract text had (pass 2), counted in ``hits`` too.
    tesseract_only: dict[str, list[str]] = field(default_factory=dict)

    def group(self, context: str, name: str) -> float:
        return self.groups.get(f"{context}.{name}", 0.0)

    def best_junk_group(self) -> Optional[str]:
        """Highest-scoring junk group; a tie goes to the higher weight."""
        prof = canon()
        found = [
            (score, prof.groups[("junk", key.split(".", 1)[1])].weight, key.split(".", 1)[1])
            for key, score in self.groups.items()
            if key.startswith("junk.") and score > 0
        ]
        return max(found)[2] if found else None

    def to_dict(self) -> dict[str, Any]:
        return {
            "clinical": self.clinical,
            "junk": self.junk,
            "demographic": self.demographic,
            "junk_group": self.best_junk_group(),
            "hits": self.hits,
            **({"tesseract_only": self.tesseract_only} if self.tesseract_only else {}),
        }


def _spans(context: str, text: str) -> list[tuple[int, int, str, str]]:
    """(start, end, group, term) for every term and pattern hit of one context."""
    prof = canon()
    found: list[tuple[int, int, str, str]] = []
    for regex in (prof.term_re[context], prof.line_re[context]):
        if regex is None:
            continue
        for match in regex.finditer(text):
            entry = prof.term_of[context].get(_norm(match.group(1)))
            if entry:
                found.append((match.start(1), match.end(1), entry[0], entry[1]))
    # Heading lines: a short line containing a line-start term anywhere counts it.
    heading, max_words = prof.heading_re.get(context), prof.heading_words.get(context, 0)
    if heading is not None and max_words:
        offset = 0
        for line in text.split("\n"):
            if 0 < len(line.split()) <= max_words:
                for match in heading.finditer(line):
                    entry = prof.term_of[context].get(_norm(match.group(1)))
                    if entry:
                        found.append((offset + match.start(1), offset + match.end(1), entry[0], entry[1]))
            offset += len(line) + 1
    for name, pattern in prof.patterns[context]:
        for match in pattern.finditer(text):
            found.append((match.start(), match.end(), name, f"/{pattern.pattern}/"))
    return found


def _longest_first(spans: list[tuple[int, int, str, str]]) -> list[tuple[int, int, str, str]]:
    """Overlapping hits: the longest wins ('fax cover sheet' is not also 'fax cover')."""
    kept: list[tuple[int, int, str, str]] = []
    for span in sorted(spans, key=lambda s: (-(s[1] - s[0]), s[0])):
        if all(span[1] <= k[0] or span[0] >= k[1] for k in kept):
            kept.append(span)
    return kept


def score_text(
    text: str,
    lines: Optional[list[Line]] = None,
    also_junk: Optional[str] = None,
    document_type: str = "",
) -> Scores:
    """Weight x unique hits per group, capped; summed per context (BLANK_JUNK_LOGIC §2.1).

    With ``lines`` (pass 2), a junk term in the header or footer band counts only when the
    body has a junk hit too.

    ``also_junk`` (pass 2: the page's Tesseract text) adds the junk terms the final OCR
    missed, such as a vendor name in a logo or banner ('Optum'), as body hits. Clinical
    and demographic scores read ``text`` alone.

    A group with a ``document_type`` (id_card: "visual") counts only on pages of that
    page-tag type.
    """
    prof = canon()
    out = Scores()
    zones = prof.raw["zones"]
    header, footer = float(zones["header_band"]), float(zones["footer_band"])
    for context in ("clinical", "junk", "demographic"):
        if lines:
            unique: dict[str, set[str]] = {}
            edge: dict[str, set[str]] = {}
            body_junk = False
            for line in lines:
                at_edge = line.top < header or line.bottom > 1.0 - footer
                for _s, _e, name, term in _longest_first(_spans(context, line.text)):
                    target = edge if (context == "junk" and at_edge) else unique
                    target.setdefault(name, set()).add(term)
                    if context == "junk" and not at_edge:
                        body_junk = True
            if body_junk:
                for name, terms in edge.items():
                    unique.setdefault(name, set()).update(terms)
        else:
            unique = {}
            for _s, _e, name, term in _longest_first(_spans(context, text)):
                unique.setdefault(name, set()).add(term)
        if context == "junk" and also_junk:
            for _s, _e, name, term in _longest_first(_spans(context, also_junk)):
                if term not in unique.get(name, set()):
                    unique.setdefault(name, set()).add(term)
                    out.tesseract_only.setdefault(f"junk.{name}", []).append(term)
            for key in out.tesseract_only:
                out.tesseract_only[key] = sorted(set(out.tesseract_only[key]))
        total = 0.0
        for name, terms in unique.items():
            group = prof.groups[(context, name)]
            if group.document_type and group.document_type != document_type:
                continue
            score = min(group.weight * len(terms), group.cap)
            out.groups[f"{context}.{name}"] = score
            out.hits[f"{context}.{name}"] = sorted(terms)
            total += score
        setattr(out, context, total)
    return out


# --- DistilBERT ------------------------------------------------------------------------


def bucket(labels: list[str], probs: list[float]) -> tuple[float, float, str]:
    """(p_keep, p_junk, top junk label): p_junk = the JUNK_* labels only. BLANK is not junk
    (2026-11-04, user: as the teammate's service counts it); see blank_probability."""
    p_keep = p_junk = 0.0
    best: tuple[float, str] = (-1.0, "")
    for label, p in zip(labels, probs):
        p = max(0.0, float(p))
        if label.startswith("KEEP"):
            p_keep += p
        elif label.startswith("JUNK"):
            p_junk += p
            if p > best[0]:
                best = (p, label)
    return p_keep, p_junk, best[1]


def blank_probability(labels: list[str], probs: list[float]) -> float:
    """The BLANK label's probability (kept apart from p_junk since 2026-11-04)."""
    return sum(max(0.0, float(p)) for label, p in zip(labels, probs) if label.startswith("BLANK"))


# --- the decision --------------------------------------------------------------------


@dataclass
class PageInputs:
    text: str
    pass_no: int
    lines: Optional[list[Line]] = None  # pass 2 word boxes, as lines
    content_bottom: Optional[float] = None  # where the content ends (share of height); pass 2
    bert: Optional[dict[str, Any]] = None  # {"p_keep", "p_junk", "top_junk_label"}
    document_type: str = ""  # page-tag model: printed / handwritten / form / visual / ...
    page_tags: bool = False  # the page-tag model wrote document_type
    hw_area_pct: Optional[float] = None
    # Pass 1 (2026-11-28, user): the page image measured for EB -- {"top": text lines in the header
    # band, "bottom": in the footer band, "body_ink": ink between them}; None when not measured.
    edge_lines: Optional[dict[str, Any]] = None
    signed: bool = False  # Electronic Signature present (kv_extract, provider_signature.csv)
    # kv_extract found the member's name on the page (extraction.json "name"): the card rule's name.
    member_name_found: bool = False
    # The page's Electronic Signature repeats in the same spot (region + sentence / signer) on the previous / next
    # non-blank page: a stamp, not its own signing (stage._classify, 2026-11-15).
    neighbour_signed: bool = False
    signature_known: bool = False  # the KV signature output was there to read
    # 2026-11-29 (user): the patient signed the page (stage.patient_signed: a sign-off line naming
    # the member); ``signed`` is set with it. The phrase, for the record.
    patient_signed: Optional[str] = None
    provider: bool = False  # provider details extracted (kv_extract's provider name / credentials); pass 2
    no_ink: bool = False  # the HW stage found no ink (blank_page / faint_marks_only)
    # The short page's outcome (stage._classify): {"code": CODE_* or None (to the classifier),
    # "rule": "S1".., "why": "..."}; None when the page is not short.
    short_verdict: Optional[dict[str, Any]] = None
    frame: Optional[dict[str, Any]] = None  # 2026-12-30: stage.frame_split (own lines in memory; never written)
    # kv_extract's provider on the page: (region, name words), for the short page's S3.
    # (region, name words, box centre or None): stage.provider_spots.
    provider_spot: Optional[tuple] = None
    # The previous and the next page are Progress Note pages (2+ note sections each; stage).
    flanked_by_notes: bool = False
    # A barcode on the page image (zxing-cpp format name), read for card candidates.
    barcode: Optional[str] = None
    body_ink: Optional[bool] = None  # ink below the short-page band; None = not measured
    body_ink_fraction: Optional[float] = None  # the share of that band that is ink
    # Pass 2: the page's Tesseract text, read for junk terms only (score_text also_junk).
    prelim_text: str = ""
    # Pass 2: the page's section headers (stage 6, in the Final OCR JSON), for the fax rule.
    headings: tuple[str, ...] = ()
    # Pass 2: the canon names stage 6 matched those headers to (matched_canonical).
    header_canon: tuple[str, ...] = ()
    # Pass 2: the share of the page inside the box round every OCR word (the card rule).
    text_area: Optional[float] = None
    # Pass 2: Final OCR 1 (Docling) markdown, for its tables (the invoice rule, 2026-11-14).
    final1_text: str = ""
    # Pass 2: the page's OCR match rate (routing: three engines, else Docling vs Tesseract), for
    # the confidence (evidence.py, 2026-11-21); None when not measured.
    ocr_match_rate: Optional[float] = None


@dataclass
class Verdict:
    code: int
    confidence: float
    rule: str
    reason: str
    votes: dict[str, Any] = field(default_factory=dict)
    # The rule-strength value the confidence was before 2026-11-14 (rule_strength): kept as the
    # weight continuity gives a junk run, so the new confidences change no decision.
    strength: Optional[float] = None

    @property
    def is_junk(self) -> bool:
        return self.code not in (CODE_MAIN, CODE_BLANK)


def _word_count(text: str) -> int:
    return len(re.findall(r"[A-Za-z0-9]+", text or ""))


def visual_max_words() -> int:
    return int(canon().raw["visual"].get("max_words", 20))


def is_visual(document_type: str, words: int) -> bool:
    """Visual = the page-tag model says visual AND the page has fewer than ``max_words``
    words (canon ``visual.max_words``, 20). A visual page with more text is judged like
    any other page."""
    return document_type == "visual" and words < visual_max_words()


def text_is_visual(document_type: str, text: Optional[str]) -> bool:
    return is_visual(document_type, _word_count(text or ""))


def _junk_code(subtype: str) -> int:
    return SUBTYPE_CODE.get(subtype, CODE_OTHERS)


def signature_keeps(signed: bool, p_junk: Optional[float], neighbour_signed: bool = False,
                    patient_signed: Optional[str] = None) -> bool:
    """THE signature condition, used everywhere a signature saves a page, on every page:
    kv_extract found an Electronic Signature on it, it is not repeated in the same spot on the previous
    / next non-blank page (2026-11-15, user; was "the previous and next pages have none"), AND the
    model's raw p(junk) is below ``distilbert.signature_overruled_above`` (0.95; 2026-11-07).
    Signature words in the text never count. No model score (None) leaves the signature standing.
    2026-12-01 (user): a page the patient signed (``patient_signed``: a sign-off line naming the
    member) keeps whatever the model says and even when the next / previous page is signed the same
    way (each page of a consent packet is signed)."""
    if patient_signed:
        return True
    if not signed or neighbour_signed:
        return False
    return p_junk is None or float(p_junk) < _thresholds()["signature_overruled_above"]


_SIGN_OFF_CACHE: dict[tuple[str, ...], re.Pattern[str]] = {}


def signed_undo_canon() -> dict[str, Any]:
    """canon ``signed_undo`` (2026-11-29, user): the sign-off phrases, the handwriting share that
    counts as a handwritten region, and U1's confidence."""
    return canon().raw.get("signed_undo") or {}


def sign_off_pattern() -> re.Pattern[str]:
    """The canon sign-off phrases as one regex: whole words, any spacing / hyphen between words."""
    phrases = tuple(str(p) for p in signed_undo_canon().get("phrases") or ())
    if phrases not in _SIGN_OFF_CACHE:
        parts = sorted({r"[\s\-]*".join(re.escape(w) for w in re.split(r"[\s\-]+", p.strip()) if w)
                        for p in phrases if p.strip()}, key=len, reverse=True)
        _SIGN_OFF_CACHE[phrases] = re.compile(
            rf"(?<![A-Za-z])(?:{'|'.join(parts)})(?![A-Za-z])" if parts else r"(?!x)x", re.IGNORECASE)
    return _SIGN_OFF_CACHE[phrases]


def sign_off_word(text: Optional[str]) -> Optional[str]:
    """The first sign-off phrase in ``text`` (signed, signature, attested by ...), else None."""
    found = sign_off_pattern().search(text or "")
    return found.group(0) if found else None


def handwriting_found(hw_area_pct: Optional[float]) -> bool:
    """Stage 1 measured a handwritten region on the page (canon signed_undo.min_hw_area_pct)."""
    limit = float(signed_undo_canon().get("min_hw_area_pct", 0.0))
    return hw_area_pct is not None and float(hw_area_pct) > limit


def page_p_junk(inputs: "PageInputs") -> Optional[float]:
    """The raw p(junk) of a page's model scores, None when the model did not run."""
    return float(inputs.bert["p_junk"]) if inputs.bert else None


def _thresholds() -> dict[str, float]:
    cfg = canon().raw.get("distilbert", {})
    return {
        "pass1_final_keep_above": float(cfg.get("pass1_final_keep_above", 0.95)),
        "pass1_final_junk_above": float(cfg.get("pass1_final_junk_above", 0.95)),
        "junk_at": float(cfg.get("junk_at", 0.70)),
        "review_junk_at": float(cfg.get("review_junk_at", 0.70)),
        "signature_overruled_above": float(cfg.get("signature_overruled_above", 0.95)),
    }


def _short_page(inputs: PageInputs, p_keep: Optional[float], votes: dict[str, Any]) -> Optional[str]:
    """R6's reason when the page is short and empty below, else None; records
    ``votes.short_page`` either way. Not measured (no word boxes, unreadable image) never
    fires; nor does a page DistilBERT is sure to keep (p(keep) > ``skip_keep_above``)."""
    cfg = canon().raw["short_page"]
    top = float(canon().raw["zones"]["header_band"])
    if inputs.content_bottom is None:
        votes["short_page"] = "no_geometry"
        return None
    info: dict[str, Any] = {"content_bottom": round(inputs.content_bottom, 4)}
    votes["short_page"] = info
    if inputs.content_bottom > top:
        return None
    limit = float(cfg["body_ink_max_fraction"])
    info.update(
        ink="not_measured" if inputs.body_ink is None else inputs.body_ink,
        ink_fraction=inputs.body_ink_fraction,
        ink_limit=limit,
    )
    if inputs.body_ink is None or inputs.body_ink:
        return None
    keep_above = float(cfg.get("skip_keep_above", 0.9))
    if p_keep is not None and p_keep > keep_above:
        info["skipped"] = f"DistilBERT p(keep) {p_keep:.3f} > {keep_above}"
        return None
    return (
        f"R6 short page: content ends at {inputs.content_bottom:.1%} <= {top:.0%}, "
        f"ink below {inputs.body_ink_fraction or 0:.2%} < {limit:.1%} -> Junk / Cover Page"
    )


# The junk verdicts KEEP_VETO_AT can overrule (2026-11-19, user: "just Fax / Cover").
KEEP_VETO_CODES = frozenset({CODE_LETTER_FAX, CODE_COVER_PAGE})


def rule_flips_model(code: int, p_keep: Optional[float], p_junk: Optional[float],
                     p_blank: Optional[float]) -> bool:
    """Does a rule's verdict go against DistilBERT's top class, Keep vs Junk / Blank? (Junk vs
    Blank is not a flip.) False without the model."""
    if p_keep is None or p_junk is None:
        return False
    model_keeps = float(p_keep) >= max(float(p_junk), float(p_blank or 0.0))
    return model_keeps != (code == CODE_MAIN)


# A Junk / Cover Page verdict on a page with more words than this is Junk / Others (2026-11-21).
COVER_MAX_PAGE_WORDS = 20


def keep_veto_at() -> float:
    """DistilBERT's p(keep) at or above which no rule junks a page that is not short (canon
    ``keep_veto_at``, 0.99; 2026-11-19, user)."""
    return float(canon().raw.get("keep_veto_at", 0.99))


def verdict_confidence(code: int, p_keep: Optional[float], p_junk: Optional[float],
                       p_blank: Optional[float] = None, *, model_class: Optional[str] = None) -> float:
    """How sure the verdict is (2026-11-19, user: "make it real", was flipped 0.30 when the model's
    top class was another): the model's raw probability for the verdict's class -- Main
    p(keep), Blank p(blank), Junk p(junk) -- whichever rule decided; ``confidence.backup`` only
    without the model. ``model_class`` names the class the verdict stands for when it is not the
    code's own (an Invoice kept Main is the model's junk call; the service's Blank filed Junk /
    Others is its blank call)."""
    if p_keep is None or p_junk is None:
        return conf.backup()
    probs = {"keep": float(p_keep), "junk": float(p_junk), "blank": float(p_blank or 0.0)}
    mine = model_class or ("keep" if code == CODE_MAIN else "blank" if code == CODE_BLANK else "junk")
    return conf.chosen(probs[mine], module="blank_junk")


def rule_strength(code: int, rule: str, p_keep: Optional[float], p_junk: Optional[float]) -> float:
    """A rule's verdict confidence before 2026-11-14, kept as ``Verdict.strength`` (the
    junk-run weight continuity reads). R1-R2 (no text to read): the rule's strength. R4 / R6: DistilBERT's probability for the verdict (p(keep) for
    Main, p(junk) otherwise) lifted by the rule's strength, times ``keywords_disagree``
    when DistilBERT itself says the other side (>= 0.5); without DistilBERT the strength
    times ``no_model``."""
    strength = RULE_SUPPORT.get(rule, 0.5)
    if rule in NO_TEXT_RULES:
        return conf.score(strength, module="blank_junk")
    p = p_keep if code == CODE_MAIN else p_junk
    other = p_junk if code == CODE_MAIN else p_keep
    if p is None:
        return conf.score(strength, "no_model", module="blank_junk")
    return conf.score(conf.backed(p, strength), "keywords_disagree" if (other or 0.0) >= 0.5 else "",
                      module="blank_junk")


def rule_confidence(code: int, rule: str, p_keep: Optional[float], p_junk: Optional[float],
                    p_blank: Optional[float] = None) -> float:
    """A rule's verdict confidence (2026-11-14): ``verdict_confidence``; an Invoice kept
    Main is the model's junk call (p(junk))."""
    return verdict_confidence(code, p_keep, p_junk, p_blank, model_class="junk" if code == CODE_INVOICE else None)


# A cover mark on a page of fewer than COVER_MAX_WORDS words is a cover page, both passes
# (2026-11-05, user; 2026-11-08, user: under 10 words, was 5). "End of Report" on a page of
# fewer than COVER_MAX_WORDS words is its own rule (R1E), right after.
# 2026-12-16 (user: "Word Copia means what in Spanish? Add that to cover page words"): "copia" is "copy" ("Copia de
# Expediente Medico" = "Copy of Medical Record", a Spanish chart's cover). Alone it counts only on a page of fewer than
# COVER_MAX_WORDS words: every page of such a chart has "es copia fiel" in its certification footer.
COVER_MARKS = frozenset({"accept", "accepted", "unaccept", "unaccepted", "cover", "copia"})
COVER_MAX_WORDS = 10
# Pass 2 rule 7: the service's JUNK stands only while the raw p(keep) is below this.
JUNK_UNLESS_KEEP_AT = 0.99


def _cover_mark(text: str) -> Optional[str]:
    """The cover mark on a page of fewer than COVER_MAX_WORDS words, else None."""
    if _word_count(text) >= COVER_MAX_WORDS:
        return None
    return next((w for w in re.findall(r"[A-Za-z]+", text or "") if w.casefold() in COVER_MARKS), None)


def header_only(inputs: PageInputs) -> bool:
    """Pass 2: the page's content ends in the top header band and the band below is measured
    free of ink. Not measured (no word boxes, no image) is never header-only."""
    if inputs.content_bottom is None or inputs.body_ink is not False:
        return False
    return inputs.content_bottom <= float(canon().raw["zones"]["header_band"])


EDGE_BLANK_MAX_TEXT_LINES = 4  # EB: Tesseract lines (a header may break in two); the image decides


def edge_line_blank(inputs: "PageInputs", text: str) -> Optional[str]:
    """EB (2026-11-28, user): the page image has at most one text line in the header band and at
    most one in the footer band, at least one in all, no ink between them, the Tesseract text is a
    few lines at most and names no credential. Returns a short description, else None."""
    edge = inputs.edge_lines or {}
    if not edge or edge.get("body_ink") is not False:
        return None
    top, bottom = int(edge.get("top") or 0), int(edge.get("bottom") or 0)
    if top > 1 or bottom > 1 or top + bottom == 0:
        return None
    lines = [line for line in (text or "").splitlines() if line.strip()]
    if len(lines) > EDGE_BLANK_MAX_TEXT_LINES or CREDENTIAL.search(text or ""):
        return None
    # 2026-12-20 (user: 67994164_56071661 page 19, "Electronically signed on 7/28/2025 ... by ..." at the top, blanked:
    # "signed in this - how blanked?"): a signed page is never Blank here.
    if inputs.signed or inputs.provider or SIGNED_LINE.search(text or ""):
        return None
    return f"{top} line at the top, {bottom} at the bottom, nothing between"


SIGNED_LINE = re.compile(r"(?i)\b(?:electronically\s+signed|e-?signed|digitally\s+signed|signed\s+(?:by|on)|signature\s*:)")


SIGNATURE_LOG = re.compile(r"(?<![A-Za-z])signature\s*logs?(?![A-Za-z])", re.IGNORECASE)
SIGNATURE_LOG_TOP_LINES = 8  # the header: the page's first non-empty lines


def signature_log_header(text: str, headings: Any = ()) -> Optional[str]:
    """The "Signature Log" header (a section header, or one of the page's first lines), else None."""
    for heading in headings or ():
        if SIGNATURE_LOG.search(str(heading or "")):
            return str(heading).strip()
    top = [line.strip() for line in (text or "").splitlines() if line.strip()][:SIGNATURE_LOG_TOP_LINES]
    return next((line for line in top if SIGNATURE_LOG.search(line)), None)


def signature_log_kept(inputs: "PageInputs") -> Optional[str]:
    """2026-11-28 (user): why the page is a filled Signature Log -- its header says Signature Log
    and its handwriting is Medium or High (>= SIGNATURE_LOG_MIN_HW_PCT) -- else None. An empty
    log (Low / Negligible handwriting) is left to the other rules."""
    if inputs.hw_area_pct is None or inputs.hw_area_pct < SIGNATURE_LOG_MIN_HW_PCT:
        return None
    header = signature_log_header(inputs.text, inputs.headings)
    if header is None:
        return None
    return f"'{header[:60]}' header, {inputs.hw_area_pct:g}% handwritten >= {SIGNATURE_LOG_MIN_HW_PCT:g}%"


def _line_snip(line: str, size: int = 80) -> str:
    line = " ".join((line or "").split())
    return line if len(line) <= size else line[: size - 1] + "…"


def page_stats(inputs: PageInputs, text: str, words: int, chars: int, visual: bool) -> dict[str, Any]:
    """The page's numbers for blank_junk.json (2026-11-28, user): ink, text, its first and last
    lines, handwriting, page type, signature / provider."""
    lines = [line for line in (text or "").splitlines() if line.strip()]
    return {
        "document_type": inputs.document_type or None,
        "visual": visual,
        "handwritten_area_pct": inputs.hw_area_pct,
        "ink": {
            "no_ink": inputs.no_ink,
            "body_ink": inputs.body_ink,
            "body_ink_fraction": inputs.body_ink_fraction,
            "edge_lines": inputs.edge_lines,
        },
        "text": {
            "characters": chars,
            "words": words,
            "lines": len(lines),
            "text_area_pct": None if inputs.text_area is None else round(100 * float(inputs.text_area), 1),
            "content_ends_at_pct": None if inputs.content_bottom is None else round(100 * float(inputs.content_bottom), 1),
            "first_line": _line_snip(lines[0]) if lines else "",
            "last_line": _line_snip(lines[-1]) if lines else "",
            "headings": list(inputs.headings or ())[:10],
        },
        "signed": inputs.signed,
        "neighbour_signed": inputs.neighbour_signed,
        "provider": inputs.provider,
        "member_name_found": inputs.member_name_found,
        "ocr_match_rate": inputs.ocr_match_rate,
    }


# 2026-11-28 (user): the checks by ID, grouped and routed. Pass 1: R1 Blank, R2 Junk, R0. Pass 2:
# Common (R1a-c, R1e-f / R2 again on handwritten / Low pages, R3 Signature Log, R4 hard junk), then ONE route --
# Short (S1-S15), Visual (V1-V2) or General (G1-G8) -- and Others (O1-O4) where a route did not decide.
CHECK_NAMES = {
    "R1a": "no ink", "R1b": "stage-1 blank, no text", "R1c": "no text", "R1d": "one line at the top / bottom",
    "R1e": "the word 'blank'", "R1f": "'intentionally left blank'",
    "R2a": "cover mark", "R2b": "End of Report", "R2c": "tiny page (now S16)",
    "R2v": "visual page with no OCR text",
    "R3": "Signature Log",
    "R4a": "Financials heading", "R4b": "retrieval cover sheet", "R4c": "model p(blank) > 98%",
    "R4d": "contents page", "R4e": "fax cover sheet", "R4f": "medical records request letter (2026-12-15)",
    "R4g": "note not downloaded placeholder, signed or not (2026-12-16)",
    "R4h": "'Copia de Expediente' records-copy cover (2026-12-16)",
    "R4i": "EMR document cover: content on the following page / document fields / Scanned Documents (2026-12-20)",
    "R4j": "records vendor's release page (2026-12-30): Junk / Record Request/Transmittal",
    "R4k": "covering / transmittal letter, no clinical content (2026-12-30): Junk / Letter/Fax",
    "RB": "short page, model p(blank) over 99.5%: Blank",
    "R4l": "only a print stamp, 'Printed by <provider>' (2026-12-30): Junk / Others",
    "R4m": "a section bar (2 own lines, 6 words or fewer) under the running header (2026-12-30): Junk / Cover Page",
    "S": "short page: the Short route",
    "S1": "document cover sheet", "S2": "End of Report", "S3": "next-page pointer",
    "S4": "header / footer only, 1-2 lines (Blank)", "S5": "running header / footer only",
    "S6": "every line on a neighbour", "S7": "carries the previous section", "S8": "carries a signature",
    "S9": "note header + words", "S10": "fax routing", "S11": "signature / provider of its own",
    "S12": "measurements / doses", "S13": "same words as a neighbour", "S14": "words of its own",
    "S15": "5+ own words: to the model", "S16": "tiny page (under 15 characters, no date / provider)",
    "S17": "header plus a title (S-A9)",
    "S18": "its own lines repeated as a block on a neighbour (S-W5)",
    "S19": "care timeline carried over (2026-12-13): Main",
    "S20a": "records-retrieval sheet (2026-12-14): Junk / Cover Page",
    "S20b": "placeholder for a note not in the chart (2026-12-15): Junk / Others",
    "S20c": "records vendor's page (2026-12-15) or release page (2026-12-30): Junk / Record Request/Transmittal",
    "S22": "covering / transmittal letter, no clinical content (2026-12-30): Junk / Letter/Fax",
    "S23": "only a print stamp, 'Printed by <provider>' (2026-12-30): Junk / Others",
    "S21": "a note / report title box over a blank page, unsigned (2026-12-16): Junk / Cover Page, then the LLM",
    "V1": "card", "V2": "visual, under 20 words: fax routing / stamp / barcode only -> Junk / Others (2026-12-30), "
                        "else keep (the card check asks the LLM)",
    "V3": "visual, under 20 words: picture content (a tracing, measurements, a report title) -> Main, not asked (2026-12-31)",
    "V6": "visual, under 20 words, anything else -> Main, asked bj.visual_unsure (2026-12-31)",
    "G1": "card (visual-typed page or strong evidence)", "G2": "handwriting > 30%", "G3": "signature",
    "G3a": "Document Information + Legal Authenticator / Encounter Providers + encounter date (2026-12-30)",
    "G4": "lab result", "G5": "medication list", "G6": "clinical content", "G7": "card", "G8": "fax header, unsigned",
    "O1": "model classifier", "O2": "invoice kept (Page Type Invoice)", "O3": "model p(keep) >= 99% veto",
    "O4": "LLM judge",
}
# 2026-12-06 (user; Overview stage 6): one pass -- pass 1's rules (R1a-R1f, R2v, R2a, R2b) run inside it.
PASS2_COMMON = ("R1a", "R1b", "R1c", "R2v", "R1d", "R1e", "R1f", "R2a", "R2b", "R3", "R4a", "R4b", "R4c", "R4d", "R4e",
                "R4j", "R4k", "R4l", "R4m", "R4f", "R4g", "R4h", "R4i")
PASS2_ROUTES = {"short": ("S",), "visual": ("V1", "V3", "V2", "V6"), "general": ("G1", "G2", "G3", "G3a", "G4", "G5", "G6", "G7", "G8"),
                "others": ("O1",)}
PASS2_CHECKS = (PASS2_COMMON + PASS2_ROUTES["short"] + PASS2_ROUTES["visual"] + PASS2_ROUTES["general"]
                + PASS2_ROUTES["others"])
# The Short route's checks in the order they run (stage.SHORT_ORDER, then S15 "to the model").
SHORT_CHECKS = ("S4", "S5", "S6", "S17", "S1", "S2", "S3", "S11", "S12", "S7", "S8", "S9", "S10", "S13", "S18", "S16", "S14", "S15")
# Old tags (still passed to ``ruled`` for the strength) -> the ID shown when no step is open.
RULE_IDS = {"KEEP99": "O3", "LLM": "O4", "INVOICE": "O2", "R5": "O1"}
KEEP99_ID = "O3"
INVOICE_ID = "O2"
LLM_ID = "O4"
# The short page's old names -> IDs (stage.short_verdict).
SHORT_IDS = {"SC": "S1", "SE": "S2", "SN": "S3", "SB": "S4", "SH": "S5", "SR": "S6", "S1": "S7", "S1S": "S8",
             "S2": "S9", "SF": "S10", "S3": "S11", "S4": "S12", "S5": "S13", "S6": "S14", "S7": "S15",
             "ST": "S19", "SVa": "S20a", "SVb": "S20b", "SVc": "S20c", "SX": "S21", "SL": "S22", "SP": "S23"}


# 2026-12-01 (user): the pass-1 rule (and reason tag) for a Visual page with no OCR text.
VISUAL_NO_TEXT_RULE = "R2v"


def check_label(check_id: str) -> str:
    return f"{check_id} {CHECK_NAMES.get(check_id, '')}".strip()


def decide(inputs: PageInputs) -> Verdict:
    """The page's verdict (2026-11-04, user: the simplified ladder; first rule that fires wins).

    Pass 1 (Tesseract, rules only): Blank (no ink / stage 1 blank / no text / 'blank'),
    'intentionally left blank' -> Blank, a cover mark in < 10 words -> Junk / Cover Page,
    End of Report in < 10 words -> Junk / Cover Page, < 15 characters
    -> Junk / Others; anything else waits for the Final OCR and pass 2.

    Pass 2 (final OCR + the teammate's PageClassifierService; p(keep) / p(junk) / p(blank)
    are the raw model numbers, the flag is the service's decision): the blank rules, card ->
    Junk / Cards, visual < 20 words -> Main, > 30% handwritten -> Main, signed -> Main unless
    raw p(junk) > 0.95, fax in the section headers and unsigned -> Junk / Letter/Fax, then the
    service: JUNK with raw p(keep) < 0.99 -> Junk / its subtype, BLANK -> Blank, else Main.
    The short page contained in a nearby page is applied after, in stage._classify."""
    prof = canon()
    t = _thresholds()
    text = inputs.text or ""
    words = _word_count(text)
    # 2026-12-06 (user; Overview stage 6): one pass on the final text (stored as pass 2).
    lines = inputs.lines
    # Read only for the placeholder and card wording; nothing is voted.
    scores = score_text(text, lines, inputs.prelim_text, inputs.document_type)
    visual = is_visual(inputs.document_type, words)
    bert = inputs.bert
    p_junk = float(bert["p_junk"]) if bert else None
    p_keep = float(bert["p_keep"]) if bert else None
    p_blank = float(bert.get("p_blank") or 0.0) if bert else None
    service = (bert or {}).get("service")
    votes: dict[str, Any] = {
        "pass": inputs.pass_no,
        "bert": (
            {"p_keep": round(p_keep, 4), "p_junk": round(p_junk, 4),
             "p_blank": round(float(bert.get("p_blank") or 0.0), 4), "label": (bert or {}).get("top_junk_label") or ""}
            if bert else {"note": "unavailable"}
        ),
        "service": service or "none",
        "visual_source": "page_tags" if inputs.page_tags else "none",
        "signature_source": "kv_extract" if inputs.signature_known else "kv_extract_missing",
        "hw_area": inputs.hw_area_pct if inputs.hw_area_pct is not None else "none",
    }
    # 2026-12-01 (user, card near-miss report): every page with any card word gets a card profile
    # -- the groups, gates and numbers the card rule saw (no page text) and whether the rule runs on
    # this page at all (its page type, not a short page). Measured only: it decides nothing.
    seen = detect_card(text, text_area=inputs.text_area, visual=inputs.document_type == "visual",
                       name_found=inputs.member_name_found, barcode=inputs.barcode).profile
    if seen:
        votes["card_profile"] = {**seen, "document_type": inputs.document_type or "",
                                 "rule_runs": inputs.document_type in CARD_DOCUMENT_TYPES and not inputs.short_verdict}
    if inputs.document_type == "visual" and not visual:
        votes["visual"] = f"document_type visual, but {words} words >= {visual_max_words()}: not Visual"
    # 2026-11-28 (user): every check in order -- "no", "fired: ..." -- and the page's numbers, for
    # blank_junk.json (stage._write_votes); a check after the one that fired is not reached.
    checks: list[dict[str, Any]] = []
    votes["checks"] = checks

    def step(name: str) -> None:
        if checks and checks[-1]["result"] == "checking":
            checks[-1]["result"] = "no"
        checks.append({"check": name, "result": "checking"})


    def ruled(code: int, rule: str, reason: str, strength: Optional[float] = None,
              confidence: Optional[float] = None, margin: Optional[float] = None,
              support: Optional[dict[str, Optional[float]]] = None) -> Verdict:
        """``strength``: the pre-2026-11-14 value (rule_strength when None); ``confidence``:
        the new one (verdict_confidence when None). ``margin`` / ``support`` (2026-11-21, user):
        the rule's evidence -- with them, or when the rule goes against the model, the
        confidence is evidence.combine's (margin, support, OCR match rate, the model's p)."""
        # 2026-11-19 (user): on a page that is not short, a rule may file it Junk / Letter/Fax or
        # Junk / Cover Page only while DistilBERT's p(keep) is under KEEP_VETO_AT (99%): a page
        # the model is that sure of stays Main. Other junk rules, the no-text rules (R1, R2), the
        # short page's own rules and the classifier (R5) are not overruled.
        # 2026-11-28 (user): the verdict carries the check's ID (R1a, R4b, S5, G2, O1 ...); the old
        # tag (``rule``) still sets the strength, so the numbers are as before.
        rule_id = checks[-1]["check"] if checks and checks[-1]["result"] == "checking" else RULE_IDS.get(rule, rule)
        if rule_id == "S":  # the short route's own check decided (its ID, S1 ... S15)
            rule_id = rule
        if reason.startswith(SHORT_RULE):
            reason_out = reason
        else:
            plain = reason[len(rule):].lstrip(" :") if reason.startswith(rule) else reason
            reason_out = f"{rule_id}: {plain}"
        if checks and checks[-1]["result"] == "checking":
            checks[-1]["result"] = f"fired: {reason_out}"
        if (code in KEEP_VETO_CODES and rule not in NO_TEXT_RULES + ("R5", "COPY_COVER", "COVER_LETTER", "VENDOR_RELEASE", "PRINT_STAMP") and not inputs.short_verdict
                and p_keep is not None and p_keep >= keep_veto_at()):
            votes["keep_veto"] = f"{rule_id} -> {code}: p(keep) {p_keep:.2%} >= {keep_veto_at():.0%}"
            votes["rule"] = KEEP99_ID
            value = verdict_confidence(CODE_MAIN, p_keep, p_junk, p_blank)
            return Verdict(CODE_MAIN, float(value), KEEP99_ID,
                           f"{KEEP99_ID}: {rule_id} would junk it, but p(keep) {p_keep:.1%} >= {keep_veto_at():.0%} -> Main",
                           votes, strength=round(float(value), 4))
        # 2026-11-21 (user): a page of more than COVER_MAX_PAGE_WORDS words tagged Junk / Cover Page
        # is not a cover page: Junk / Others.
        # 2026-11-21 (user): the short page's own cover rules (SC cover sheet, SE End of Report) read
        # its own lines only; their header / footer words do not count.
        # 2026-12-16: the records-copy cover (R4h) is a cover whatever its certification footer adds.
        if code == CODE_COVER_PAGE and words > COVER_MAX_PAGE_WORDS and rule_id not in ("S1", "S2", "S21", "R4h"):
            votes["cover_to_others"] = f"{words} words > {COVER_MAX_PAGE_WORDS}"
            code = _junk_code("Others")
            reason_out = f"{reason_out}; {words} words, not a cover page -> Junk / Others"
        votes["rule"] = rule_id
        old = rule_strength(code, rule, p_keep, p_junk) if strength is None else strength
        # The classifier's own verdict (R5) is the model's p, never "a rule against the model".
        flips = confidence is None and rule != "R5" and rule_flips_model(code, p_keep, p_junk, p_blank)
        if flips:
            votes["flipped_model"] = True
        if confidence is None and (margin is not None or support or flips):
            # 2026-11-21 (user): no flat backup -- the rule's margin and support against the model's
            # p for the verdict (agreeing lifts it, disagreeing lowers it) and the OCR match rate.
            from modules.blank_junk import evidence

            model_class = "keep" if code == CODE_MAIN else "blank" if code == CODE_BLANK else "junk"
            confidence, votes["confidence_parts"] = evidence.combine(
                rule=rule_id, margin=margin, support=support, p_model=evidence.model_p(model_class, bert),
                ocr_rate=inputs.ocr_match_rate)
        value = verdict_confidence(code, p_keep, p_junk, p_blank) if confidence is None else confidence
        return Verdict(code, float(value), rule_id, reason_out, votes, strength=round(float(old), 4))

    def model_verdict(card: Any) -> Verdict:
        """The model's tier (O1): the service's flag, the protocol-keep overrule, the near-miss card,
        the invoice step. ``v2`` (2026-11-28, Blank / Junk v2): a BLANK top label on a page with
        text is set aside -- p(keep) against p(junk) decides, with review (Blank comes only from
        measurement)."""
        # 8. the classifier (the teammate's service), then the invoice post-processing.
        step("O1")
        votes["reached_classifier"] = True
        votes["route_to_others"] = votes.get("route") or "general"
        if service is None:
            votes["review_required"] = True
            return ruled(CODE_MAIN, "R5", "R5: page classifier unavailable -> Main (review)", conf.score(0.5, "degraded"),
                         confidence=conf.backup())
        why = _service_why(service)
        if service.get("review_required"):
            votes["review_required"] = True
        # 2026-11-21 (user): the service's protocol keep ("protocol_retain_*": a signature line, record
        # type words such as "Radiology reports") forces KEEP whatever the model says. Our own keeps
        # (signature, lab, medications, clinical content) ran above and passed on this page; with the
        # raw model at p(junk) >= signature_overruled_above (95%, the bar a signature already yields
        # to), the protocol keep does not keep it: the model's junk call stands.
        reason_tag = str(service.get("decision_reason") or "")
        if (service["flag"] == "KEEP" and reason_tag.startswith("protocol_retain") and p_junk is not None
                and p_junk >= t["signature_overruled_above"] and not (p_keep is not None and p_keep >= JUNK_UNLESS_KEEP_AT)):
            subtype = MODEL_SUBTYPE.get(str((bert or {}).get("top_junk_label") or ""), "Others")
            votes["protocol_keep_overruled"] = f"{reason_tag}, raw p(junk) {p_junk:.4f} >= {t['signature_overruled_above']}"
            verdict = ruled(_junk_code(subtype), "R5", f"R5 service {why}, but raw p(junk) {p_junk:.3f} >= "
                            f"{t['signature_overruled_above']}: the protocol keep is overruled -> Junk / {subtype}",
                            conf.score(p_junk))
            return _keep_invoice(verdict, inputs)
        if service["flag"] == "JUNK":
            if p_keep is not None and p_keep >= JUNK_UNLESS_KEEP_AT:
                return ruled(CODE_MAIN, "R5", f"R5 service {why}, but raw p(keep) {p_keep:.3f} >= {JUNK_UNLESS_KEEP_AT} -> Main")
            subtype = _service_subtype(service)
            # 2026-11-07 (user): a card is Junk / Cards, never Invoice: the card rule's near miss or the
            # service's insurance-ID tag says card. 2026-11-19 (user): a near miss only when nothing
            # but the card's own guards stopped it -- never a form, letter or note page (an
            # anesthesia note read as an invoice became Cards), never over the card length.
            near_card = (subtype == "Invoice" and card is not None and bool(card.card_type)
                         and not any(b.startswith(("form:", "letter / statement:", "too long")) for b in card.blocked_by)
                         and not note_content(inputs))
            if near_card and FACILITY_WORDS.search(text) and not card_word(text):
                near_card = False
                votes["card_not_kept"] = "care provider's page, no 'card' on it"
            if near_card or "INSURANCE_ID" in str(service.get("audit_tag") or ""):
                subtype = "Cards"
            verdict = ruled(_junk_code(subtype), "R5", f"R5 service {why} -> Junk / {subtype}",
                            conf.score(float(service["confidence"])))
            return _keep_invoice(verdict, inputs)
        if service["flag"] == "BLANK":
            votes["review_required"] = True
            votes["model_blank_on_text"] = f"top label BLANK, p(keep) {p_keep} vs p(junk) {p_junk}"
            if p_keep is not None and p_junk is not None and p_junk > p_keep:
                subtype = MODEL_SUBTYPE.get(str((bert or {}).get("top_junk_label") or ""), "Others")
                return ruled(_junk_code(subtype), "R5", f"R5 service {why}: BLANK set aside, p(junk) > p(keep) -> "
                             f"Junk / {subtype} (review)", conf.score(p_junk))
            return ruled(CODE_MAIN, "R5", f"R5 service {why}: BLANK set aside, p(keep) >= p(junk) -> Main (review)")
        if service["flag"] == "BLANK":
            # 2026-11-05 (user): the classifier's Blank is Junk / Others (Blank comes from R1 / R2).
            return ruled(_junk_code("Others"), "R5", f"R5 service {why} -> Junk / Others",
                         conf.score(float(service["confidence"])),
                         confidence=verdict_confidence(CODE_OTHERS, p_keep, p_junk, p_blank, model_class="blank"))
        return ruled(CODE_MAIN, "R5", f"R5 service {why} -> Main", conf.score(float(service["confidence"])))


    # ---- measured blanks: every pass (nothing to read, nothing missed).
    chars = len(re.sub(r"\s", "", text))
    votes["stats"] = page_stats(inputs, text, words, chars, visual)
    votes["empty"] = bool(inputs.no_ink or (not visual and chars == 0))
    votes["card_keywords"] = scores.hits.get(f"junk.{prof.raw['visual']['card_group']}", [])
    # 2026-11-20 (user): a page with a provider -- kv_extract accepted a provider name or
    # credentials row, or a name and a credential from the canon are in its text ("Roberto
    # Velasco MD") -- is never Blank, whatever stage 1 or the ink measure says.
    provider = "kv_extract provider" if inputs.provider else provider_in_text(text)
    if provider:
        votes["not_blank_provider"] = provider
    # 2026-11-20 (user): nor is a page with a date on it ("01/28/26 0443" under the header, which
    # OCR may read as the page's only 12 characters).
    dated = ANY_DATE.search(text or "")
    if dated and not provider:
        provider = f"date '{dated.group(0)}'"
        votes["not_blank_date"] = dated.group(0)
    step("R1a")
    if inputs.no_ink and not provider:
        return ruled(CODE_BLANK, "R1", "R1 blank: no ink", confidence=conf.measured())
    # Stage 1's Blank only when the OCR agrees: a page with text on it is not blank (2026-11-15).
    step("R1b")
    if inputs.document_type == "blank" and chars < MIN_TEXT_CHARS and not provider:
        return ruled(CODE_BLANK, "R1", "R1 blank: stage 1 page type blank", confidence=conf.measured())
    # 2026-11-20 (user): stage 1's Blank never blanks a page with text on it (the "header-only"
    # Blank of 2026-11-17 and the stage-1-Blank fallback are gone): the rules below decide.
    if inputs.document_type == "blank":
        votes["stage1_blank_overruled"] = f"{chars} characters of text"
    step("R1c")
    if not visual and chars == 0 and not provider:
        return ruled(CODE_BLANK, "R1", "R1 blank: no text", confidence=conf.measured())
    # 2026-12-01 (user): a page stage 1 typed Visual with no OCR text (no letter or digit in the final
    # text) is Junk / Others (pass 1 until 2026-12-06; the one pass since).
    step("R2v")
    if inputs.document_type == "visual" and not re.search(r"[A-Za-z0-9]", text) and not provider:
        return ruled(_junk_code("Others"), VISUAL_NO_TEXT_RULE,
                     f"{VISUAL_NO_TEXT_RULE} visual page with no OCR text -> Junk / Others", confidence=conf.measured())

    # ---- R1d (2026-11-28, user): a page with only one line at the top and / or one at the bottom
    # (a running header, a page number) and nothing between -> Blank. Two lines at an edge ("DME
    # Orders / None recorded.") is not.
    step("R1d")
    edge = edge_line_blank(inputs, text)
    if edge:
        votes["edge_lines"] = inputs.edge_lines
        return ruled(CODE_BLANK, "EB", f"EB blank: {edge} -> Blank", confidence=conf.measured())

    # ---- the sure text rules (pass 1's until 2026-12-06; the one pass runs them on every page, on
    # the final text). v2 guards (B3, B5, J1, J2): not visual, handwriting under 5%, no provider,
    # credential or Electronic Signature.
    v2_guarded = (visual or (inputs.hw_area_pct or 0.0) >= V2_TEXT_RULE_MAX_HW or inputs.provider
                         or inputs.signed or bool(CREDENTIAL.search(text)))
    if not v2_guarded:
        step("R1e")
        if not visual and chars < BLANK_WORD_MAX_CHARS and BLANK_WORD.search(text):
            return ruled(CODE_BLANK, "R1", f"R1 blank: the word 'blank' in < {BLANK_WORD_MAX_CHARS} characters",
                         confidence=conf.pass1_rule())
        step("R1f")
        if scores.group("junk", "placeholder") > 0 and words <= PLACEHOLDER_MAX_WORDS:
            return ruled(CODE_BLANK, "R2", "R2 placeholder ('intentionally left blank') -> Blank",
                         confidence=conf.pass1_rule())
        step("R2a")
        mark = _cover_mark(text)
        if mark is not None:
            return ruled(_junk_code("Cover Page"), "R1",
                         f"R1 cover mark '{mark}' on a page of < {COVER_MAX_WORDS} words -> Junk / Cover Page",
                         confidence=conf.pass1_rule())
        step("R2b")
        end = END_OF_REPORT.search(text) if _word_count(text) < V2_END_OF_REPORT_MAX_WORDS else None
        if end is not None:
            return ruled(_junk_code("Cover Page"), "R1E",
                         f"R1E '{end.group(0)}' on a page of < {V2_END_OF_REPORT_MAX_WORDS} words -> Junk / Cover Page", 1.0,
                         confidence=conf.pass1_rule())
        # The tiny page (was R2c) is the Short route's S16 (v2, 2026-11-29).

    # ---- Blank / Junk v2, pass 2 (2026-11-28, user; docs/specials/BLANK_JUNK_V2_LOGIC.md): the route
    # from the layout (Visual, Short, General), then one ladder -- tier 1 strong junk, tier 2 keeps,
    # tier 3 weak junk, tier 4 the model -- with one veto (p(keep) >= 0.99 turns a tier 1 / 3 junk
    # Main, review; not on short pages, not R4c), then the invoice evidence step.

    def veto(verdict: Verdict, tier: int) -> Verdict:
        if verdict.rule == KEEP99_ID:  # ruled() already vetoed it (Letter/Fax, Cover Page)
            votes["vetoed_by_model"] = votes.get("keep_veto")
            votes["review_required"] = True
            return verdict
        if verdict.code in (CODE_MAIN, CODE_BLANK):
            return verdict
        # 2026-12-21 (user: an MRO invoice for the records junked as a records request; a ChartRequest invoice
        # junked): a tier-1 junk rule (financial heading, retrieval cover, contents / record cover, fax cover,
        # records request, EMR cover) does not junk a page with invoice evidence -- it is the Invoice (Main, Page
        # Type Invoice), as on the model's path. A card is never an invoice.
        # 2026-12-23 (user): a tier-3 junk rule too (57031907_49151817 p2 junked as a Record Request).
        if tier in (1, 3) and verdict.code != CODE_CARDS:
            billed = invoice_evidence(verdict, inputs)
            if billed is not verdict:
                return billed
        if p_keep is not None and p_keep >= keep_veto_at():
            votes["vetoed_by_model"] = verdict.rule
            votes["review_required"] = True
            votes["rule"] = KEEP99_ID
            value = verdict_confidence(CODE_MAIN, p_keep, p_junk, p_blank)
            return Verdict(CODE_MAIN, float(value), KEEP99_ID,
                           f"{KEEP99_ID}: {verdict.rule} (tier {tier}) would junk it, but p(keep) {p_keep:.1%} >= "
                           f"{keep_veto_at():.0%} -> Main (review)", votes, strength=round(float(value), 4))
        return verdict

    def tier4(card_found: Any) -> Verdict:
        votes["tier"] = 4
        return invoice_evidence(model_verdict(card_found), inputs)

    card = (detect_card(text, headings=tuple(inputs.header_canon or inputs.headings or ()), text_area=inputs.text_area,
                        visual=inputs.document_type == "visual", name_found=inputs.member_name_found,
                        barcode=inputs.barcode)
            if inputs.document_type in CARD_DOCUMENT_TYPES and not inputs.short_verdict else None)
    found = card if card is not None and card.is_card else None
    # 2026-12-01 (user): group names and gate codes only -- no page text in staging.
    if card is not None and card.is_card:
        votes["card"] = {"type": card.card_type, "groups": card.profile.get("groups", [])}
    elif card is not None and card.blocked_by:
        votes["card_near_miss"] = {"type": card.card_type, "gates": card.profile.get("gates", [])}

    def card_junk(kind: str) -> Verdict:
        from modules.blank_junk import evidence

        return ruled(CODE_CARDS, "R3", f"R3 card: {found.card_type} ({', '.join(found.profile.get('groups') or []) or 'card words'}) -> Junk / Cards",
                     0.95, margin=evidence.past_cut(len(found.matched), 1, 4))

    # Visual route: a card, else a picture page (Main); the model is not asked.
    if visual:
        votes["route"] = "visual"
        # A filled Signature Log is kept on a visual page too (2026-11-28, user: both visual and not).
        step("R3")
        log = signature_log_kept(inputs)
        if log:
            votes["tier"] = 2
            votes["signature_log"] = log
            return ruled(CODE_MAIN, "SIGLOG", f"SIGLOG: {log}; {SIGNATURE_LOG_MARK} -> Main (Page Type "
                         f"{SIGNATURE_LOG_PAGE_TYPE} / {SIGNATURE_LOG_PAGE_SUBTYPE})", 1.0)
        step("V1")
        if found is not None:
            votes["tier"] = 1
            return veto(card_junk("visual"), 1)
        step("V3")
        # 2026-12-31 (user; Blank Junk target logic V3): picture content, before fax noise -- a tracing, measurements, a report title.
        picture = visual_picture_content(text)
        if picture:
            votes["tier"] = 2
            return ruled(CODE_MAIN, "V3", f"V3 picture content ({picture}) -> Main", 0.90)
        step("V2")
        # 2026-12-30 (user): a visual page under 20 words whose only words are fax routing ("To:", "Faxed on"), a
        # stamp or a barcode -> Junk / Others. Any other visual page with text goes to the card check (the LLM, B7).
        routing = visual_fax_only(text)
        if routing:
            votes["tier"] = 1
            return ruled(_junk_code("Others"), "VFAX", f"VFAX: visual page with only fax routing / a stamp ({routing}) -> "
                         "Junk / Others", 1.0, confidence=conf.pass1_rule())
        # V6: any other visual page is kept, and asked (llm_cases: bj.visual_unsure).
        step("V6")
        votes["tier"] = 2
        return ruled(CODE_MAIN, "R3V", f"R3V visual: under {visual_max_words()} words, not a card, no picture content "
                     "-> Main (the LLM is asked)", 0.90)

    # Short route: the short checks ran in their tiers (stage.short_verdict); no veto.
    short = inputs.short_verdict
    if short:
        votes["route"] = "short"
        step("R4a")
        heading = financial_heading(text, inputs.headings)
        if heading:
            votes["tier"] = 1
            return ruled(_junk_code("Others"), "RF", f"RF '{heading}' heading -> Junk / Others", 1.0)
        step("S")
        votes["short_page"] = short["why"]
        votes["short_page_checks"] = short.get("checks") or []
        if short["code"] is not None:
            ev = short.get("evidence") or {}
            votes["tier"] = V2_SHORT_TIER.get(short["rule"], 3)
            return ruled(short["code"], short["rule"], f"{SHORT_RULE}{short['rule']}: {short['why']}",
                         margin=ev.get("margin"), support=ev.get("support") or {"short_rule": 1.0})
        return tier4(None)

    # General route.
    votes["route"] = "general"
    votes["tier"] = 1
    step("R4a")
    heading = financial_heading(text, inputs.headings)
    if heading:
        return veto(ruled(_junk_code("Others"), "RF", f"RF '{heading}' heading -> Junk / Others", 1.0), 1)
    step("R4b")
    cover = retrieval_cover(text)
    if cover:
        return veto(ruled(_junk_code("Cover Page"), "RC", f"RC retrieval cover sheet ({cover}) -> Junk / Cover Page",
                          1.0, confidence=conf.pass1_rule()), 1)
    step("R4j")
    # 2026-12-30 (user): a records vendor's release page -> Junk / Record Request/Transmittal, before any keep.
    release = vendor_release(text)
    if release:
        return ruled(_junk_code("Record Request/Transmittal"), "VENDOR_RELEASE",
                     f"VENDOR_RELEASE: records vendor's release page ('{release}') -> Junk / Record Request/Transmittal",
                     1.0, confidence=conf.pass1_rule())
    step("R4g")
    # 2026-12-16 (user: "These are Note Not Downloaded page which should be junked. I thought we had a rule for note not
    # downloaded keywords which can ignore signature rule"; 65308488_55449263 p36): on any page, not only short ones,
    # a line of its own saying the note is not in the chart makes it a placeholder -- Junk / Others before the
    # signature keep, the model and its p(keep) veto.
    # 2026-12-16 (user: "To avoid false positive - Note not Downloaded and p(junk) > 50%"): the model must lean junk
    # too; with no model score the rule does not fire.
    missing = placeholder_line(text)
    if missing and p_junk is not None and p_junk > NOTE_MISSING_MIN_P_JUNK:
        return ruled(_junk_code("Others"), "NOTE_MISSING",
                     f"NOTE_MISSING: placeholder for a note not in the chart ('{missing}') -> Junk / Others",
                     1.0, confidence=conf.pass1_rule())
    step("R4h")
    # 2026-12-16 (user: "Yes!" to junking a "Copia de Expediente Medico" cover for sure; 56177955_47032936 p1): a
    # Spanish records-copy cover -- the title, the patient header above it, the certification footer below -- is
    # Junk / Cover Page, before the keeps and the p(keep) veto. Not a signed page, not a page with a body.
    copy_title = copy_cover(text)
    if copy_title and not inputs.signed and not inputs.patient_signed:
        return ruled(_junk_code("Cover Page"), "COPY_COVER", f"COPY_COVER: records-copy cover ('{copy_title}') -> Junk / Cover Page",
                     1.0, confidence=conf.pass1_rule())
    step("R4c")
    blank_at = float((canon().raw.get("low_content") or {}).get("model_blank_above", 0.98))
    # 2026-12-16 (user: "Long pages can't be blank ... Blank means nearly no content"): the 99.5% Blank is the short
    # route's only (stage.short_verdict); a page with content in its body stays Junk / Others here.
    if p_blank is not None and p_blank > blank_at:
        # Kept (2026-11-28, user: never undone), no veto.
        return ruled(_junk_code("Others"), "RB", f"RB model p(blank) {p_blank:.1%} > {blank_at:.0%} -> Junk / Others",
                     confidence=round(p_blank, 4))
    step("R4d")
    index = index_page(text, inputs.headings, inputs.lines)
    if index is not None:
        votes["index_page"] = index
        measure = index_measure(text, inputs.headings, inputs.lines) or {}
        return veto(ruled(_junk_code("Others"), "INDEX", f"INDEX: contents page ({index}) -> Junk / Others",
                          margin=measure.get("margin")), 1)
    record = record_cover(text)
    if record is not None:
        # 2026-12-05 (user, a chart's page 44): an EMR print's cover -- "Patient Medical Record",
        # a Page(s) table ("Encounters 2 to 4", "Total Pages 4"). Not a contents page for the
        # continuation rule: the page after it is the first encounter.
        votes["record_cover"] = record
        return veto(ruled(_junk_code("Others"), "RECORD_COVER",
                          f"RECORD_COVER: EMR record cover ({record}) -> Junk / Others", margin=1.0), 1)
    step("R4e")
    fax = fax_cover_sheet(text)
    if fax is not None:
        votes["fax_cover"] = fax
        return veto(ruled(CODE_LETTER_FAX, "FAX", f"FAX: cover sheet ({fax}) -> Junk / Letter/Fax"), 1)
    step("R4k")
    # 2026-12-30 (user): a covering / transmittal letter, no clinical content -> Junk / Letter/Fax (no model veto).
    letter = covering_letter(inputs)
    if letter:
        votes["covering_letter"] = letter
        return ruled(CODE_LETTER_FAX, "COVER_LETTER", f"COVER_LETTER: covering letter ('{letter}') -> Junk / Letter/Fax",
                     1.0, confidence=conf.pass1_rule())
    step("R4l")
    stamp = print_stamp_only(text, inputs.frame)
    if stamp and not inputs.patient_signed:
        return ruled(_junk_code("Others"), "PRINT_STAMP", f"PRINT_STAMP: only a print stamp ('{stamp}') -> Junk / Others",
                     1.0, confidence=conf.pass1_rule())
    step("R4m")
    bar = title_bar_cover(inputs.frame, signed=bool(inputs.signed))
    if bar:
        return veto(ruled(CODE_COVER_PAGE, "TITLE_BAR", f"TITLE_BAR: section bar '{bar}' under the running header -> "
                          "Junk / Cover Page", 1.0), 1)
    step("R4f")
    asked = record_request_letter(text)
    if asked is not None:
        votes["record_request_letter"] = asked
        return veto(ruled(_junk_code("Record Request/Transmittal"), "RRQ",
                          f"RRQ: medical records request letter ({asked}) -> Junk / Record Request/Transmittal",
                          1.0, confidence=conf.pass1_rule()), 1)
    step("R4i")
    covered = emr_document_cover(text)
    if covered is not None and not inputs.signed:
        votes["emr_document_cover"] = covered
        return veto(ruled(CODE_COVER_PAGE, "EDC", f"EDC: EMR document cover ({covered}) -> Junk / Cover Page",
                          1.0, confidence=conf.pass1_rule()), 1)
    step("G1")
    # 2026-12-10 (user: "Visual + Card keywords should get flagged"): a card on a page stage 1 typed
    # visual is Junk / Cards whatever the model says (O3, p(keep) >= 99%, no longer keeps it Main);
    # a card found on strong evidence alone may still be vetoed.
    if found is not None and inputs.document_type == "visual":
        votes["card_on_visual_page"] = True
        # The model cannot keep it, so its doubt is not the verdict's confidence: the rule's own.
        verdict = card_junk("strong")
        verdict.confidence = conf.pass1_rule()
        return verdict
    if found is not None and getattr(found, "strong", False):
        return veto(card_junk("strong"), 1)
    # Tier 2: keeps.
    votes["tier"] = 2
    step("R3")
    log = signature_log_kept(inputs)
    if log:
        votes["signature_log"] = log
        return ruled(CODE_MAIN, "SIGLOG", f"SIGLOG: {log}; {SIGNATURE_LOG_MARK} -> Main (Page Type "
                     f"{SIGNATURE_LOG_PAGE_TYPE} / {SIGNATURE_LOG_PAGE_SUBTYPE})", 1.0)
    step("G2")
    hw_limit = float(prof.raw["handwritten_veto"]["min_handwritten_area_pct"])
    if inputs.hw_area_pct is not None and inputs.hw_area_pct > hw_limit and inputs.document_type != "visual":
        return ruled(CODE_MAIN, "HW", f"HW: {inputs.hw_area_pct:g}% handwritten > {hw_limit:g}% -> Main", 0.90)
    step("G3")
    # 2026-12-30 (user): a placeholder phrase beats every signature keep (R4g needed the model to lean junk).
    if missing:
        votes["signature_keep_skipped"] = "placeholder phrase on the page"
    elif signature_keeps(inputs.signed, p_junk, inputs.neighbour_signed, inputs.patient_signed):
        if inputs.patient_signed:
            votes["patient_signed"] = inputs.patient_signed
            return ruled(CODE_MAIN, "R4", f"R4 signed by the patient ('{inputs.patient_signed}' with the member's name; "
                         f"kept whatever the model says) -> Main")
        return ruled(CODE_MAIN, "R4", "R4 signed (Electronic Signature, not repeated nearby) -> Main")
    step("G3a")
    # 2026-12-30 (user): a CCD "Document Information" page (Legal Authenticator or Encounter Providers, an encounter
    # date) is Main -- after its note's end continuity files it Additional.
    info = document_information(text)
    if info:
        return ruled(CODE_MAIN, "DOC_INFO", f"DOC_INFO: {info} -> Main (note section Additional)")
    step("G4")
    lab = lab_result_words(inputs)
    if lab:
        return ruled(CODE_MAIN, "LAB", f"LAB: lab result ({' / '.join(lab)}) -> Main")
    step("G5")
    meds = medication_doses(text)
    if meds:
        return ruled(CODE_MAIN, MEDS_RULE, f"{MEDS_RULE}: medication list ({meds}) -> Main")
    step("G6")
    clinical = clinical_content_signs(inputs)
    if clinical:
        return ruled(CODE_MAIN, CLINICAL_CONTENT_RULE, f"{CLINICAL_CONTENT_RULE}: {clinical} -> Main")
    # Tier 3: weak junk.
    votes["tier"] = 3
    step("G7")
    if found is not None:
        return veto(card_junk("printed"), 3)
    step("G8")
    word = fax_unsigned(inputs)
    if word is not None and inputs.flanked_by_notes:
        votes["fax_unsigned"] = f"'{word}', but Progress Note pages on both sides: the model decides"
    elif word is not None:
        votes["fax_unsigned"] = word
        return veto(ruled(CODE_LETTER_FAX, "FAX", f"FAX: '{word}' in the section headers and no signature -> "
                          "Junk / Letter/Fax"), 3)
    step("O1")
    return tier4(card)

# Blank / Junk v2 settings (2026-11-28, user; docs/specials/BLANK_JUNK_V2_LOGIC.md).
V2_TEXT_RULE_MAX_HW = 5.0  # B3 / B5 / J1 / J2 guard: handwriting at or over this % skips them
V2_END_OF_REPORT_MAX_WORDS = 25  # J1: "End of Report" alone on a page under this many words
V2_SHORT_TIER = {"S4": 1, "S5": 1, "S6": 1, "S1": 1, "S2": 1, "S3": 1, "S11": 2, "S12": 2, "S7": 2, "S8": 2,
                 "S9": 2, "S10": 3, "S13": 3, "S16": 3, "S14": 3}
INVOICE_TITLE = re.compile(r"(?im)^\W*(?:invoice|itemi[sz]ed\s+statement|statement(?:\s+of\s+account)?|bill)\b")
INVOICE_LINE = re.compile(
    r"(?i)(?<![A-Za-z])(?:bill\s+to|remit\s+to|invoice\s+(?:number|no\.?|#|date)|due\s+date|amount\s+due|"
    r"balance\s+due|sub\s*-?\s*total|total|tax\s+id|copy\s+fee|per\s+page|records?\s+fee|"
    r"you\s+owe|pay\s+by\s+(?:credit\s+card|check)|make\s+(?:checks?\s+)?payable\s+to)(?![A-Za-z])")
# 2026-12-23 (user: 57031907_49151817 p2, a records invoice -- "Invoice", "Invoice #", "Due Date", "You Owe 30.00", "To
# pay by credit card" -- junked as a Record Request, not sent to the LLM): the word Invoice as a title with two
# different invoice lines is an invoice, with or without a $ sign.
INVOICE_WORD_TITLE = re.compile(r"(?i)(?<![A-Za-z])invoice(?![A-Za-z])")
# 2026-12-23 (user: "the word invoice is literally written. So any potential invoice keyword(s) can be checked for
# invoice"): any of these on a junked page sends it to the blank / junk LLM's invoice question.
INVOICE_KEYWORD = re.compile(
    r"(?i)(?<![A-Za-z])(?:invoice|amount\s+due|balance\s+due|total\s+due|you\s+owe|remit\s+to|bill\s+to|"
    r"statement\s+of\s+account|itemi[sz]ed\s+statement|superbill|remittance)(?![A-Za-z])")


def invoice_signs(text: str) -> Optional[str]:
    """2026-12-21 (user: "Invoice related also can it be sent to LLM?"): the invoice wording on a page (an invoice /
    statement title, Amount / Balance Due, Bill To, fees ...) for the blank / junk LLM's invoice check, or None."""
    title = INVOICE_TITLE.search(text or "")
    lines = [" ".join(m.group(0).lower().split()) for line in (text or "").splitlines() for m in [INVOICE_LINE.search(line)] if m]
    priced = re.search(_DOLLAR, text or "")
    found = ([title.group(0).strip().lower()] if title else []) + sorted(set(lines))
    # A title needs a $ amount or an invoice line with it (a note's "Statement:" line alone is not one); without a
    # title, two different invoice lines and a $ amount.
    worded = bool(INVOICE_WORD_TITLE.search(text or "")) and len(set(lines)) >= 2
    if not worded and (not found or (title and not (priced or lines))
                       or (not title and (len(set(lines)) < 2 or not priced))):
        return None
    return ", ".join(found[:4])


def invoice_evidence(verdict: Verdict, inputs: PageInputs) -> Verdict:
    """v2 P1 Invoicing on a tier-4 (model) verdict (2026-11-28, user): invoice pages found by
    evidence, not only when the model says invoice. I1: a dollar table and an invoice title or
    wording line; I3: a title and 2+ wording lines carrying dollar amounts -> Main, Page Type
    Invoice / Invoice Page. A verdict the invoice step already made (O2) is left alone."""
    if verdict.rule == INVOICE_ID or INVOICE_MARK in (verdict.reason or ""):
        return verdict
    text = inputs.text or ""
    title = INVOICE_TITLE.search(text)
    lines = [line for line in text.splitlines() if INVOICE_LINE.search(line)]
    table = invoice_table(inputs)
    priced = [line for line in lines if re.search(_DOLLAR, line)]
    worded = INVOICE_WORD_TITLE.search(text) and len({INVOICE_LINE.search(line).group(0).lower() for line in lines}) >= 2
    rule = ("I1" if table and (title or lines) else "I3" if title and len(priced) >= 2 else "I4" if worded else None)
    if rule is None:
        return verdict
    if terms_page(inputs) and not table:
        return verdict
    verdict.votes["invoice_evidence"] = {"rule": rule, "table": table, "title": title.group(0).strip() if title else None,
                                         "lines": len(lines)}
    verdict.votes["rule"] = INVOICE_ID
    p_keep, p_junk, p_blank = _model_probs(inputs)
    return Verdict(CODE_MAIN, rule_confidence(CODE_INVOICE, INVOICE_RULE, p_keep, p_junk, p_blank), INVOICE_ID,
                   f"{verdict.reason}; {INVOICE_ID} {rule}: invoice evidence; {INVOICE_MARK} -> Main (Page Type "
                   f"{INVOICE_PAGE_TYPE} / {INVOICE_PAGE_SUBTYPE})", verdict.votes,
                   strength=rule_strength(CODE_INVOICE, INVOICE_RULE, p_keep, p_junk))


def _service_subtype(service: dict[str, Any]) -> str:
    return MODEL_SUBTYPE.get(service.get("subclass") or "", "Others")


def _service_why(service: dict[str, Any]) -> str:
    probs = " ".join(f"{k}={service[k]:.3f}" for k in ("p_keep", "p_blank", "p_junk") if service.get(k) is not None)
    return f"{service['flag']} {service['confidence']:.3f} ({service.get('decision_reason') or 'argmax'}{'; ' + probs if probs else ''})"


def _handwritten(inputs: PageInputs, prof: Any) -> bool:
    hw_limit = float(prof.raw["handwritten_veto"]["min_handwritten_area_pct"])
    return inputs.hw_area_pct is not None and inputs.hw_area_pct > hw_limit


def _terms(words: list[str]) -> Optional[re.Pattern[str]]:
    words = [w for w in (words or []) if str(w).strip()]
    if not words:
        return None
    return re.compile(r"(?<![A-Za-z])(?:" + "|".join(re.escape(str(w)).replace(r"\ ", r"\s+")
                                                     for w in sorted(words, key=len, reverse=True)) + r")(?![A-Za-z])",
                      re.IGNORECASE)


FAX_WORD = re.compile(r"(?<![A-Za-z])(?:fax|facsimile)(?![A-Za-z])", re.IGNORECASE)
FAX_COVER_BOXES = re.compile(
    r"(?<![A-Za-z])(?:urgent|for\s+(?:your\s+)?review|please\s+comment|please\s+reply|reply\s+asap"
    r"|please\s+recycle|as\s+requested)(?![A-Za-z])", re.IGNORECASE)


# 2026-11-21 (user): "TO: Laura Curtis, ARNP   FROM: Dana Green" -- the From / To labels may
# share a line, so a label counts at a line start or after a space.
FAX_FROM_LINE = re.compile(r"(?im)(?:^|\s)\W*(?:from|sender)\s*:")
FAX_TO_LINE = re.compile(r"(?im)(?:^|\s)\W*(?:to|attn|attention|recipient)\s*:")


def fax_cover_sheet(text: str) -> Optional[str]:
    """A fax cover sheet, or None: the word Fax and 2+ of its routing boxes (Urgent, For Review,
    Please Comment, Please Reply, Please Recycle, As Requested; 2026-11-15, user); or
    (2026-11-20, user: "CONFIDENTIAL Fax / FROM: / TO:") a short title line naming Fax (up to 4
    words) with a From line and a To line."""
    if not FAX_WORD.search(text or ""):
        return None
    boxes = list(dict.fromkeys(" ".join(m.group(0).lower().split()) for m in FAX_COVER_BOXES.finditer(text or "")))
    if len(boxes) >= 2:
        return f"Fax + {', '.join(boxes)}"
    title = next((line.strip() for line in (text or "").splitlines()
                  if FAX_WORD.search(line) and 1 <= len(re.findall(r"[A-Za-z]+", line)) <= 4
                  and not re.search(r"\d{3}", line)), None)
    if title and FAX_FROM_LINE.search(text or "") and FAX_TO_LINE.search(text or ""):
        return f"'{' '.join(title.split()).strip('#* ')}' title + From / To"
    return None


FAX_NUMBER = re.compile(
    r"(?<![A-Za-z])(?:fax|facsimile)(?:\s*(?:no\.?|number|#|ph(?:one)?))?\s*[:#.]?\s*"
    r"(?:\+?1[\s.-]?)?\(?\d{3}\)?[\s.-]?\d{3}[\s.-]?\d{4}", re.IGNORECASE)
FAX_ROUTING = re.compile(r"(?im)^\W*(?:to|attn|attention|recipient|from|sender)\s*[:\-]")


def fax_routing(text: str) -> Optional[str]:
    """A fax routing block (2026-11-19, user: a short "To: ... Fax: (555) 123-4567" page is Junk
    even when it names a provider): a fax number and a To / Attn / From line, or None."""
    number = FAX_NUMBER.search(text or "")
    if number is None or not FAX_ROUTING.search(text or ""):
        return None
    return "To / From + fax number"


def fax_unsigned(inputs: PageInputs) -> Optional[str]:
    """2026-11-02 (user): the fax word the page's header band prints when the page has no
    signature at all (canon ``fax_unsigned``); None otherwise or outside pass 2."""
    cfg = canon().raw.get("fax_unsigned") or {}
    if not cfg.get("enabled", True) or signature_keeps(inputs.signed, page_p_junk(inputs), inputs.neighbour_signed, inputs.patient_signed):
        return None
    fax = _terms(cfg.get("fax_terms") or [])
    if fax is None:
        return None
    # The page's section headers (stage 6), not a band of the page (2026-11-03, user).
    header = "\n".join(inputs.headings)
    found = fax.search(header) if header else None
    return found.group(0) if found else None


SHORT_RULE = "short_page:"


def note_content(inputs: PageInputs) -> Optional[str]:
    """Why the page is part of a note (the fax rules never junk it), or None: a Progress Note
    header, ICD-10 codes or a medication list on it (2026-11-19, user)."""
    from modules.blank_junk.pn_headers import clinical_sections_on

    sections = clinical_sections_on(inputs.text or "", inputs.headings)
    if sections:
        return f"Progress Note header ({sections[0]})"
    codes = {m.group(0).upper() for m in ICD10_CODE.finditer(inputs.text or "")}
    if codes:
        return f"{len(codes)} ICD-10 code(s)"
    meds = medication_doses(inputs.text or "")
    return f"medications ({meds})" if meds else None


def _phrases(key: str, field: str = "phrases") -> tuple[str, ...]:
    return tuple(str(x).casefold() for x in ((canon().raw.get(key) or {}).get(field) or ()))


def _folded(text: str) -> str:
    return " ".join((text or "").split()).casefold()


def vendor_release(text: str) -> Optional[str]:
    """2026-12-30 (user): a records vendor's release page ("download your records", "record locator", "secure
    release", "rq.link"; canon records_vendor_release) -- the phrase found, else None."""
    folded = _folded(text)
    return next((p for p in _phrases("records_vendor_release") if p in folded), None)


LETTER_FROM = re.compile(r"(?im)^\W*from\s*:")
LETTER_TO = re.compile(r"(?im)^\W*to\s*:")
DEAR_LINE = re.compile(r"(?im)^\W*dear\b[^\n]*$")


def covering_letter(inputs: PageInputs) -> Optional[str]:
    """2026-12-30 (user): a covering / transmittal letter with no clinical content (no ICD-10 code, dose, Progress Note
    section or result): a canon phrase ("please see attached", "mutual patient" ...), or From + To + a fax
    confidentiality notice ("intended recipient", "received this fax in error"). The evidence, else None."""
    text = inputs.text or ""
    folded = _folded(text)
    found = next((p for p in _phrases("covering_letter") if p in folded), None)
    if found is None and LETTER_FROM.search(text) and LETTER_TO.search(text):
        notice = next((p for p in _phrases("covering_letter", "confidentiality") if p in folded), None)
        found = f"From / To + '{notice}'" if notice else None
    if found is None or note_content(inputs) or lab_result_words(inputs):
        return None
    return found


def addressee_only_provider(text: str) -> bool:
    """2026-12-30 (user): the page's only provider credentials are in a "Dear <name>" line -- the letter's addressee,
    not the page's provider."""
    dear = DEAR_LINE.findall(text or "")
    if not dear or not any(CREDENTIAL.search(line) for line in dear):
        return False
    rest = DEAR_LINE.sub(" ", text or "")
    return not CREDENTIAL.search(rest) and not SIGNATURE_WORDS.search(rest)


SIGNATURE_WORDS = re.compile(r"(?i)\b(?:electronically|digitally|e-?)\s*signed\b|\bsigned\s+by\b|\bsignature\s*:")


LEGAL_AUTHENTICATOR = re.compile(r"(?i)\blegal\s+authenticator\b")
DOCUMENT_INFORMATION = re.compile(r"(?i)\bdocument\s+information\b")
ENCOUNTER_PROVIDERS = re.compile(r"(?i)\bencounter\s+providers?\b")
ENCOUNTER_DATE = re.compile(r"(?i)\bencounter\s+date\b")


def document_information(text: str) -> Optional[str]:
    """2026-12-30 (user): a CCD's "Document Information" block -- with a Legal Authenticator or Encounter Providers,
    and an encounter date (the "Encounter Date" label and a date on the page). The evidence, else None."""
    if not DOCUMENT_INFORMATION.search(text or "") or not ENCOUNTER_DATE.search(text or "") or not ANY_DATE.search(text or ""):
        return None
    who = "Legal Authenticator" if LEGAL_AUTHENTICATOR.search(text) else (
        "Encounter Providers" if ENCOUNTER_PROVIDERS.search(text) else None)
    return f"Document Information + {who} + Encounter Date" if who else None


TITLE_BAR_MAX_LINES = 2
TITLE_BAR_MAX_WORDS = 6
PRINT_STAMP_LINE = re.compile(r"(?i)^\W*printed\s+(?:by|on|at)\b")


def title_bar_cover(frame: Optional[dict[str, Any]], *, signed: bool) -> Optional[str]:
    """2026-12-30 (user): a filled section bar -- at most 2 own lines, each 6 words or fewer ("Encounters and
    Procedures" + a subtitle), under a header that repeats on the next page; unsigned. The bar, else None."""
    if signed or not frame:
        return None
    own = [line.strip().strip("#*|").strip() for line in frame.get("own_lines") or [] if line.strip()]
    if not 1 <= len(own) <= TITLE_BAR_MAX_LINES or not frame.get("shared_next"):
        return None
    if any(len(re.findall(r"[A-Za-z0-9]+", line)) > TITLE_BAR_MAX_WORDS for line in own):
        return None
    from modules.blank_junk.stage import NEXT_PAGE_NOTE

    # A next-page pointer ("Content on Next Page") is S3's, a stamp or a date is no section bar.
    if any(PRINT_STAMP_LINE.search(line) or ANY_DATE.search(line) or NEXT_PAGE_NOTE.search(line) for line in own):
        return None
    return own[0][:60]


def print_stamp_only(text: str, frame: Optional[dict[str, Any]] = None) -> Optional[str]:
    """2026-12-30 (user: "Printed by provider Credentials -> Junk"): every line of the page (its own lines when the
    frame is known) is a print stamp ("Printed by <name>, MD <date>"). The stamp, else None."""
    lines = [line.strip() for line in ((frame or {}).get("own_lines") if frame and frame.get("own_lines") else
                                       (text or "").splitlines()) if re.search(r"[A-Za-z0-9]", line)]
    if lines and all(PRINT_STAMP_LINE.search(line) for line in lines):
        return lines[0][:60]
    return None


VISUAL_FAX_MAX_WORDS = 20
FAX_ROUTING_LINE = re.compile(r"(?i)^\W*(?:to|from|attn|attention|re|cc|fax(?:ed)?(?:\s+(?:on|to|from|by))?|sent(?:\s+on)?|"
                              r"received(?:\s+on)?|date|page)\b")


def visual_picture_content(text: str) -> Optional[str]:
    """2026-12-31 (user; V3): what in a visual page's text shows picture content (canon visual.picture_content):
    'tracing', 'report title' or 'measurements'; None when nothing does."""
    cfg = canon().raw.get("visual", {}).get("picture_content") or {}
    body = text or ""
    for name, key in (("tracing", "tracing"), ("report title", "report_title")):
        if cfg.get(key) and re.search(cfg[key], body, re.IGNORECASE):
            return name
    if cfg.get("measurement") and len(re.findall(cfg["measurement"], body, re.IGNORECASE)) >= int(cfg.get("min_measurements", 2)):
        return "measurements"
    return None


def visual_fax_only(text: str) -> Optional[str]:
    """2026-12-30 (user): a visual page of under VISUAL_FAX_MAX_WORDS words whose every line is fax routing ("To:",
    "Faxed on ..."), a stamp (a page number / date / time line) or a barcode (no word of 3 letters). A short
    description, else None."""
    from modules.blank_junk.stage import running_marker_line

    lines = [line.strip() for line in (text or "").splitlines() if re.search(r"[A-Za-z0-9]", line)]
    if not lines or len(re.findall(r"[A-Za-z0-9]+", text or "")) >= VISUAL_FAX_MAX_WORDS:
        return None
    kinds = set()
    for line in lines:
        if FAX_ROUTING_LINE.search(line):
            kinds.add("fax routing")
        elif running_marker_line(line) or (ANY_DATE.search(line) and len(re.findall(r"[A-Za-z]{3,}", line)) <= 3):
            kinds.add("stamp")
        elif not re.search(r"[A-Za-z]{3,}", line):
            kinds.add("barcode")
        else:
            return None
    return " + ".join(sorted(kinds))


INVOICE_RULE = "INVOICE"


# 2026-12-14 (user; 70092305_56516059 page 47, "Patient Consent for Use and Disclosure of Protected Health
# Information" junked as Others): a consent / authorization / privacy notice form is the patient's, Main.
CONSENT_RULE = "CONSENT"
RULE_SUPPORT[CONSENT_RULE] = 0.95
CONSENT_TITLE = re.compile(
    r"(?<![A-Za-z])(?:consent|authori[sz]ation\s+(?:for|to\s+(?:use|treat|disclose))|notice\s+of\s+privacy|"
    r"privacy\s+(?:notice|practices)|acknowledge?ment\s+of\s+receipt|patient\s+rights|advance\s+directive|"
    r"financial\s+(?:policy|agreement|responsibility))(?![A-Za-z])", re.IGNORECASE)
# A records-retrieval request stays junk (the record_request context): asked for records, not the patient's form.
RECORDS_REQUEST = re.compile(r"(?i)\b(?:request\s+for\s+(?:medical\s+)?records|records?\s+request|please\s+(?:send|provide\s+copies)"
                             r"|dates\s+of\s+service\s+requested|chart\s+retrieval|retrieval\s+request|retrieved\s+by)\b")
CONSENT_MIN_WORDS = 60
CONSENT_TITLE_LINES = 8


# 2026-12-15 (user; 57589924_48953552 page 2, "Urgent Request for RADV Medical Records" from the plan / vendor to
# the provider's office): a letter asking for medical records is Junk / Record Request/Transmittal. Two different
# request phrases, and no ICD-10 code on the page.
RECORD_REQUEST_PHRASES = re.compile(
    r"(?i)\b(?:request\s+for\s+(?:\w+\s+){0,3}medical\s+records|medical\s+records?\s+requests?|"
    r"(?:awaiting|await)\s+(?:the\s+)?(?:\w+\s+){0,2}medical\s+records|"
    r"(?:submit|send|provide|upload|fax|mail)\s+(?:the\s+|your\s+)?(?:\w+\s+){0,2}(?:medical\s+)?records|"
    r"pending\s+medical\s+records|previous\s+request|risk\s+adjustment|data\s+validation\s+audit|"
    r"medical\s+record\s+review|chart\s*(?:retrieval|request)|records?\s*retrieval|dates?\s+of\s+service\s+requested|"
    # 2026-12-20 (user: 52755688_48221217 page 3, SummaCare's "Request for Medical Records" letter not junked): the
    # plan's wording -- "review member medical records", "send the requested information", "Dear Provider", its
    # ChartRetrieval mailbox.
    r"review\s+(?:\w+\s+){0,2}medical\s+records|send\s+(?:us\s+)?the\s+requested\s+(?:information|records|documentation)|"
    r"dear\s+provider)")


# 2026-12-15 (user: "word advantmed is a junk word"): the records vendor's own pages (its request letters, cover
# and member detail sheets) are junk. A fax header line ("From: Advantmed FAX ... Page 2 of 3"), which a clinical
# page faxed through the vendor also carries, does not count.
VENDOR_WORD = re.compile(r"(?i)(?<![A-Za-z])advantmed(?![A-Za-z])")
FAX_HEADER_LINE = re.compile(r"(?i)\bfax\b|\bpage\s*\d+\s*(?:of|/)\s*\d+")


def vendor_page(text: str) -> bool:
    """The word Advantmed on a line that is not a fax header line."""
    return any(VENDOR_WORD.search(line) and not FAX_HEADER_LINE.search(line) for line in (text or "").splitlines())


# 2026-12-15 (user: "Note not downloaded in short page with electronic signature is also junk"): a short page that
# stands in for a note not in the chart -- its signed / electronically signed line describes the missing note.
# 2026-12-16 (user: "Note not downloaded page still not junked. check logic"): also "could not be downloaded",
# "unable to download the note", and a line that is only "Not Downloaded".
NOTE_NOT_HERE = re.compile(
    r"(?i)\b(?:note|document|report|record|encounter|visit|letter)s?\b[^\n]{0,40}?\b"
    r"(?:(?:was|is|has|could|can|would|will)\s+)?not\s+(?:been\s+|be\s+)?"
    r"(?:downloaded|retrieved|received|available|imported|scanned|attached)\b"
    r"|\b(?:unable|failed)\s+to\s+(?:download|retrieve|import)\b[^\n]{0,30}?\b(?:note|document|report|record)s?\b"
    r"|^\W*not\s+(?:downloaded|retrieved|available)\W*$"
    # 2026-12-30 (user): an EMR's link to the original instead of the note.
    r"|\bclick\s+here\s+to\s+view(?:\s+(?:the\s+)?original(?:\s+file)?)?\b")


def note_not_here(text: str) -> Optional[str]:
    """The line saying the note is not in the chart, else None."""
    for line in (text or "").splitlines():
        if NOTE_NOT_HERE.search(line):
            return line.strip()[:80]
    return None


# 2026-12-16 (user): "Copia de Expediente Medico" / "Copia del Record Medico" as a line of its own.
COPY_COVER_TITLE = re.compile(r"(?i)^\W*copia\s+del?\s+(?:expediente|record|r[eé]cord)\b[^\n]{0,30}$")
COPY_COVER_MAX_WORDS = 150  # the title, the patient header and the long certification footer; a note has more


def copy_cover(text: str) -> Optional[str]:
    """The records-copy cover title of a page with little else on it, else None."""
    if _word_count(text or "") > COPY_COVER_MAX_WORDS:
        return None
    for line in (text or "").splitlines():
        body = line.strip().strip("#*|").strip()
        if COPY_COVER_TITLE.match(body):
            return body[:60]
    return None


NOTE_MISSING_MIN_P_JUNK = 0.50  # R4g fires only when the model's p(junk) is over this
PLACEHOLDER_LINE_MAX_WORDS = 14  # the statement stands on its own line, not inside a note's sentence


def placeholder_line(text: str) -> Optional[str]:
    """A short line of its own saying the note is not in the chart ("Note not downloaded"), else None. A long
    sentence that mentions a report not available is a note's content, not a placeholder."""
    for line in (text or "").splitlines():
        if NOTE_NOT_HERE.search(line) and len(re.findall(r"[A-Za-z0-9]+", line)) <= PLACEHOLDER_LINE_MAX_WORDS:
            return line.strip()[:80]
    return None


# 2026-12-20 (user: 67993561_56071806 page 37 "Scanned Documents" and 67994107_56072389 page 34 "Consents" -- an EMR's
# cover over a scanned document: banner, a section bar, "Document Type: / Service Date/Time: / Result Status: /
# Document Subject: / Sign Information:", "*** Clinical Documentation Content on Following Page ***"): Junk / Cover Page.
EMR_COVER_POINTER = re.compile(r"(?i)\bcontents?\s+(?:is\s+|are\s+)?on\s+(?:the\s+)?(?:following|next)\s+pages?\b")
EMR_COVER_FIELDS = re.compile(r"(?i)\b(?:document\s+type|service\s+date\s*/\s*time|result\s+status|document\s+subject|"
                              r"sign\s+information)\s*:")
# 2026-12-20 (user: "They have Consents, Graph, Notes or words like that as headers"): the EMR's category bar.
EMR_COVER_TITLE = re.compile(r"(?i)^\W*(?:scanned\s+)?(?:documents?|consents?|graphs?|notes?|forms?|correspondence|media|"
                             r"images?|results?|reports?|scanned\s+documents?)\W*$")
EMR_COVER_TITLE_TAIL = 4  # the bar is among the page's last lines: nothing but the footer below it
EMR_COVER_MAX_WORDS = 150


def emr_document_cover(text: str) -> Optional[str]:
    """Why the page is an EMR's cover over a scanned document (at most EMR_COVER_MAX_WORDS words, no ICD-10 code),
    else None: a "content on the following page" pointer, 2+ of its document fields, or a category bar (Consents,
    Graph, Notes, Scanned Documents ...) with nothing but the footer below it."""
    if not text or _word_count(text) > EMR_COVER_MAX_WORDS or ICD10_CODE.search(text):
        return None
    pointer = EMR_COVER_POINTER.search(text)
    if pointer:
        return f"'{pointer.group(0)}'"
    fields = {" ".join(m.group(0).lower().split()) for m in EMR_COVER_FIELDS.finditer(text)}
    if len(fields) >= 2:
        return "fields " + ", ".join(sorted(fields))
    lines = [line for line in text.splitlines() if line.strip()]
    for i, line in enumerate(lines):
        if EMR_COVER_TITLE.match(line.strip().strip("#*|").strip()) and i >= len(lines) - EMR_COVER_TITLE_TAIL:
            return f"a '{line.strip().strip('#*|').strip()[:30]}' bar with nothing below it"
    return None


def record_request_letter(text: str) -> Optional[str]:
    """The request phrases that make the page a medical records request letter (two different ones, no ICD-10
    code), or the vendor's word (``vendor_page``), else None."""
    if vendor_page(text):
        return "Advantmed"
    found = []
    for m in RECORD_REQUEST_PHRASES.finditer(text or ""):
        key = " ".join(m.group(0).lower().split())
        if key not in found:
            found.append(key)
    if len(found) < 2 or ICD10_CODE.search(text or ""):
        return None
    return "; ".join(found[:3])


def consent_form(text: str) -> Optional[str]:
    """The title line that makes the page a consent / authorization form (in its first lines, 60+ words on the
    page, no records-request wording), else None."""
    if len(re.findall(r"[A-Za-z]{2,}", text or "")) < CONSENT_MIN_WORDS or RECORDS_REQUEST.search(text or ""):
        return None
    lines = [line.strip() for line in (text or "").splitlines() if line.strip()][:CONSENT_TITLE_LINES]
    return next((line[:80] for line in lines if len(line.split()) <= 14 and CONSENT_TITLE.search(line)), None)


def post_process(verdict: Verdict, inputs: PageInputs) -> Verdict:
    """After the ladder (2026-11-08, user: the lab result and clinical content keeps are ladder rules):
    a junked consent / authorization form is Main (2026-12-14, user)."""
    if verdict.code in (CODE_MAIN, CODE_BLANK, CODE_INVOICE):
        return verdict
    title = consent_form(inputs.text or "")
    if title is None:
        return verdict
    verdict.votes["consent_kept"] = verdict.reason
    verdict.votes["rule"] = CONSENT_RULE
    p_keep, p_junk, p_blank = _model_probs(inputs)
    return Verdict(CODE_MAIN, rule_confidence(CODE_MAIN, CONSENT_RULE, p_keep, p_junk, p_blank),
                   CONSENT_RULE, f"{verdict.reason}; consent / authorization form ('{title}') -> Main", verdict.votes,
                   strength=rule_strength(CODE_MAIN, CONSENT_RULE, p_keep, p_junk))


# 2026-11-06 (user): an ICD-10-CM code as printed ("I11.0", "E11.319", "F03.C0", "Z68.1"):
# a letter, a digit, a digit or letter, a dot, 1-4 more.
ICD10_CODE = re.compile(r"(?<![A-Za-z0-9])[A-TV-Z][0-9][0-9A-Z]\.[0-9A-Z]{1,4}(?![A-Za-z0-9])")
SOCIAL_HISTORY = re.compile(r"(?<![A-Za-z])social\s+history(?![A-Za-z])", re.IGNORECASE)
SOCIAL_HISTORY_LINE = re.compile(r"^\W*social\s+history\W*$", re.IGNORECASE | re.MULTILINE)
# 2026-11-15 (user): a medication list with doses is Main, like a lab result. A dose = a number and
# a unit (mg, mcg, mL, units, mEq ...). 3+ different doses, or a Medication(s) / Rx / Prescription
# word and 2+.
MEDS_RULE = "MEDS"
RULE_SUPPORT[MEDS_RULE] = 0.95
DOSE = re.compile(
    r"(?<![\w.])\d+(?:[.,]\d+)?\s*(?:-\s*\d+(?:\.\d+)?\s*)?"
    r"(?:mg|mcg|µg|ug|g|gm|ml|mL|units?|iu|meq|mmol|mg/ml|mg/kg|mcg/act|puffs?|tabs?|tablets?|caps?|capsules?)"
    r"(?![A-Za-z])", re.IGNORECASE)
MEDS_WORD = re.compile(r"(?<![A-Za-z])(?:medications?|meds|rx|prescriptions?|prescribed|dosage)(?![A-Za-z])",
                       re.IGNORECASE)


def medication_doses(text: str) -> Optional[str]:
    """The doses that make the page a medication list, or None (MEDS_RULE)."""
    doses = list(dict.fromkeys(" ".join(m.group(0).lower().split()) for m in DOSE.finditer(text or "")))
    if len(doses) >= 3 or (len(doses) >= 2 and MEDS_WORD.search(text or "")):
        return f"{len(doses)} doses: {', '.join(doses[:4])}{' ...' if len(doses) > 4 else ''}"
    return None


CLINICAL_CONTENT_RULE = "CLINICAL_CONTENT"
RULE_SUPPORT[CLINICAL_CONTENT_RULE] = 0.95


def clinical_content_signs(inputs: PageInputs) -> Optional[str]:
    """2026-11-06 (user): why a junk page is clinical content -- 2+ distinct ICD-10 codes on it
    (canon ``clinical_content_keep.min_icd_codes``), or a Social History section header (stage 6,
    or a line of its own) -- or None."""
    cfg = canon().raw.get("clinical_content_keep") or {}
    if not cfg.get("enabled", True):
        return None
    text = f"{inputs.text or ''}\n{inputs.prelim_text or ''}"
    codes = sorted({m.group(0).upper() for m in ICD10_CODE.finditer(text)})
    if len(codes) >= int(cfg.get("min_icd_codes", 2)):
        shown = ", ".join(codes[:4]) + (f" (+{len(codes) - 4})" if len(codes) > 4 else "")
        return f"{len(codes)} ICD-10 codes ({shown})"
    # 2026-11-19 (user): two or more Progress Note sections on the page (pn_headers.py, matched
    # loosely: "Orders", "Plan of Care", "Diagnoses") make it a note.
    from modules.blank_junk.pn_headers import clinical_sections_on

    sections = clinical_sections_on(inputs.text or "", inputs.headings)
    if len(sections) >= int(cfg.get("min_note_sections", 2)):
        return f"{len(sections)} Progress Note sections ({', '.join(sections[:3])})"
    headers = tuple(inputs.header_canon or ()) + tuple(inputs.headings or ())
    if cfg.get("social_history", True) and (
            any(SOCIAL_HISTORY.search(str(h)) for h in headers) or SOCIAL_HISTORY_LINE.search(inputs.text or "")):
        return "Social History section header"
    return None


def _keep_clinical_content(verdict: Verdict, inputs: PageInputs) -> Verdict:
    """2026-11-06 (user): a junk page with ICD-10 codes or a Social History header is Main.
    Blank stays Blank; a Junk / Invoice page goes to the INVOICE rule."""
    if verdict.code in (CODE_MAIN, CODE_BLANK, CODE_INVOICE):
        return verdict
    why = clinical_content_signs(inputs)
    if why is None:
        return verdict
    verdict.votes["clinical_content_kept"] = verdict.reason
    verdict.votes["rule"] = CLINICAL_CONTENT_RULE
    p_keep, p_junk, p_blank = _model_probs(inputs)
    return Verdict(CODE_MAIN, rule_confidence(CODE_MAIN, CLINICAL_CONTENT_RULE, p_keep, p_junk, p_blank),
                   CLINICAL_CONTENT_RULE, f"{verdict.reason}; {why} -> Main (never junk)", verdict.votes,
                   strength=rule_strength(CODE_MAIN, CLINICAL_CONTENT_RULE, p_keep, p_junk))


def _model_probs(inputs: PageInputs) -> tuple[Optional[float], Optional[float], Optional[float]]:
    """The page's raw p(keep), p(junk), p(blank); None each without the model."""
    bert = inputs.bert or {}
    if not bert:
        return None, None, None
    return float(bert["p_keep"]), float(bert["p_junk"]), float(bert.get("p_blank") or 0.0)


# 2026-11-08 (user): a contents page -- "Index" / "Contents" as a title and page numbers -- is
# Junk / Others. The title is a line of its own (or a section header), so "Body Mass Index"
# inside a sentence never counts; the page numbers are lines ending in a page number after
# dot leaders or spaces ("Progress Note ....... 12"), or "Page 3" / "Pages 4-7".
# 2026-11-21 (user): a "Documents" / "Document List" page (# Date Type Subject, one line per
# document) is the same kind of list.
INDEX_TITLE = re.compile(r"^\W*(?:table\s+of\s+contents|contents|(?:document\s+|chart\s+|record\s+)?index"
                         r"|documents|documents?\s+list|list\s+of\s+documents)\W*$",
                         re.IGNORECASE | re.MULTILINE)
# 2026-12-13 (user; 65308488_55449263 page 1, a fax cover letter: "Interactive Patient Chart Contents:" and
# 18 dated entries): a few words before "Contents" make a title too ("Patient Chart Contents",
# "Interactive Patient Chart Contents:"). Not "Index" -- "Body Mass Index" must never count.
INDEX_TITLE_WIDE = re.compile(r"^\W*(?:[A-Za-z]+\s+){1,4}contents\W*$", re.IGNORECASE | re.MULTILINE)
PAGE_NUMBER_LINE = re.compile(r"^(?=.*[A-Za-z]).*?(?:\.{2,}|\s)\s*\d{1,4}\s*$|\bpages?\s*\d{1,4}(?:\s*[-\u2013]\s*\d{1,4})?\b",
                              re.IGNORECASE)
INDEX_MIN_PAGE_LINES = 3
# 2026-11-15 (user): a contents page of encounters lists dates, not page numbers
# ("Encounter: 4/14/2026 9:15:00 AM"): a line with a date counts as an entry too.
INDEX_ENTRY_DATE = re.compile(r"(?<!\d)\d{1,2}/\d{1,2}/\d{2,4}(?!\d)|(?<!\d)\d{4}-\d{1,2}-\d{1,2}(?!\d)")


# 2026-11-20 (user): the contents title must sit in the top third of the page, and then it is
# enough on its own -- no page numbers or dates needed after it.
INDEX_TOP_FRACTION = 1 / 3
# Entries (page numbers or dates) must be at least this share of the lines after the title.
INDEX_MIN_ENTRY_SHARE = 0.4
# 2026-12-13 (user): a title lower down the page (a cover letter's list of the records it sends) is a
# contents page when a long list follows it: this many entries, and this share of the lines after it.
INDEX_LOW_MIN_ENTRIES = 8
INDEX_LOW_MIN_ENTRY_SHARE = 0.6


def _index_title(text: str) -> Optional[re.Match]:
    """The contents title: INDEX_TITLE, else INDEX_TITLE_WIDE (words before "Contents")."""
    return INDEX_TITLE.search(text or "") or INDEX_TITLE_WIDE.search(text or "")


def _title_position(title_text: str, text: str, lines: Any = None) -> Optional[float]:
    """Where the contents title sits (its top, a share of the page height): from the OCR line
    positions when there are any, else its line's place among the page's text lines."""
    want = " ".join(re.findall(r"[a-z]+", title_text.lower()))
    for line in lines or ():
        got = " ".join(re.findall(r"[a-z]+", str(getattr(line, "text", "") or "").lower()))
        if got and got == want:
            return float(line.top)
    text_lines = [line for line in (text or "").splitlines() if line.strip()]
    for i, line in enumerate(text_lines):
        if INDEX_TITLE.fullmatch(line.strip()) or INDEX_TITLE_WIDE.fullmatch(line.strip()):
            return i / max(1, len(text_lines))
    return None


BARE_PAGE_NUMBER = re.compile(r"^\d{1,4}(?:\s*[-–]\s*\d{1,4})?$")


def _entry(line: str) -> bool:
    """A contents entry: a line ending in a page number (dot leaders, spaces, or a table cell:
    Docling writes a contents list as "| Progress Note | 12 |"), "Page 3" / "Pages 4-7", a page
    number on a line of its own, or a date (an encounter list)."""
    cells = " ".join(part.strip() for part in line.split("|") if part.strip())
    cells = re.sub(r"^[-:\s]+$", "", cells)  # a markdown table's ---|--- rule
    if not cells:
        return False
    return bool(PAGE_NUMBER_LINE.search(cells) or BARE_PAGE_NUMBER.match(cells) or INDEX_ENTRY_DATE.search(cells))


def index_measure(text: str, headings: tuple[str, ...] = (), lines: Any = None) -> Optional[dict[str, Any]]:
    """A contents page's measures, for its confidence (2026-11-21, user): the share of the lines
    after the title that are entries, and where the title sits; ``margin`` how far both are past
    their cuts (INDEX_MIN_ENTRY_SHARE, INDEX_TOP_FRACTION). None when it is not one."""
    if index_page(text, headings, lines) is None:
        return None
    from modules.blank_junk import evidence

    title = _index_title(text)
    title_text = title.group(0).strip() if title else next(
        (h for h in headings or () if INDEX_TITLE.fullmatch(str(h).strip())), "")
    position = _title_position(title_text, text, lines) or 0.0
    after = (text or "")[title.end():] if title else (text or "")
    rest = [line.strip() for line in after.splitlines() if line.strip()]
    numbered = sum(1 for line in rest if _entry(line))
    content = sum(1 for line in rest if not _entry(line) and len(re.findall(r"[A-Za-z0-9]+", line)) >= 4)
    share = numbered / max(1, numbered + content)
    margin = (evidence.past_cut(share, INDEX_MIN_ENTRY_SHARE, 1.0) + evidence.past_cut(position, INDEX_TOP_FRACTION, 0.0)) / 2
    return {"entry_share": round(share, 4), "title_position": round(position, 4), "margin": round(margin, 4)}


def index_page(text: str, headings: tuple[str, ...] = (), lines: Any = None) -> Optional[str]:
    """Why the page is a contents / index page, or None: "Table of Contents" / "Contents" /
    "Index" as a title (a line of its own, or a section header) in the top third of the page,
    followed by 3+ entries with page numbers or dates (2026-11-20, user)."""
    title = _index_title(text)
    title_text = title.group(0).strip() if title else next(
        (h for h in headings or () if INDEX_TITLE.fullmatch(str(h).strip())), None)
    if not title_text:
        return None
    position = _title_position(title_text, text, lines)
    if position is None:
        return None
    low = position > INDEX_TOP_FRACTION
    # The entries after the title (the whole page when the title is only a section header).
    after = (text or "")[title.end():] if title else (text or "")
    rest = [line.strip() for line in after.splitlines() if line.strip()]
    numbered = sum(1 for line in rest if _entry(line))
    if numbered < INDEX_MIN_PAGE_LINES:
        return None
    # 2026-11-20 (user): mostly entries -- a note that opens with a "Table of Contents" bar and
    # then has its content (with a few dates in it) is not a contents page. 2026-11-21 (user):
    # the short item names under an entry ("Letter_To_Patient", "APSO Summary", "intake_note")
    # are part of the list: only lines of 4+ words that are not entries count against it.
    content = sum(1 for line in rest if not _entry(line) and len(re.findall(r"[A-Za-z0-9]+", line)) >= 4)
    if numbered < INDEX_MIN_ENTRY_SHARE * (numbered + content):
        return None
    if low and (numbered < INDEX_LOW_MIN_ENTRIES or numbered < INDEX_LOW_MIN_ENTRY_SHARE * (numbered + content)):
        return None
    where = f"{position:.0%} down, a long list" if low else f"in the top third ({position:.0%} down)"
    return f"'{title_text}' {where} and {numbered} lines with page numbers or dates"


# 2026-12-05 (user): an EMR print's cover page (eClinicalWorks "Patient Medical Record": a
# Page(s) table of sections with page ranges and a Total Pages row).
RECORD_TOTAL_PAGES = re.compile(r"\btotal\s+pages?\b\W*\d{1,4}\b", re.IGNORECASE)
PAGE_RANGE_CELL = re.compile(r"^(?=.*[A-Za-z]).*?\b\d{1,4}\s*(?:to|-|\u2013)\s*\d{1,4}\s*$", re.IGNORECASE)
RECORD_COVER_MAX_WORDS = 150


def record_cover(text: str) -> Optional[str]:
    """Why the page is an EMR record cover, or None: a "Total Pages N" row and at least one
    section with a page range ("Encounters 2 to 4"), on a page of at most RECORD_COVER_MAX_WORDS
    words."""
    if not RECORD_TOTAL_PAGES.search(text or "") or _word_count(text or "") > RECORD_COVER_MAX_WORDS:
        return None
    ranges = 0
    for line in (text or "").splitlines():
        cells = " ".join(part.strip() for part in line.split("|") if part.strip())
        if cells and PAGE_RANGE_CELL.match(cells) and not RECORD_TOTAL_PAGES.search(cells):
            ranges += 1
    if not ranges:
        return None
    return f"a Total Pages row and {ranges} section(s) with a page range"


def index_entries(text: str) -> int:
    """Lines that read as contents entries (a page number or a date), for a contents page's
    continuation (stage._classify, 2026-11-15)."""
    return sum(1 for line in (text or "").splitlines()
               if PAGE_NUMBER_LINE.search(line.strip()) or INDEX_ENTRY_DATE.search(line))


# 2026-11-08 (user): the short page rules (stage._classify) read these.
END_OF_REPORT = re.compile(r"\bend\s+of\s+(?:the\s+)?report\b", re.IGNORECASE)
CREDENTIAL = re.compile(
    r"(?<![A-Za-z])(?:M\.?D|D\.?O|N\.?P|PA-?C|P\.?A|FNP(?:-[BC]{1,2})?|APRN|ARNP|DNP|DPM|DDS|DMD|O\.?D|CNM|CRNA|"
    r"MBBS|LCSW|LPC|PhD|PsyD|PharmD|R\.?N)\.?(?![A-Za-z])")


def provider_in_text(text: str) -> Optional[str]:
    """A provider in the page text (2026-11-20, user): a name followed by a credential from the
    credentials canon ("Roberto Velasco MD", "Jane Roe, NP") -- the same reading as kv_extract's
    credentials rule (a state + ZIP or eye notation is not one); the match, or None."""
    from modules.extraction.provider_credentials.extract import (
        _EYE, _STATE_LIKE, _ZIP, _credential_text, _name_before, _norm, load_credentials,
    )

    catalog = load_credentials()
    for line in (text or "").splitlines():
        tokens = line.split()
        for i, token in enumerate(tokens):
            key = _norm(token.strip(",;:()"))
            if key not in catalog or not _credential_text(token) or i == 0:
                continue
            previous = tokens[i - 1].strip(",;:")
            nxt = tokens[i + 1].strip(" ,") if i + 1 < len(tokens) else ""
            if not _name_before(previous):
                continue
            if key in _STATE_LIKE and _ZIP.match(nxt):
                continue
            if key in _EYE and (_norm(nxt) in _EYE or _norm(previous) in _EYE):
                continue
            return " ".join(tokens[max(0, i - 2): i + 1])
    return None


def provider_or_date(text: str, provider: bool, signer: str = "") -> Optional[str]:
    """What on a page carries a signature on from the page before: the provider's name /
    credentials (kv_extract), the signer's name (kv_extract, on the page before), or credentials
    or a date in the text."""
    if provider:
        return "provider name / credentials (kv_extract)"
    names = [w for w in re.findall(r"[A-Za-z]{3,}", signer or "") if w.casefold() not in {"electronically", "signed"}]
    if names and all(re.search(rf"(?<![A-Za-z]){re.escape(w)}(?![A-Za-z])", text or "", re.IGNORECASE) for w in names):
        return "the signer's name"
    cred = CREDENTIAL.search(text or "")
    if cred:
        return f"credentials '{cred.group(0)}'"
    date = ANY_DATE.search(text or "")
    if date:
        return f"date '{date.group(0)}'"
    return None


# RF (2026-11-23, user): a "Financials" / "Financial Summary" heading -- a line that is the
# heading alone (markdown / table markup aside) or a stage 6 section heading.
FINANCIAL_HEADING = re.compile(r"^\W*(financials?|financial\s+summary)\W*$", re.IGNORECASE)


def financial_heading(text: str, headings: Any = ()) -> Optional[str]:
    """The page's "Financials" / "Financial Summary" heading, or None."""
    for line in [*(str(h) for h in headings or ()), *(text or "").splitlines()]:
        found = FINANCIAL_HEADING.match(re.sub(r"[#*|_]", " ", line).strip())
        if found:
            return found.group(1)
    return None


# RC (2026-11-24, user): the cover sheet a chart-retrieval vendor puts on top of the records.
RETRIEVAL_MARK = re.compile(r"^\W*(retrieved\s+by\b|measure\s*/\s*dates?\s+of\s+service\b)", re.IGNORECASE | re.MULTILINE)
RETRIEVAL_LABELS = re.compile(r"^\W*(patient\s+name|patient\s+date\s+of\s+birth|date\s+of\s+birth|dob|provider|"
                              r"measure|dates?\s+of\s+service)\s*:", re.IGNORECASE | re.MULTILINE)
RETRIEVAL_COVER_MAX_WORDS = 60


def retrieval_cover(text: str) -> Optional[str]:
    """A retrieval cover sheet: a page of at most RETRIEVAL_COVER_MAX_WORDS words with a "Retrieved
    by" or "Measure/Dates of service" line and 2+ patient / provider label lines. Its mark, or None."""
    if _word_count(text or "") > RETRIEVAL_COVER_MAX_WORDS:
        return None
    mark = RETRIEVAL_MARK.search(text or "")
    if not mark or len({m.group(1).lower() for m in RETRIEVAL_LABELS.finditer(text or "")}) < 2:
        return None
    return re.sub(r"\s+", " ", mark.group(1)).strip()


ANY_DATE = re.compile(
    r"(?<!\d)(?:\d{1,2}[/-]\d{1,2}[/-]\d{2,4}|\d{4}-\d{1,2}-\d{1,2})(?!\d)"
    r"|\b(?:jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*\.?\s+\d{1,2},?\s+\d{4}\b",
    re.IGNORECASE)


# 2026-11-14 (user): every Junk / Invoice page is Main (Invoice / Invoice Page) -- the money
# amount + Invoice / Due Date check is gone -- except a terms page. Terms wording: T&C, Terms and
# Conditions, Payment Terms and the like, and Payment Instructions.
TERMS_PAGE = re.compile(
    r"(?<![A-Za-z])(?:"
    r"T\s*(?:&|&amp;)\s*Cs?|T\s+and\s+Cs?"
    r"|terms\s*(?:and|&|&amp;)\s*conditions?"
    r"|conditions\s*(?:and|&|&amp;)\s*terms"
    r"|(?:standard|general)\s+terms"
    r"|payment\s+terms|terms\s+of\s+(?:payment|sale|service|use|business)"
    r"|payment\s+instructions?"
    r")(?![A-Za-z])",
    re.IGNORECASE)

# What makes the page an invoice, for the order check: the word Invoice / Bill To / Amount Due /
# Balance Due / Total, or a dollar amount.
INVOICE_MARK_TEXT = re.compile(
    r"(?<![A-Za-z])(?:invoice|bill\s+to|amount\s+due|balance\s+due|sub\s*-?\s*total|total)(?![A-Za-z])"
    r"|\$\s?\d[\d,]*(?:\.\d{2})?",
    re.IGNORECASE)

# A dollar amount inside a table: a markdown row (| ... | $25.00 |) or an HTML cell.
_DOLLAR = r"\$\s?\d[\d,]*(?:\.\d{2})?"
TABLE_DOLLAR = re.compile(
    rf"^[ \t]*\|[^\n]*\|[^\n]*{_DOLLAR}[^\n]*\|?[ \t]*$"
    rf"|<td[^>]*>[^<]*{_DOLLAR}[^<]*</td>",
    re.IGNORECASE | re.MULTILINE)


def invoice_table(inputs: PageInputs) -> Optional[str]:
    """A dollar amount in a table of Final OCR 1 (Docling), else of the Final OCR text: the
    amount, or None (2026-11-14, user: a table of dollar amounts is an invoice)."""
    for text in (inputs.final1_text, inputs.text):
        hit = TABLE_DOLLAR.search(text or "")
        if hit:
            amount = re.search(_DOLLAR, hit.group(0))
            return amount.group(0) if amount else hit.group(0).strip()
    return None


def terms_text(text: str) -> Optional[str]:
    """terms_page on one text: the terms wording when it comes before anything invoice-like, else None."""
    hit = TERMS_PAGE.search(text or "")
    if hit is None:
        return None
    mark = INVOICE_MARK_TEXT.search(text or "")
    return " ".join(hit.group(0).split()) if mark is None or hit.start() < mark.start() else None


def terms_page(inputs: PageInputs) -> Optional[str]:
    """The terms wording on a Junk / Invoice page that comes BEFORE anything invoice-like, or
    None (2026-11-14, user: terms or payment instructions before the invoice = a terms page;
    after it, e.g. "Please refer to the Payment Terms & Conditions on next page", an invoice).
    Final OCR text first, else Tesseract's."""
    for text in (inputs.text or "", inputs.prelim_text or ""):
        hit = TERMS_PAGE.search(text)
        if hit is None:
            continue
        mark = INVOICE_MARK_TEXT.search(text)
        if mark is None or hit.start() < mark.start():
            return " ".join(hit.group(0).split())
    return None


# The word "card" (2026-12-01): card_rules.card_word, from canon (card / tarjeta).

# 2026-11-15 (user): a care provider's own page (a surgery center's billing letter) the model
# filed as an invoice, with no invoice wording on it: Main, and page classification decides.
FACILITY_WORDS = re.compile(
    r"(?<![A-Za-z])(?:surg(?:ery|ical)\s+cent(?:er|re)|ambulatory\s+surgery|hospital|clinics?"
    r"|medical\s+cent(?:er|re)|health\s+cent(?:er|re))(?![A-Za-z])",
    re.IGNORECASE)


def _invoice_wording(inputs: PageInputs) -> bool:
    return any(INVOICE_MARK_TEXT.search(text or "") for text in (inputs.text, inputs.prelim_text))


def _keep_invoice(verdict: Verdict, inputs: PageInputs) -> Verdict:
    """There is no Junk / Invoice (2026-11-07, user). An invoice page is Main (page_classify:
    Invoice / Invoice Page), unless it is a terms page -> Junk / Others (2026-11-14, user):
      1. a table with a dollar amount (Final OCR 1 / Docling) -> Invoice; terms can't overrule it;
      2. terms wording / Payment Instructions before the invoice wording, or with none -> Junk / Others;
      3. no invoice wording (Invoice, Bill To, Amount / Balance Due, Total, a $ amount) but a care
         provider's name (Surgery Center, Hospital, Clinic, Medical Center ...) -> Main, NOT an
         invoice: page classification decides its type (2026-11-15, user);
      4. otherwise (invoice wording, terms after it or none) -> Invoice.
    A card the model called an invoice is already Junk / Cards (decide)."""
    if verdict.code != CODE_INVOICE:
        return verdict
    table = invoice_table(inputs)
    terms = None if table is not None else terms_page(inputs)
    if terms is not None:
        # 2026-12-14 (user: "Any communication from hospital to patient including their invoices, bills and all
        # non clinical is not junk"; "Invoices all together ... are not junk"): every invoice is kept, its terms
        # page too -- no longer Junk / Others.
        verdict.votes["invoice_terms"] = f"terms page ('{terms}' before the invoice): kept"
    facility = None if table is not None or _invoice_wording(inputs) else FACILITY_WORDS.search(
        f"{inputs.text or ''}\n{inputs.prelim_text or ''}")
    if facility is not None:
        word = " ".join(facility.group(0).split())
        verdict.votes["invoice_unjunked"] = f"no invoice wording; '{word}' on the page"
        # Against the model's Invoice: flipped.
        return Verdict(CODE_MAIN, conf.flipped(), verdict.rule,
                       f"{verdict.reason}; no invoice wording, '{word}' on the page -> Main (page classification "
                       f"decides)", verdict.votes, strength=verdict.strength)
    if table is not None:
        verdict.votes["invoice_table"] = table
    verdict.votes["invoice_kept"] = verdict.reason
    verdict.votes["rule"] = INVOICE_ID
    p_keep, p_junk, p_blank = _model_probs(inputs)
    why = f"table with {table}; " if table is not None else ""
    # Scored as the invoice call it is (p(junk)), not as a keep the model disagrees with.
    return Verdict(CODE_MAIN, rule_confidence(CODE_INVOICE, INVOICE_RULE, p_keep, p_junk, p_blank), INVOICE_ID,
                   f"{verdict.reason}; {INVOICE_ID}: {why}{INVOICE_MARK} -> Main (Page Type {INVOICE_PAGE_TYPE} / "
                   f"{INVOICE_PAGE_SUBTYPE})", verdict.votes,
                   strength=rule_strength(CODE_INVOICE, INVOICE_RULE, p_keep, p_junk))


LAB_TITLE = re.compile(r"(?i)\b(?:lab(?:oratory)?|chemistry|hematology|cbc|cmp|bmp)\s+results?\b")
LAB_VALUE_LINE = re.compile(r"(?m)^\W*\d{1,4}(?:\.\d{1,3})?\s*(?:[HL*]|mg/dl|mmol/l|g/dl|%)?\W*$", re.IGNORECASE)
LAB_TITLE_MIN_VALUES = 3


def lab_result_words(inputs: PageInputs) -> Optional[list[str]]:
    """2026-11-04 (user): the words that make a page a lab result -- one term of every group
    in canon ``lab_keep.all_of`` (Lab, Reference Range, Value) -- or None."""
    cfg = canon().raw.get("lab_keep") or {}
    if not cfg.get("enabled", True):
        return None
    text = f"{inputs.text or ''}\n{inputs.prelim_text or ''}"
    # 2026-12-29 (user: "lab results shouldn't have been junked"; 65330264_55449229 page 55, an unreadable
    # "Lab Results (continued)" table): a Lab Results title with LAB_TITLE_MIN_VALUES result values is a lab result too.
    title = LAB_TITLE.search(text)
    if title and len(LAB_VALUE_LINE.findall(text)) >= LAB_TITLE_MIN_VALUES:
        return [" ".join(title.group(0).split()), "result values"]
    found: list[str] = []
    for group in cfg.get("all_of") or []:
        pattern = _terms(group)
        hit = pattern.search(text) if pattern is not None else None
        if hit is None:
            return None
        found.append(hit.group(0))
    return found or None


def _keep_lab(verdict: Verdict, inputs: PageInputs) -> Verdict:
    """The last rule, both passes: a junk page with Lab, Reference Range and Value on it is a lab
    result -> Main. Blank stays Blank."""
    if verdict.code in (CODE_MAIN, CODE_BLANK):
        return verdict
    found = lab_result_words(inputs)
    if not found:
        return verdict
    verdict.votes["lab_kept"] = verdict.reason
    verdict.votes["rule"] = "LAB"
    p_keep, p_junk, p_blank = _model_probs(inputs)
    return Verdict(CODE_MAIN, rule_confidence(CODE_MAIN, "LAB", p_keep, p_junk, p_blank), "LAB",
                   f"{verdict.reason}; lab result ({' / '.join(found)}) -> Main (never junk)", verdict.votes,
                   strength=rule_strength(CODE_MAIN, "LAB", p_keep, p_junk))


