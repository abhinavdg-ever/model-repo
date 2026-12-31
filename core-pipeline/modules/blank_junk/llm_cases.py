"""The blank / junk LLM, asked inside the blank / junk stage (2026-12-12, user; overhaul doc stage 3).

The model and rules run first; seven doubtful cases then go to the LLM, each with the images it needs to
compare (one case per page, in this order):

  bj_card             the card rule found a card clue but is not sure (was B3)           this page's image
  bj_blank_with_text  verdict Blank, but more than 10 characters of text                 this + previous page
  bj_spill_over       a short page junked, whichever rule or the model junked it (2026-12-20, user;
                      was: its text on the previous page, or S6 / S16 after a Main page)  this + previous page
  bj_header_only      a kept short page whose only new text (beyond the previous page,
                      the header / footer bands and the stamp lines) is 1-2 lines, one
                      of them a header                                                  previous, this, next page
  bj_fax_cover        the word "fax" or "cover" on a kept page that is short, or in a
                      title-like line (5 words or fewer, no digits: "Fax Cover Sheet");
                      a fax header line with numbers is not enough (2026-12-12, user)    its text (image only with no text)
  bj_placeholder      (2026-12-13, user: "LLM should handle ideally") a kept page that says its record is
                      not here ("Note Not Downloaded", "has not been retrieved yet")       its text (image only with no text)
  bj_overturned       the rules' verdict goes against the model's top class, or the
                      model is unsure (p(junk) 35-65%)                                  this + previous page
  bj_low_confidence   any other page whose blank / junk confidence is below 90%
                      (2026-12-13, user)                                                this + previous page

Visual pages (2026-12-15, user: "All visual charts to go to LLM if marked junk"): a page the page-tag model calls
visual and the stage junks or blanks always goes -- bj_card when it was junked as a card, else bj_low_confidence.
A short page kept for carrying the previous page's last section on (short rule S1) goes as bj_low_confidence
(2026-12-15, user). A short kept page with nothing in its body (all its text in the top 40% or the footer band: a banner and a title,
65280964_55284313 page 38 "Perioperative Record") goes as bj_header_only (2026-12-15, user).

A short page the rules kept goes as bj_short_kept with the previous and next pages (2026-12-29, user): a cover ->
Junk / Cover Page, information the next page lacks -> Main.

Duplicates are not decided here (the duplicates step after continuity). The answer is the page's LLM
verdict (``blank_junk_classification.llm_*``), its confidence the LLM's at most 0.90
(``confidence.after_llm_capped``); later stages read it (``common.db.get_blank_junk_final``).
Switch: BLANK_JUNK_LLM (under LLM_ENABLED); no budget. No page text is logged.

2026-12-19 (user; LLM design stage 4c): the live cases are asked as scenarios (resources/canon/llm_scenarios.json,
call group 3; ``modules/llm_assist/batch.py``: prompt versions, strict answers, the answer cache, the chart's pages
batched): bj_card -> ``bj.card`` (B7), a visual page junked -> ``bj.visual_junked`` (B2), bj_contents ->
``bj.contents`` (B8), bj_title_cover -> ``bj.short_header_end`` (B3), bj_spill_over -> ``bj.short_junked`` (B5).
Which pages go (``detect``) and the guards on the answer are unchanged; the answer still reaches Final (LLM) only.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Optional

MODULE = "blank_junk"
# No "Invoice" (2026-12-21, user): an invoice is Main, never a junk sub-type.
SUBTYPES = ("Cards", "Continuation", "Cover Page", "Letter/Fax", "Record Request/Transmittal", "Others")
# Short-page rules that junk a page because its text is on the previous / next page (stage.short_verdict).
SPILL_RULES = ("S5", "SR", "S17", "S18")
# 2026-12-13 (user; 65242907_55368110 page 52 "Care Timeline", 65240069_55025546 page 10 "Flu-like
# symptoms"): a short page junked for having (almost) no words of its own after a Main page may be
# the note's tail carried over -- it goes to the continuation question too.
TAIL_RULES = ("S6", "S16")
# 2026-12-16 (user: "Short pages marked junk for continuation"): the short-page junk rules that junk a page for
# being its neighbour's lines -- S5 running header / footer only, S6 every line on a neighbour, S13 same words as a
# neighbour, S16 tiny page, S17 header plus a title, S18 its own lines repeated on a neighbour.
CONTINUATION_RULES = ("S5", "S6", "S13", "S16", "S17", "S18")
MIN_BLANK_CHARS = 10
HEADER_BAND = 0.15
FOOTER_BAND = 0.92
HEADER_ONLY_MAX_LINES = 2
TITLE_MAX_WORDS = 5
UNSURE = (0.35, 0.65)
LOW_CONFIDENCE = 0.90  # 2026-12-13 (user): a blank / junk confidence below 90% goes to the LLM
VISUAL_UNSURE = 0.50  # 2026-12-22 (user: "Visual Low probability Blank Junk also take to LLM"; "confidence < 50%")
# A provider's signature line ("Electronically signed by ...", "Signed by ...").
SIGNATURE_LINE = re.compile(r"(?i)\b(?:electronically\s+signed|e-?signed|signed\s+by|digitally\s+signed)\b")
_FAX_WORD = re.compile(r"\b(fax|cover)\b", re.IGNORECASE)
_LAYOUT_LINE = re.compile(r"^y=(\d+(?:\.\d+)?)\s+(?:\[([a-z_]+)\]\s*)?(.*)$")


@dataclass
class Case:
    task: str
    images: tuple[str, ...]           # which pages go as images: "previous", "this", "next"
    values: dict[str, Any] = field(default_factory=dict)
    send_text: bool = False           # bj_fax_cover: the page's text instead of its image


# 2026-12-19 (LLM design stage 4c): each live task's scenario (call group 3).
GROUP = 3
SCENARIOS = {"bj_card": "bj.card", "bj_low_confidence": "bj.visual_junked", "bj_contents": "bj.contents",
             "bj_title_cover": "bj.short_header_end", "bj_spill_over": "bj.short_junked", "bj_invoice": "bj.invoice",
             "bj_visual_unsure": "bj.visual_unsure", "bj_short_kept": "bj.short_kept",
             "bj_unreadable_junked": "bj.unreadable_junked", "bj_unsure": "bj.unsure",
             "bj_placeholder": "bj.placeholder"}
ROLES = {"this": "this", "previous": "prev", "next": "next"}
SCENARIO_IMAGES = {"bj.short_header_end": ("this", "next"), "bj.short_junked": ("previous", "this"),
                   "bj.short_kept": ("previous", "this", "next"), "bj.unsure": ("previous", "this", "next")}


def _sendable(case: Case) -> bool:
    """The case's scenario is a Send row of the registry (llm_scenarios.json decision)."""
    from modules.llm_assist import scenarios as sc

    sid = SCENARIOS.get(case.task)
    return sid is None or sc.sendable(sc.scenario(sid))


