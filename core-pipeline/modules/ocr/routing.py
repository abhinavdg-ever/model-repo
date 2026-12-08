"""Which pages go to Azure Document Intelligence, and each page's Final Quality.

The Azure rule (2026-12-06, user; Imaging Pipeline Overview stage 4; replaces the routing table of
2026-11-14). Thresholds: ``resources/canon/ocr_routing_canon.json``. One row per page; the row is
stored in ``ocr_quality_results.quality_detail.routing`` and ``<chart>_ocr_routing.csv``.

  #  Page                                                                         Azure  Final Quality
  1  Printed, scan High, match >= 95%, gibberish <= 15%, first / last lines match  No     High
  2  Printed, scan High, match 90-95%, gibberish <= 15%, first / last lines match  No     Medium
  3  Printed, scan High, anything else (match < 90%, gibberish > 15%, a first /     Yes    Low
     last line missing, no Docling or Tesseract text)
  4  Mixed, Handwritten, Form, Visual, Uncertain; or a scan not graded High        Yes    the scan's
  0  No ink at all (a measured blank page)                                         No     the scan's

Match: Docling vs Tesseract word overlap (``overlap``); a missing first / last row caps it just
under 90% (``EDGE_MISSING_CAP``). Gibberish: Docling's rate (``modules/ocr/gibberish.py``; under 20
word tokens it says nothing). Blank / junk pass 1 no longer keeps a page from Azure: only a page with
no ink does (the old row 12 is gone).

After Doc Intel (``after_docintel``): every page is re-graded on the match rate across all engines
that read it (Tesseract, Docling, Doc Intel -- ``overlap_3``), under 50% one level down, under 10%
Low, never up; row 4 starts from the scan's grade. A Low page Doc Intel read whose three engines
agree on 50%+ (``LOW_TO_MEDIUM_AT``) becomes Medium. review-ui's Rejection Rules list a Low page whose
final match rate is under ``REJECT_BELOW``.

Type: the model's Form or Visual wins. Otherwise the handwritten share decides (< 10% Printed,
10-25% Mixed, > 25% Handwritten); with no share measured, the model's Printed / Handwritten.
Uncertain, Blank or nothing -> row 4 (row 0 when the page has no ink).
"""
from __future__ import annotations

import re
from typing import Any, Optional

HW_PRINTED_BELOW = 10.0  # handwritten share (%) under which a page is Printed
HW_HANDWRITTEN_ABOVE = 25.0  # over which it is Handwritten; between: Mixed (2026-12-06, user: was 40)
EDGE_MISSING_CAP = 0.8999  # a missing top / bottom row: the match rate is cut under 90%
LOW_TO_MEDIUM_AT = 0.50  # after Doc Intel: a Low page at this three-way rate or more: Medium
REJECT_BELOW = 0.20  # a Low page under this final match rate is listed in Rejection Rules

BLANK_ROW = 0  # no ink: not sent, not re-graded
REGRADE_ROWS = frozenset({4})  # re-graded from the scan's grade after Doc Intel
DEFAULTS = {"high_at": 0.95, "medium_at": 0.90, "gibberish_max": 0.15}

_WORD = re.compile(r"[a-z0-9]+")


def _num(value: Any) -> Optional[float]:
    try:
        return None if value is None or value == "" else float(value)
    except (TypeError, ValueError):
        return None


def page_kind(row: Optional[dict[str, Any]]) -> str:
    """printed / mixed / handwritten / form / visual / other, for one ocr_quality_results row."""
    if not row:
        return "other"
    doc = str(row.get("document_type") or "").strip().lower()
    legacy = str(row.get("printed_or_handwritten") or "").strip().lower()
    if doc in {"form", "visual"}:
        return doc
    if not doc and legacy == "mixed":
        return "mixed"
    model = doc or legacy
    if model not in {"printed", "handwritten"}:
        return "other"
    hw = _num(row.get("handwritten_area_pct"))
    if hw is None:
        return model
    if hw < HW_PRINTED_BELOW:
        return "printed"
    if hw > HW_HANDWRITTEN_ABOVE:
        return "handwritten"
    return "mixed"


def kind_label(kind: str) -> str:
    return {"other": "Other"}.get(kind, kind.capitalize())


def text_unsure(row: Optional[dict[str, Any]]) -> bool:
    """Printed Low, Mixed, Handwritten, Form, Visual or Uncertain: a page whose OCR text alone is
    not trusted (the duplicate check also compares its image; common.db.non_printed_page_ids).
    Not a page the HW stage found no ink on, nor one typed Blank (2026-10-27). Was
    ``judged_in_pass2`` (blank / junk pass 1, removed 2026-12-06)."""
    from common.db import NO_INK_HW_METHODS

    if not row or str(row.get("hw_method") or "").lower() in NO_INK_HW_METHODS:
        return False
    kind = page_kind(row)
    if kind in {"mixed", "handwritten", "form", "visual"}:
        return True
    if kind == "printed":
        return str(row.get("quality_tag") or "").strip().lower() == "low"
    doc = str(row.get("document_type") or row.get("printed_or_handwritten") or "").strip().lower()
    return doc == "uncertain"


def word_count(text: Optional[str]) -> int:
    return len(_WORD.findall((text or "").lower()))


def overlap(a: Optional[str], b: Optional[str]) -> Optional[float]:
    """Docling vs Tesseract for the Azure rule: the Text Match Rate the OCR screen shows (``text_match``,
    Jaccard on distinct words). 2026-12-08 (user): was Dice on word counts (``ocr_overlap``), which
    reads higher -- a page shown at 89% scored 95%+ and skipped Doc Intel."""
    rate = text_match(a, b)
    return None if rate is None else round(rate, 4)


# The Text Match Rate across OCR (2026-11-29, user): measured exactly as review-ui's OCR screen
# measures it (ocrMatchRate.ts) -- each engine's set of distinct words of 2+ letters / digits, pairwise
# Jaccard, averaged -- with markup left out first: Doc Intel writes tables as HTML (<table><tr><td>),
# and counting every "td" as a word pulled a page whose engines agree (85% on screen) down to 34%.
_MARKUP = re.compile(r"<!--.*?-->|<[^>]+>", re.DOTALL)
_MATCH_TOKEN = re.compile(r"[^\W_]+")


def match_tokens(text: Optional[str]) -> set[str]:
    return {t for t in _MATCH_TOKEN.findall(_MARKUP.sub(" ", text or "").lower()) if len(t) > 1}


def text_match(a: Optional[str], b: Optional[str]) -> Optional[float]:
    """Jaccard of the two texts' distinct words; None when both are empty."""
    sa, sb = match_tokens(a), match_tokens(b)
    if not sa and not sb:
        return None
    return len(sa & sb) / len(sa | sb)


def three_way_overlap(texts: list[Optional[str]]) -> Optional[float]:
    """The Text Match Rate across the engines that have text (2 or more): average pairwise
    ``text_match``, else None."""
    have = [t for t in texts if (t or "").strip()]
    if len(have) < 2:
        return None
    pairs = [text_match(a, b) for i, a in enumerate(have) for b in have[i + 1:]]
    pairs = [p for p in pairs if p is not None]
    return round(sum(pairs) / len(pairs), 4) if pairs else None


def settings() -> dict[str, float]:
    """The Azure rule's thresholds (ocr_routing_canon.json), defaults where missing."""
    from modules.canon_store import CANON_DIR, CanonFile

    global _CANON
    if _CANON is None:
        _CANON = CanonFile(CANON_DIR / "ocr_routing_canon.json")
    try:
        found = _CANON.get() or {}
    except Exception:  # noqa: BLE001 - the defaults then
        found = {}
    return {k: float(found.get(k, v)) for k, v in DEFAULTS.items()}


_CANON = None


def no_ink(row: Optional[dict[str, Any]]) -> bool:
    """A page the HW stage found no ink on (a measured blank)."""
    from common.db import NO_INK_HW_METHODS

    return bool(row) and str(row.get("hw_method") or "").lower() in NO_INK_HW_METHODS and \
        str(row.get("document_type") or "").lower() in ("blank", "")