def _model_class(row: Optional[dict[str, Any]]) -> str:
    votes = (row or {}).get("votes") or {}
    p = votes.get("p_junk")
    try:
        return f"{'junk' if float(p) >= 0.5 else 'main'} (p(junk) {float(p):.2f})"
    except (TypeError, ValueError):
        return "unknown"


def scenario_facts(case: Case, row: dict[str, Any], prev_row: Optional[dict[str, Any]],
                   next_row: Optional[dict[str, Any]]) -> tuple[str, dict[str, Any], tuple[str, ...]]:
    """(scenario id, its template's FACTS, the pages it sends) for one case. Counts and verdicts only, no page text."""
    sid = SCENARIOS[case.task]
    votes = row.get("votes") or {}
    stats = votes.get("stats") or {}
    verdict = f"junk / {row['subtype']}" if row.get("flag") == "junk" and row.get("subtype") else _verdict(row)
    words = stats.get("words", stats.get("word_count", "unknown"))
    if sid == "bj.card":
        facts = {"card_clues": case.values.get("card_clues") or "card", "verdict": verdict}
    elif sid == "bj.invoice":
        facts = {"invoice_signs": case.values.get("invoice_signs") or "invoice wording", "verdict": verdict}
    elif sid == "bj.visual_junked":
        facts = {"subtype": row.get("subtype") or "junk", "confidence": round(float(row.get("confidence") or 0.0), 2),
                 "model_class": _model_class(row)}
    elif sid == "bj.visual_unsure":
        facts = {"verdict": verdict, "confidence": round(float(row.get("confidence") or 0.0), 2),
                 "model_class": _model_class(row)}
    elif sid == "bj.contents":
        p_keep = votes.get("p_keep")
        facts = {"index_evidence": case.values.get("index") or "a contents list",
                 "p_keep": "unknown" if p_keep is None else round(float(p_keep), 2)}
    elif sid == "bj.short_header_end":
        facts = {"header_text": "a title box over a blank page (rule S21)", "is_known": "yes",
                 "header_position": "the top", "verdict": verdict, "model_class": _model_class(row),
                 "next_verdict": _verdict(next_row) if next_row else "none (last page)",
                 "next_type": (next_row or {}).get("subtype") or "unknown"}
    elif sid == "bj.placeholder":
        facts = {"placeholder": case.values.get("placeholder") or "note not downloaded", "verdict": verdict,
                 "model_class": _model_class(row)}
    elif sid == "bj.unsure":
        facts = {"verdict": verdict, "confidence": round(float(row.get("confidence") or 0.0), 2), "word_count": words,
                 "model_class": _model_class(row), "prev_verdict": case.values.get("prev_verdict") or "none",
                 "next_verdict": _verdict(next_row) if next_row else "none (last page)"}
    elif sid == "bj.unreadable_junked":
        rate = stats.get("ocr_match_rate")
        facts = {"verdict": verdict, "match": "unknown" if rate is None else f"{round(100 * float(rate))}%",
                 "word_count": words, "model_class": _model_class(row)}
    elif sid == "bj.short_kept":
        facts = {"rule": votes.get("short_rule") or "a short-page rule", "word_count": words,
                 "model_class": _model_class(row), "prev_verdict": case.values.get("prev_verdict") or "none",
                 "prev_type": (prev_row or {}).get("subtype") or "unknown",
                 "next_verdict": _verdict(next_row) if next_row else "none (last page)",
                 "next_type": (next_row or {}).get("subtype") or "unknown"}
    else:  # bj.short_junked
        facts = {"rule": votes.get("short_rule") or "a short-page rule", "word_count": words,
                 "model_class": _model_class(row), "prev_verdict": case.values.get("prev_verdict") or "none",
                 "prev_type": (prev_row or {}).get("subtype") or "unknown"}
    facts.update(frame_facts(row))
    return sid, facts, SCENARIO_IMAGES.get(sid, ("this",))


OWN_LINES_FACT_CHARS = 300


def frame_facts(row: dict[str, Any]) -> dict[str, Any]:
    """2026-12-30 (user): the FACTS line every bj.* case carries -- the page's own lines (the stage's frame_split,
    in memory only; they go to the LLM, never to a log) and how many lines it shares with each neighbour."""
    frame = (row.get("votes") or {}).get("frame") or {}
    own = [line.strip() for line in (row.get("own_lines") or []) if line.strip()]
    joined = " | ".join(own)
    if len(joined) > OWN_LINES_FACT_CHARS:
        joined = joined[:OWN_LINES_FACT_CHARS].rstrip() + " ..."
    total = frame.get("total", "unknown")
    return {"own_lines": joined or "none", "total": total,
            "shared_prev": frame.get("shared_prev", "unknown"), "shared_next": frame.get("shared_next", "unknown")}


def frame_only(row: dict[str, Any]) -> bool:
    """2026-12-30 (user): the page is only its FRAME -- the stage's frame_split found no own line, or every own line
    is under FRAME_MIN_WORDS words. False when the page was not measured (no votes["frame"]) or has no text."""
    from modules.blank_junk.stage import FRAME_MIN_WORDS

    frame = (row.get("votes") or {}).get("frame")
    if not isinstance(frame, dict) or not frame.get("total"):
        return False
    return int(frame.get("own") or 0) == 0 or int(frame.get("own_max_words") or 0) < FRAME_MIN_WORDS


def visual_page(row: dict[str, Any]) -> bool:
    stats = (row.get("votes") or {}).get("stats") or {}
    return bool(stats.get("visual")) or stats.get("document_type") == "visual"


PROOF_MIN_WORDS = 3
PROOF_IN_ORDER_SHARE = 0.80


def proof_found(proof: Any, page_text: Optional[str]) -> bool:
    """2026-12-30 (user): the LLM's quote of printed clinical text is on the page: at least PROOF_MIN_WORDS words,
    PROOF_IN_ORDER_SHARE of them in the same order in the OCR text."""
    from difflib import SequenceMatcher

    quote = re.findall(r"[a-z0-9]+", str(proof or "").lower())
    page = re.findall(r"[a-z0-9]+", (page_text or "").lower())
    if len(quote) < PROOF_MIN_WORDS or not page:
        return False
    matcher = SequenceMatcher(None, quote, page, autojunk=False)
    return sum(b.size for b in matcher.get_matching_blocks()) / len(quote) >= PROOF_IN_ORDER_SHARE


def _norm(line: str) -> str:
    return " ".join(re.findall(r"[a-z0-9]+", re.sub(r"\d+", "#", (line or "").lower())))


def layout_lines(layout: Optional[str]) -> list[tuple[Optional[float], str, str]]:
    """(y, label, text) per line of the layout text (``modules/llm_assist/layout.py``)."""
    out = []
    for raw in (layout or "").splitlines():
        if not raw.strip():
            continue
        found = _LAYOUT_LINE.match(raw.strip())
        if found:
            out.append((float(found.group(1)), found.group(2) or "text", found.group(3).strip()))
        else:
            out.append((None, "text", raw.strip()))
    return out


def new_lines(layout: Optional[str], previous_layout: Optional[str]) -> list[tuple[str, str]]:
    """The page's own lines (label, text): the header band (top 15%) and footer band (bottom 8%), the
    stamp lines (``short_page.ignore_line_patterns``) and lines the previous page also has, left out."""
    from modules.blank_junk import method

    ignore = method.canon().ignore_lines
    previous = {_norm(t) for _y, _l, t in layout_lines(previous_layout)}
    out = []
    for y, label, text in layout_lines(layout):
        if y is not None and (y < HEADER_BAND or y > FOOTER_BAND):
            continue
        if not re.search(r"[A-Za-z]", text) or any(p.search(text) for p in ignore):
            continue
        if _norm(text) in previous:
            continue
        out.append((label, text))
    return out


# A page that stands in for a record that is not in the chart (2026-12-13, user; a "Note Not Downloaded /
# This document has not been retrieved yet" page, signed and dated, kept as a Progress Note).
_PLACEHOLDER = re.compile(
    r"\b(?:retrieved\s+by|records?\s+retrieval|retrieval\s+(?:request|cover|vendor)|"
    r"not\s+(?:been\s+)?(?:downloaded|retrieved|received|available|imported|scanned)(?:\s+yet)?|"
    r"(?:document|note|report|record)\s+(?:is\s+)?(?:unavailable|pending\s+retrieval|not\s+found))\b",
    re.IGNORECASE)


SURE_TO_CHANGE = 0.9


def placeholder_line(text: Optional[str]) -> Optional[str]:
    """The line that says the page's record is not here, else None."""
    for line in (text or "").splitlines():
        if _PLACEHOLDER.search(line):
            return line.strip()
    return None


def fax_word(text: Optional[str], *, short: bool):
    """The fax / cover match that makes a kept page a bj_fax_cover case: anywhere on a short page;
    on a longer page only in a title-like line (2026-12-12, user: a fax header on every page of a
    faxed chart sent most pages to the LLM)."""
    if short:
        return _FAX_WORD.search(text or "")
    for line in (text or "").splitlines():
        found = _FAX_WORD.search(line)
        if found and _title_like(line):
            return found
    return None


def _title_like(text: str) -> bool:
    words = re.findall(r"[A-Za-z]+", text)
    return 0 < len(words) <= TITLE_MAX_WORDS and not re.search(r"\d", text)


def header_line(lines: list[tuple[str, str]], headers: tuple[str, ...]) -> Optional[tuple[str, bool]]:
    """(the header text, whether it is a recognised section header) when 1-2 own lines hold a header:
    a recognised section header (stage 6), a note-start title (note_start_canon.json banner words) or
    a short title-style line (at most 5 words, no digits)."""
    if not 1 <= len(lines) <= HEADER_ONLY_MAX_LINES:
        return None
    from modules.continuity import note_start

    known = {_norm(h) for h in headers if h}
    titles = note_start._words("banner_words")
    for label, text in lines:
        if label == "section_header" or _norm(text) in known:
            return text, True
        if note_start._has(text, titles) or _title_like(text):
            return text, False
    return None


BODY_FROM = 0.40
BODY_TO = 0.75


HEADER_BAND = 0.10


def body_lines(layout: Optional[str]) -> list[str]:
    """The page's lines between the header band (top 10%) and the footer band; every line when the layout has no
    positions."""
    lines = layout_lines(layout)
    return [text for y, _, text in lines if text and (y is None or HEADER_BAND <= y < FOOTER_BAND)]


def empty_body_title(layout: Optional[str]) -> Optional[str]:
    """The last top line of a page whose body is empty: every line in the top BODY_FROM of the page or in the
    footer band (2026-12-15, user; a banner and a title over a blank body). None when the body has a line or the
    layout has no positions."""
    lines = layout_lines(layout)
    if not lines or any(y is None for y, _, _ in lines):
        return None
    # 2026-12-16 (user; 52801567_47617683 page 5: a result's metadata block, "Result type ... Printed on", at the
    # bottom): the body is the middle of the page, BODY_FROM to BODY_TO; a block under it is the page's footer.
    if any(BODY_FROM <= y < BODY_TO and text for y, _, text in lines):
        return None
    if not any(y >= BODY_TO and text for y, _, text in lines) and not any(y < BODY_FROM and text for y, _, text in lines):
        return None
    top = [text for y, _, text in lines if y < BODY_FROM and text]
    return top[-1] if top else None


def _verdict(row: Optional[dict[str, Any]]) -> str:
    flag = str((row or {}).get("flag") or "")
    return {"not_blank_junk": "main", "": "unknown"}.get(flag, flag)


# 2026-12-15 (user: "algo is giving no for visit diagnosis continuation.. llm saying yes"): the previous page's last
# heading opens a diagnosis / problem / medication / timeline list -- the page after it carries that list on.
LIST_HEADER = re.compile(
    r"(?i)^\W*(?:visit\s+diagnos[ie]s|diagnos[ie]s|(?:active\s+)?problem\s+list|problems|assessment(?:\s+and\s+plan)?|"
    r"impression|(?:past\s+)?medical\s+history|pmh|(?:current\s+|active\s+|discharge\s+)?medications?(?:\s+list)?|"
    r"orders?(?:\s+placed)?|care\s+timeline|plan)\W*$")