def route(
    row: Optional[dict[str, Any]],
    *,
    quality: Optional[str],
    docling: Optional[str],
    tesseract: Optional[str],
    edges: Optional[dict[str, str]] = None,
) -> dict[str, Any]:
    """The page's row of the Azure rule before Doc Intel: row, kind, final quality (provisional
    for row 4), whether it goes to Doc Intel, and the measures it was decided on."""
    from modules.ocr import gibberish as gib
    from modules.ocr.edge_check import edge_missing, lines_match

    cfg = settings()
    kind = page_kind(row)
    hw = _num((row or {}).get("handwritten_area_pct"))
    grade = (quality or "").strip().lower() or None
    out: dict[str, Any] = {
        "type": kind_label(kind), "hw_pct": hw, "quality_before": grade,
        "overlap": None, "docling_words": None, "edges": edges,
    }

    def done(row_no: int, final: Optional[str], docintel: bool, why: str) -> dict[str, Any]:
        return {**out, "row": row_no, "final_quality": final, "docintel": docintel, "why": why}

    # 2026-11-28 (user): Tesseract's gibberish measure, for Readability (modules/ocr/readability.py).
    from modules.ocr.readability import gibberish

    out["tesseract_gibberish"] = gibberish(tesseract)
    # 2026-12-06 (user): the one gibberish rate, on both engines; the rule reads Docling's.
    out["gibberish_rate"] = {"tesseract": gib.rate(tesseract)["rate"], "docling": gib.rate(docling)["rate"]}
    has_docling, has_tess = bool((docling or "").strip()), bool((tesseract or "").strip())
    if has_docling and has_tess:
        out["overlap"] = overlap(docling, tesseract)
    if has_docling:
        out["docling_words"] = word_count(docling)
    if out["overlap"] is not None and edge_missing(edges) and out["overlap"] > EDGE_MISSING_CAP:
        out["overlap_before_edge"] = out["overlap"]
        out["overlap"] = EDGE_MISSING_CAP
    out["lines_match"] = lines_match(edges)

    if no_ink(row):
        return done(BLANK_ROW, grade, False, "no ink")
    if kind != "printed" or grade != "high":
        return done(4, grade, True, f"{kind_label(kind)}, scan {grade or 'not graded'}")
    ov, gr = out["overlap"], out["gibberish_rate"]["docling"]
    clean = gr is None or gr <= cfg["gibberish_max"]
    if ov is not None and clean and out["lines_match"]:
        if ov >= cfg["high_at"]:
            return done(1, "high", False, f"match {ov:.0%}")
        if ov >= cfg["medium_at"]:
            return done(2, "medium", False, f"match {ov:.0%}")
    reasons = []
    if ov is None:
        reasons.append("no Docling or Tesseract text")
    elif ov < cfg["medium_at"]:
        reasons.append(f"match {ov:.0%}")
    if not clean:
        reasons.append(f"gibberish {gr:.0%}")
    if not out["lines_match"]:
        reasons.append("first / last line missing")
    return done(3, "low", True, ", ".join(reasons))


def after_docintel(decision: dict[str, Any], texts: list[Optional[str]]) -> dict[str, Any]:
    """Page Quality from the match rate across every engine that read the page (2026-11-29, user:
    a low match downgrades any page, not only rows 6, 7, 8, 11): Tesseract, Docling and Doc Intel
    when it read the page (``overlap_3``), else Docling vs Tesseract. Under 50% one level down,
    under 10% Low (``downgrade_by_ocr_overlap``). Then a Low page Doc Intel read whose three
    engines agree on LOW_TO_MEDIUM_AT or more becomes Medium (2026-11-19, user). Row 0 (no ink)
    keeps its grade."""
    if decision.get("row") == BLANK_ROW:
        return decision
    ov3 = three_way_overlap(texts)
    out = {**decision, "overlap_3": ov3}
    from modules.image_preprocess.quality_label_postprocess import downgrade_by_ocr_overlap

    rate = ov3 if ov3 is not None else decision.get("overlap")
    base = decision.get("quality_before") if decision.get("row") in REGRADE_ROWS else decision.get("final_quality")
    regraded = downgrade_by_ocr_overlap(base, rate)
    if regraded != decision.get("final_quality"):
        out["final_quality"] = regraded
        out["downgraded_by_match"] = rate
    if decision.get("docintel") and out.get("final_quality") == "low" and ov3 is not None and ov3 >= LOW_TO_MEDIUM_AT:
        out["final_quality"] = "medium"
        out["low_upgraded"] = True
    return out


def final_match_rate(decision: Optional[dict[str, Any]]) -> Optional[float]:
    """The page's last match rate: three engines when Doc Intel read it, else Docling vs Tesseract."""
    if not decision:
        return None
    return decision.get("overlap_3") if decision.get("overlap_3") is not None else decision.get("overlap")


def final_ocr(decision: dict[str, Any], has_azure: bool, has_docling: bool) -> str:
    if decision.get("row") == BLANK_ROW:
        return "-"
    if has_azure:
        return "Doc Intel"
    return "Docling" if has_docling else "Tesseract"