LIST_HEADER_LAST_LINES = 25


def carried_list_header(previous_layout: Optional[str]) -> Optional[str]:
    """The last heading among the previous page's last lines that opens a clinical list, else None."""
    lines = [line for line in (previous_layout or "").splitlines() if line.strip()][-LIST_HEADER_LAST_LINES:]
    found = None
    for line in lines:
        body = re.sub(r"^\s*y=[\d.]+\s*(?:\[[^\]]*\]\s*)?", "", line).strip()
        if len(body.split()) <= 5 and LIST_HEADER.search(body):
            found = body[:60]
    return found


def own_list_header(own_layout: Optional[str]) -> Optional[str]:
    """2026-12-15 (user; 65233555_55193864 page 64, its own "Visit Diagnoses" box with two diagnoses): a heading on
    this page that opens a clinical list, with a line under it, else None."""
    bodies = [re.sub(r"^\s*y=[\d.]+\s*(?:\[[^\]]*\]\s*)?", "", line).strip()
              for line in (own_layout or "").splitlines() if line.strip()]
    for i, body in enumerate(bodies[:-1]):
        if len(body.split()) <= 5 and LIST_HEADER.search(body) and re.search(r"[A-Za-z]{3,}", bodies[i + 1]):
            return body[:60]
    return None


# 2026-12-15 (user: "LLM can't junk a electronic signature page other than that note not downloaded").
E_SIGNED = re.compile(r"(?i)\b(?:electronically|digitally|e-?)\s*signed\b|\belectronic\s+signature\b")


def e_signed(text: Optional[str]) -> bool:
    """An electronic signature line on a page that is not a placeholder for a note not in the chart."""
    from modules.blank_junk import method

    return bool(E_SIGNED.search(text or "")) and method.note_not_here(text or "") is None


# 2026-12-16 (user: "why is this going to LLM"; 57590581_48935312 p6: a Progress Note's last page, header on top and
# "Provider Signature: <name> MD <date>" at the bottom): a signature line with a name after it.
NAMED_SIGNATURE = re.compile(r"(?i)\b(?:provider|physician|clinician|attending)?\s*signature\s*[:\-]\s*[A-Za-z]{2,}")


def provider_signed(text: Optional[str], stats: Optional[dict[str, Any]] = None) -> bool:
    """The page carries a provider's signature: kv_extract's Electronic Signature, an e-signature line or a
    'Signature: <name>' line -- and is not a placeholder for a note not in the chart."""
    from modules.blank_junk import method

    if method.note_not_here(text or "") is not None:
        return False
    return bool((stats or {}).get("signed")) or e_signed(text) or bool(NAMED_SIGNATURE.search(text or ""))


HANDWRITTEN_AREA_PCT = 50.0  # 2026-12-15 (user: "skip llm check for Handwritten > 50%")


def handwritten(stats: dict[str, Any]) -> bool:
    """Over half of the page is handwriting (stage 1's measured share)."""
    try:
        return float(stats.get("handwritten_area_pct")) > HANDWRITTEN_AREA_PCT
    except (TypeError, ValueError):
        return False


def detect(row: dict[str, Any], *, text: str, layout: Optional[str], previous_row: Optional[dict[str, Any]],
           previous_layout: Optional[str], next_row: Optional[dict[str, Any]], headers: tuple[str, ...]) -> Optional[Case]:
    """The page's one case, or None. ``row``: the stage's classified row (flag, subtype, confidence,
    reason, votes with rule / p_junk / short_rule / card)."""
    from common.llm_flags import threshold

    flag = str(row.get("flag") or "")
    votes = row.get("votes") or {}
    # 2026-12-16 (user: "Note not Downloaded and p(junk) > 50% you can't unjunk"): R4g's placeholder is never sent.
    if "placeholder for a note not in the chart" in str(row.get("reason") or "") and str(row.get("flag") or "") == "junk":
        return None
    # 2026-12-14 (user: "Invoice page - please dont junk or send to LLM"): a page the invoice step kept (O2, Page Type
    # Invoice) is not a blank / junk question -- 2026-12-21 (user: "For page classification it should be the check"):
    # it, and every kept page with invoice wording, goes to the page type LLM (flag T3), which may junk it.
    if votes.get("rule") == "O2" or votes.get("invoice_evidence"):
        return None
    # 2026-12-30 (user: "Stage 1 typed it Visual and the text has no letter or digit - Keep this junk - Dont pass to
    # LLM in this case"): R2v's Junk / Others stands; it is never sent.
    if votes.get("rule") == "R2v":
        return None
    # 2026-12-30 (user): a page that is only its FRAME (no own line, or every own line under 3 words) is not sent.
    if frame_only(row) and not visual_page(row):
        return None
    # 2026-12-21 (user: "No double check please!"): no blank / junk invoice question (bj_invoice off); only the page
    # type LLM checks a page typed Invoice.
    # 2026-12-21 (user: "a page junked by Junk - subtype invoice ... pass to Blank Junk LLM for check for junk. if still
    # retained then make it Junk - others. If demographics page unrole"): the model's Junk / Invoice goes to the junk
    # question; junk -> Junk / Others, main -> Main.
    # 2026-12-23 (user: "this not coming as invoice not passed to llm"): a junked page with invoice wording on it
    # (method.invoice_signs) asks the same question.
    # 2026-12-30 (user: "to advantmed can be junk or invoice"): a page junked as Record Request/Transmittal (a vendor's
    # "Invoice for Medical Record Request" billed to Advantmed) with invoice signs asks the invoice question, payment
    # terms on it or not.
    if flag == "junk" and row.get("subtype") == "Record Request/Transmittal" and _record_invoice_signs(text):
        return Case("bj_invoice", ("this",), {"invoice_signs": _invoice_signs(text), "prev_verdict": _verdict(previous_row)})
    if flag == "junk" and not junked_as_invoice(row) and _invoice_worded(text):
        return Case("bj_invoice", ("this",), {"invoice_signs": _invoice_signs(text), "prev_verdict": _verdict(previous_row)})
    if flag == "junk" and junked_as_invoice(row):
        return Case("bj_low_confidence", ("this",),
                    {"verdict": "junk / Others", "confidence": round(float(row.get("confidence") or 0.0), 2),
                     "model_conf": "junked as an invoice", "reason": str(row.get("reason") or "")[:160],
                     "prev_verdict": _verdict(previous_row), "subtypes": list(SUBTYPES), "junk_invoice": True})
    # 2026-12-15 (user: "skip llm check for Handwritten > 50%"): a page over half handwritten is never sent; the
    # rules' verdict stands.
    if handwritten(votes.get("stats") or {}):
        return None
    # 2026-12-16 (user: "In Blank junk LLM - only send for following: 1) Visual page marked Junk. 2) Card keywords
    # not decided as junk 3) Short pages marked junk for continuation. Short pages not marked junk dont do."):
    # these three cases and nothing else -- no Blank page, no kept short page, no long page.
    stats = votes.get("stats") or {}
    prev_verdict = _verdict(previous_row)
    # 0) 2026-12-29 (user: "Please do!"; 65318080_55889703 p54, "Note Not Downloaded" kept by its signature because the
    # model's p(junk) was 12%, under R4g's 50%): a kept page with a "note not downloaded" line asks the LLM.
    if flag == "not_blank_junk":
        from modules.blank_junk import method

        missing = method.placeholder_line(text)
        if missing:
            return Case("bj_placeholder", ("this",), {"placeholder": missing, "prev_verdict": prev_verdict})
    # 1) A visual page marked Junk (Cards: the card question).
    if flag == "junk" and (bool(stats.get("visual")) or stats.get("document_type") == "visual"):
        if row.get("subtype") == "Cards":
            card = votes.get("card")
            return Case("bj_card", ("this",), {"card_clues": (card.get("type") if isinstance(card, dict) else card) or "card"})
        # 2026-12-16 (user: "the card and visual only that"): a visual page goes alone.
        return Case("bj_low_confidence", ("this",),
                    {"verdict": f"junk / {row['subtype']}" if row.get("subtype") else "junk",
                     "confidence": round(float(row.get("confidence") or 0.0), 2), "model_conf": "visual page",
                     "reason": str(row.get("reason") or "")[:160], "prev_verdict": prev_verdict,
                     "subtypes": list(SUBTYPES)})
    # 1a) 2026-12-30 (user): every other visual page the visual route kept with any text goes to the card check (B7,
    # image only): card_front / card_back -> Junk / Cards; not_card -> the route's verdict stands.
    # 2026-12-31 (user; target logic V6): a visual page kept with no picture content (V6) is asked the visual question
    # (main / junk / blank; its prompt covers cards, photos and tracings); a V3 picture page is not asked.
    if visual_page(row) and flag == "not_blank_junk" and votes.get("rule") in ("V6", "V2", "R3V") and re.search(r"[A-Za-z0-9]", text or ""):
        return Case("bj_visual_unsure", ("this",), {"confidence": round(float(row.get("confidence") or 0.0), 2)})
    # 1b) 2026-12-22 (user: "Visual Low probability Blank Junk also take to LLM - new use case"; "confidence < 50%"): a
    # visual page kept or blanked with a blank / junk confidence under 50% goes alone too (a junked one went above).
    if ((bool(stats.get("visual")) or stats.get("document_type") == "visual") and flag in ("not_blank_junk", "blank")
            and votes.get("rule") != "V3"):
        try:
            unsure = float(row.get("confidence")) < VISUAL_UNSURE
        except (TypeError, ValueError):
            unsure = False
        if unsure:
            return Case("bj_visual_unsure", ("this",), {"confidence": round(float(row.get("confidence")), 2)})
    # 2) Card words found, but the page was not junked; and (2026-12-20, user: "another junked card not gone to
    # LLM") every page junked as a card, visual or not.
    card = votes.get("card")
    if (card and flag != "junk") or (flag == "junk" and row.get("subtype") == "Cards"):
        return Case("bj_card", ("this",), {"card_clues": (card.get("type") if isinstance(card, dict) else card) or "card"})
    # 4) Removed 2026-12-16 (user: "please remove that middle page condition"; 57589924_48953552 p8): a kept page
    # with an empty middle is no longer sent (it was bj_header_only, 53f757a0).
    # 5) 2026-12-16 (user: "headerbox with Operative Note or Office Note and header and then blank. Marked as Junk ->
    # Sent for test"): the rules' title box over a blank page (S21) is checked on itself and the next page.
    # 6) 2026-12-16 (user; 65308488_55449263 p1: "Contents page not detected. R4d will junk but p(keep) > 99% ... Can
    # this be sent to another llm where it can check for contents"): a contents page (R4d) the model's p(keep) kept.
    if flag == "not_blank_junk" and (votes.get("vetoed_by_model") in ("INDEX", "R4d") or votes.get("index_page")):
        return Case("bj_contents", ("this",), {"index": str(votes.get("index_page") or "a contents list")[:120]})
    # 2026-12-16 (user: "ask it to just check if it is a cover ... the image of the page should go alone").
    if flag == "junk" and votes.get("short_rule") == "S21":
        return Case("bj_title_cover", ("this",), {"title": str(row.get("reason") or "")[:80]})
    # 2026-12-20 (user: "Can the EMR cover sheet be sent to LLM also?"): R4i's EMR document cover gets the same check.
    if flag == "junk" and votes.get("emr_document_cover"):
        return Case("bj_title_cover", ("this",), {"title": str(votes.get("emr_document_cover"))[:80]})
    # 3) A short page junked -- 2026-12-20 (user: "All short pages junked go to LLM please! I thought that was rule"):
    # every one, whichever rule or the model junked it (was only the continuation rules).
    if flag == "junk" and votes.get("is_short"):
        return Case("bj_spill_over", ("this", "previous"),
                    {"prev_verdict": prev_verdict, "reason": str(row.get("reason") or "")[:160]})
    # 7) 2026-12-29 (user: "Short page No - Send previous and next pages too.. Ask if it is cover then ask it to mark it
    # as Junk. If it has information like encounter date and all not present in next page it shouldn't be junked"):
    # every short page the rules kept, with the previous and next pages.
    # 8) 2026-12-29 (user: "Non readable Junk Page ... ensure this is also sent to LLM"; 65330264_55449229 p55): a junked
    # page the OCR could not read well (engines agree on under UNREADABLE_MATCH of words): the LLM reads the image.
    rate = stats.get("ocr_match_rate")
    if flag == "junk" and isinstance(rate, (int, float)) and float(rate) < UNREADABLE_MATCH:
        return Case("bj_unreadable_junked", ("this",), {"prev_verdict": prev_verdict})
    # Not a page kept for carrying the previous section on (S7, S19) or for a signature (S8, S11): never junked anyway.
    if flag == "not_blank_junk" and votes.get("is_short") and votes.get("short_rule") not in SHORT_KEPT_SKIP:
        return Case("bj_short_kept", ("previous", "this", "next"),
                    {"prev_verdict": prev_verdict, "reason": str(row.get("reason") or "")[:160]})
    # 9) 2026-12-29 (user: "Low confidence Blank Junk isn't sent to LLM? < some threshold"; 56176470_48216854 p177, kept
    # at 30%): any other page whose blank / junk confidence is under UNSURE_BELOW, with both neighbours.
    try:
        unsure = float(row.get("confidence")) < UNSURE_BELOW
    except (TypeError, ValueError):
        unsure = False
    if unsure and votes.get("short_rule") not in SHORT_KEPT_SKIP:
        return Case("bj_unsure", ("previous", "this", "next"), {"prev_verdict": prev_verdict, "few_words": _few_words(text)})
    return None


def _few_words(text: Optional[str]) -> bool:
    return len(re.findall(r"[A-Za-z0-9]+", text or "")) <= UNSURE_FEW_WORDS


def _invoice_worded(text: Optional[str]) -> bool:
    """An invoice keyword on the page, and not a payment terms page (2026-12-23, user: "Junked payment terms
    shouldnt come as invoice")."""
    from modules.blank_junk import method

    return (bool(method.INVOICE_KEYWORD.search(text or "")) and method.terms_text(text or "") is None
            and bool(DOLLAR_AMOUNT.search(text or "")))


# 2026-12-30 (user): the invoice question needs a real amount ("Amount Due TBD" alone does not fire): a $ figure, or a
# money figure with cents ("You Owe 30.00", a records invoice with no $ sign, 2026-12-23).
DOLLAR_AMOUNT = re.compile(r"\$\s?\d[\d,]*(?:\.\d{2})?|(?<![\d.,/])\d{1,3}(?:,\d{3})*\.\d{2}(?![\d/])")


def _record_invoice_signs(text: Optional[str]) -> bool:
    """Invoice signs (method.invoice_signs, or an Invoice title) and a real amount."""
    from modules.blank_junk import method

    t = text or ""
    return bool(method.invoice_signs(t) or method.INVOICE_WORD_TITLE.search(t)) and bool(DOLLAR_AMOUNT.search(t))


def _invoice_signs(text: Optional[str]) -> str:
    from modules.blank_junk import method

    found = method.invoice_signs(text or "")
    if found:
        return found
    return ", ".join(dict.fromkeys(" ".join(m.group(0).lower().split())
                                   for m in method.INVOICE_KEYWORD.finditer(text or "")))[:120] or "invoice wording"


def junked_as_invoice(row: dict[str, Any]) -> bool:
    """The rules' / model's Junk / Invoice (code CODE_INVOICE, stored Junk / Others since 2026-12-21)."""
    from modules.blank_junk.classify import CODE_INVOICE

    return row.get("code") == CODE_INVOICE


UNREADABLE_MATCH = 0.50
UNSURE_BELOW = 0.50  # bj_unsure: blank / junk confidence under this goes to the LLM
UNSURE_FEW_WORDS = 50  # bj_unsure may junk a long kept page only when it has at most this many words
SHORT_KEPT_SKIP = ("S1", "S7", "S8", "S11", "S19")


def checked(task: str, found: Optional[dict[str, Any]], prev_verdict: Optional[str] = None,
            page_text: Optional[str] = None) -> Optional[dict[str, Any]]:
    """{flag, junk_subtype, confidence} from the answer, or None when it is not usable. A card answer:
    card front / back -> Junk / Cards, not a card -> Main. Confidence: the LLM's, at most 0.90. ``continues_note``
    never decides (2026-12-30, user); ``prev_verdict`` is kept for the callers."""
    from modules import confidence as conf
    from modules.blank_junk.stage import SUBTYPE_DB

    if not isinstance(found, dict):
        return None
    verdict = str(found.get("verdict") or "").strip().lower()
    if task == "bj_card":
        verdict = {"card_front": "junk", "card_back": "junk", "not_card": "main"}.get(verdict, "")
        subtype = "Cards" if verdict == "junk" else None
    elif task == "bj_invoice":
        # 2026-12-21 (user): invoice -> Main, Page Type Invoice; junk -> its category (never Invoice); main -> Main,
        # through the later stages as any page.
        invoice = verdict == "invoice"
        verdict = {"invoice": "main", "junk": "junk", "main": "main"}.get(verdict, "")
        subtype = None
    elif task == "bj_contents":
        verdict = {"contents": "junk", "not_contents": "main"}.get(verdict, "")
        subtype = "Others" if verdict == "junk" else None
    elif task in ("bj_title_cover", "bj_short_kept"):
        # bj.short_header_end (2026-12-19) answers main / junk; the old prompt's cover / not_cover still read.
        verdict = {"cover": "junk", "not_cover": "main"}.get(verdict, verdict)
        subtype = ("Cover Page" if not str(found.get("junk_subtype") or "").strip() else None) if verdict == "junk" else None
    else:
        subtype = None
    # 2026-12-30 (user): continues_note never decides; only the verdict sets main / junk / blank.
    flag = {"main": "not_blank_junk", "junk": "junk", "blank": "blank"}.get(verdict)
    if flag is None:
        return None
    if flag == "junk" and subtype is None:
        # The doc's subtypes onto the stored ones ("Continuation" has none of its own: Others).
        subtype = SUBTYPE_DB.get(str(found.get("junk_subtype") or "").strip().casefold(), "Others")
    out = {"flag": flag, "junk_subtype": subtype, "confidence": conf.after_llm_capped(found.get("confidence"))}
    if task == "bj_invoice":
        out["invoice"] = invoice
        # 2026-12-23 (user: "if invoice is confirmed - then get the invoice date too"), checked on the page.
        when = _invoice_date(found.get("invoice_date"), page_text) if invoice else None
        if when:
            out["invoice_date"] = when
    return out


def _invoice_date(value: Any, page_text: Optional[str]) -> Optional[str]:
    """The LLM's invoice date as YYYY-MM-DD when that date is written on the page (any common format), else None."""
    from datetime import date

    try:
        day = date.fromisoformat(str(value or "").strip()[:10])
    except ValueError:
        return None
    if page_text is None:
        return day.isoformat()
    text = page_text or ""
    m, d, y = day.month, day.day, day.year
    forms = {f"{m}/{d}/{y}", f"{m:02d}/{d:02d}/{y}", f"{m}/{d}/{y % 100:02d}", f"{m:02d}/{d:02d}/{y % 100:02d}",
             f"{m}-{d}-{y}", f"{m:02d}-{d:02d}-{y}", day.isoformat(), day.strftime("%B %-d, %Y"), day.strftime("%b %-d, %Y"),
             day.strftime("%B %d, %Y"), day.strftime("%b %d, %Y")}
    folded = " ".join(text.split()).casefold()
    return day.isoformat() if any(f.casefold() in folded for f in forms) else None


def ready() -> bool:
    from modules.llm_assist.stage import status

    return bool(status(MODULE)["ready"])


def run(chart_id: int, chart_name: str, pages: list[dict[str, Any]], rows: list[dict[str, Any]],
        headers_by_id: dict[int, tuple[str, ...]]) -> dict[str, Any]:
    """Find each page's case and ask the LLM (no budget, no database connection held). 2026-12-12 (user):
    the stage's own verdict stays Extracted and Final; a usable answer is kept for Final (LLM) in
    staging/llm_answers.json (common/llm_answers). Rows in staging/llm_checks.csv."""
    from common import llm_answers, llm_checks, llm_flags, llm_usage
    from common.db import connect, get_ocr_texts
    from modules.llm_assist import layout

    llm_flags.record(chart_name, MODULE, {}, {})  # the old LLM stage's B rows (asked here now)
    ordered = sorted(pages, key=lambda p: (int(p.get("page_number") or 0), p["id"]))
    by_row = {int(r["page_id"]): r for r in rows}
    with connect() as conn:
        raws = {e: get_ocr_texts(conn, chart_id, e) for e in layout.ENGINES}

    def page_raws(pid: int) -> dict[str, Any]:
        return {e: raws[e].get(pid) for e in layout.ENGINES}

    cases: dict[int, Case] = {}
    own_texts: dict[int, str] = {}  # in memory only: the invoice date is checked on it (never logged)
    for i, page in enumerate(ordered):
        pid = page["id"]
        row = by_row.get(pid)
        if row is None:
            continue
        prev_p = ordered[i - 1] if i > 0 else None
        next_p = ordered[i + 1] if i + 1 < len(ordered) else None
        engine = layout.shared_engine([page_raws(pid)] + ([page_raws(prev_p["id"])] if prev_p else []))
        own_layout = layout.layout_text(page_raws(pid), engine)[0]
        prev_layout = layout.layout_text(page_raws(prev_p["id"]), engine)[0] if prev_p else None
        own_text = layout.plain_text(page_raws(pid))
        own_texts[pid] = own_text
        case = detect(row, text=own_text, layout=own_layout,
                      previous_row=by_row.get(prev_p["id"]) if prev_p else None, previous_layout=prev_layout,
                      next_row=by_row.get(next_p["id"]) if next_p else None, headers=headers_by_id.get(pid) or ())
        # 2026-12-31 (user: "B16 I am okay to remove"): a case whose scenario the registry marks Skip is not sent.
        if case is not None and not _sendable(case):
            case = None
        if case is not None:
            carried = own_list_header(own_layout) or (
                carried_list_header(prev_layout) if _verdict(by_row.get(prev_p["id"]) if prev_p else None) == "main" else None)
            # 2026-12-15 (user: "Why should it even go to LLM.. page header Visit Diagnosis and Care timeline"): a page
            # the rules keep that has such a list (its own, or carried on from the previous page) is not sent at all.
            if carried and _verdict(row) == "main":
                continue
            if carried:
                case.values.setdefault("carried_list", carried)
            if provider_signed(own_text, (row.get("votes") or {}).get("stats")):
                case.values["e_signed"] = True
            cases[pid] = case

    on = ready()
    position = {p["id"]: i for i, p in enumerate(ordered)}
    answers: dict[int, dict[str, Any]] = {}
    if on and cases:
        # 2026-12-19 (LLM design stage 4c): the scenario registry's prompts, the chart's cases batched (call group 3).
        from common.config import page_image_path
        from modules.llm_assist import batch

        items = []
        for pid, case in cases.items():
            i = position[pid]
            neighbours = {"previous": ordered[i - 1] if i > 0 else None, "this": ordered[i],
                          "next": ordered[i + 1] if i + 1 < len(ordered) else None}
            row = by_row.get(pid) or {}
            sid, facts, sends = scenario_facts(case, row, by_row.get(neighbours["previous"]["id"]) if neighbours["previous"] else None,
                                               by_row.get(neighbours["next"]["id"]) if neighbours["next"] else None)
            images = {}
            for which in sends:
                page = neighbours[which]
                path = page_image_path(chart_name, page["page_name"]) if page is not None else None
                if path is not None and path.is_file():
                    images[ROLES[which]] = path
            if "this" not in images:
                answers[pid] = {"error": "page image not read"}
                continue
            items.append(batch.Item(page_id=pid, asked=[sid], facts={sid: facts}, images=images, as_image=True,
                                    page_name=ordered[i]["page_name"]))
        found = batch.ask_items(GROUP, items, chart_id=chart_id, chart_name=chart_name) if items else {}
        for item in items:
            got = (found.get(item.page_id) or {}).get(item.asked[0]) or {"error": "no answer"}
            answers[item.page_id] = {**got, "prompt_version": got.get("version"), "scenario": item.asked[0]}

    log, changed, made_main = [], 0, []
    kept: dict[int, dict[str, Any]] = {}
    for page in ordered:
        pid = page["id"]
        row = by_row.get(pid) or {}
        based_on = {"verdict": _verdict(row), "subtype": row.get("subtype"), "confidence": row.get("confidence")}
        if pid not in answers:
            if pid in cases:
                log.append(llm_checks.row("blank_junk", page, cases[pid].task, case=cases[pid].task, sent=False,
                                          not_sent_why="BLANK_JUNK_LLM off or not configured", extracted=based_on))
            continue
        got = answers[pid]
        value = (checked(cases[pid].task, got.get("json"), cases[pid].values.get("prev_verdict"),
                         page_text=own_texts.get(pid))
                     if "error" not in got else None)
        # A page junked as an invoice that the LLM keeps junked is Junk / Others (2026-12-21, user).
        if value is not None and cases[pid].values.get("junk_invoice") and value["flag"] == "junk":
            value["junk_subtype"] = "Others"
        # bj_invoice: the LLM's category, else the page's own (a junked page the LLM keeps junked).
        if (value is not None and cases[pid].task == "bj_invoice" and value["flag"] == "junk"
                and not str((got.get("json") or {}).get("junk_subtype") or "").strip() and row.get("subtype")):
            value["junk_subtype"] = row.get("subtype")
        # 2026-12-14 (user: "Tell the LLM not to change decision unless very sure"): an answer that turns the
        # verdict round stands only at the LLM's own confidence of SURE_TO_CHANGE or more.
        # 2026-12-14 (user; 52784559_46399797 page 1, a full face sheet junked): on a long page the rules keep,
        # only a placeholder / retrieval answer may junk it.
        if (value is not None and value["flag"] in ("blank", "junk") and row.get("flag") not in ("blank", "junk")
                and not (row.get("votes") or {}).get("is_short") and cases[pid].task != "bj_placeholder"
                and not cases[pid].values.get("empty_body") and cases[pid].task != "bj_contents"
                and not (cases[pid].task == "bj_unsure" and cases[pid].values.get("few_words"))):
            got = {**got, "error": "a long kept page is junked only as a placeholder / retrieval sheet"}
            value = None
        # 2026-12-15 (user: "Visit diagnosis continuation LLM made it junk in like 10 cases"): a short page the rules
        # kept for carrying the previous page's last section on (S1) is checked, never junked, by the LLM.
        if (value is not None and value["flag"] in ("blank", "junk") and row.get("flag") not in ("blank", "junk")
                and ((row.get("votes") or {}).get("short_rule") == "S1" or cases[pid].values.get("carried_list"))):
            got = {**got, "error": "a page carrying the previous page's section on is never junked"}
            value = None
        # 2026-12-15 (user): never junks an electronically signed page, a placeholder for a missing note aside.
        if (value is not None and value["flag"] in ("blank", "junk") and row.get("flag") not in ("blank", "junk")
                and cases[pid].values.get("e_signed") and cases[pid].task != "bj_placeholder"):
            got = {**got, "error": "a signed page is never junked (only a 'note not downloaded' one)"}
            value = None
        # 2026-12-14 (user): an answer that junks a page it itself reads as signed is not used.
        if (value is not None and value["flag"] in ("blank", "junk") and row.get("flag") not in ("blank", "junk")
                and (got.get("json") or {}).get("signed") is True and cases[pid].task != "bj_placeholder"):
            got = {**got, "error": "a signed page is never junked"}
            value = None
        made_main_from = row.get("flag") in ("blank", "junk") and value is not None and value["flag"] == "not_blank_junk"
        # 2026-12-30 (user): a page the rules junked as Record Request/Transmittal is never made Main.
        if (made_main_from and row.get("flag") == "junk" and row.get("subtype") == "Record Request/Transmittal"
                and not (cases[pid].task == "bj_invoice" and value.get("invoice"))):
            got = {**got, "error": "a Record Request/Transmittal page is never made Main"}
            value = None
        # 2026-12-30 (user): a page that is only its FRAME is never made Main ("frame only").
        elif made_main_from and frame_only(row) and not visual_page(row):
            got = {**got, "error": "frame only: no line of its own, the rules' verdict stands"}
            value = None
        # 2026-12-30 (user): a junked / blank visual page is made Main only with "proof", a quote of printed clinical
        # text found in its OCR text (a photo of a person or a wound stays Junk / Others). Not the card question:
        # not_card hands the page back to the visual route.
        elif (made_main_from and visual_page(row) and cases[pid].task != "bj_card"
              and not proof_found((got.get("json") or {}).get("proof"), own_texts.get(pid))):
            got = {**got, "error": "visual page made Main without proof found on the page"}
            value = None
        # 2026-12-30 (user): the 0.90 bar on every answer that changes the verdict -- the flag or the junk subtype.
        changes = value is not None and (value["flag"] != row.get("flag") or (
            value["flag"] == "junk" and row.get("flag") == "junk" and value["junk_subtype"] != row.get("subtype")))
        if changes:
            raw = (got.get("json") or {}).get("confidence")
            try:
                sure = float(raw) >= SURE_TO_CHANGE
            except (TypeError, ValueError):
                sure = False
            if not sure:
                got = {**got, "error": f"not sure enough to change the verdict (confidence {raw}, needs {SURE_TO_CHANGE})"}
                value = None
        agrees = None
        if value is not None:
            kept[pid] = {"flag": value["flag"], "junk_subtype": value["junk_subtype"],
                         "confidence": value["confidence"], "task": cases[pid].task,
                         "model": got.get("model"), "prompt_version": got.get("prompt_version"),
                         "reason": str(((got.get("json") or {}).get("reason")) or "")[:200],
                         "empty_body": bool(cases[pid].values.get("empty_body")),
                         **({"invoice": value["invoice"]} if "invoice" in value else {}),
                         **({"invoice_date": value["invoice_date"]} if value.get("invoice_date") else {})}
            agrees = value["flag"] == row.get("flag") and (value["flag"] != "junk" or value["junk_subtype"] == row.get("subtype"))
            changed += 0 if agrees else 1
            if value["flag"] == "not_blank_junk" and row.get("flag") in ("blank", "junk"):
                made_main.append(pid)
        else:
            # 2026-12-12 (user): sent, answer not used -- Final (LLM) shows the field was asked.
            kept[pid] = {"method": "rejected", "task": cases[pid].task, "model": got.get("model"),
                         "error": str(got.get("error") or "answer not usable")[:200]}
        log.append(llm_checks.row(
            "blank_junk", page, cases[pid].task, case=cases[pid].task, sent=True, answer=got, extracted=based_on,
            kept=None if value is None else {"verdict": _verdict({"flag": value["flag"]}), "subtype": value["junk_subtype"]},
            method="llm" if value else "rejected", confidence=None if value is None else value["confidence"],
            agrees=agrees, error=None if value is not None else (got.get("error") or "answer not usable")))
    llm_answers.record(chart_name, "blank_junk", kept)
    llm_checks.record(chart_name, "blank_junk", log)
    llm_usage.record(chart_name, MODULE, "blank_junk", llm_checks.usage_rows(log, MODULE, "blank_junk"))
    return {"cases": {t: sum(1 for c in cases.values() if c.task == t) for t in sorted({c.task for c in cases.values()})},
            "asked": len(answers), "changed": changed, "made_main_page_ids": made_main, "llm_on": on}
