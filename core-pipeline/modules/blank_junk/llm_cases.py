"""The blank / junk LLM, asked inside the blank / junk stage (2026-12-12, user; overhaul doc stage 3).

The model and rules run first; seven doubtful cases then go to the LLM, each with the images it needs to
compare (one case per page, in this order):

  bj_card             the card rule found a card clue but is not sure (was B3)           this page's image
  bj_blank_with_text  verdict Blank, but more than 10 characters of text                 this + previous page
  bj_spill_over       a short page junked because its text is on the previous page, or
                      (S6 / S16, after a Main page) for having almost no words of its own  this + previous page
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

Duplicates are not decided here (the duplicates step after continuity). The answer is the page's LLM
verdict (``blank_junk_classification.llm_*``), its confidence the LLM's at most 0.90
(``confidence.after_llm_capped``); later stages read it (``common.db.get_blank_junk_final``).
Switch: BLANK_JUNK_LLM (under LLM_ENABLED); no budget. No page text is logged.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Optional

MODULE = "blank_junk"
SUBTYPES = ("Cards", "Continuation", "Cover Page", "Letter/Fax", "Record Request/Transmittal", "Invoice", "Others")
# Short-page rules that junk a page because its text is on the previous / next page (stage.short_verdict).
SPILL_RULES = ("S5", "SR", "S17", "S18")
# 2026-12-13 (user; 65242907_55368110 page 52 "Care Timeline", 65240069_55025546 page 10 "Flu-like
# symptoms"): a short page junked for having (almost) no words of its own after a Main page may be
# the note's tail carried over -- it goes to the continuation question too.
TAIL_RULES = ("S6", "S16")
MIN_BLANK_CHARS = 10
HEADER_BAND = 0.15
FOOTER_BAND = 0.92
HEADER_ONLY_MAX_LINES = 2
TITLE_MAX_WORDS = 5
UNSURE = (0.35, 0.65)
LOW_CONFIDENCE = 0.90  # 2026-12-13 (user): a blank / junk confidence below 90% goes to the LLM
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
    if any(BODY_FROM <= y < FOOTER_BAND and text for y, _, text in lines):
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


HANDWRITTEN_AREA_PCT = 25.0  # stage 1: over 25% handwritten -> Handwritten


def handwritten(stats: dict[str, Any]) -> bool:
    """Stage 1 called the page Handwritten (its document type, or over 25% of it handwritten)."""
    if str(stats.get("document_type") or "").strip().lower() == "handwritten":
        return True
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
    if flag == "duplicate":
        return None
    votes = row.get("votes") or {}
    # 2026-12-14 (user: "Invoice page - please dont junk or send to LLM"): a page the invoice step kept
    # (O2, Page Type Invoice) never goes to the LLM.
    if votes.get("rule") == "O2" or votes.get("invoice_evidence"):
        return None
    # 2026-12-15 (user: "Handwritten page never send to llm for junk"): a Handwritten page (stage 1's page kind)
    # is never sent; the rules' verdict stands.
    if handwritten(votes.get("stats") or {}):
        return None
    # 2026-12-15 (user: "Blank page unjunked ... do blank pages need to go to LLM?"; 52759763_44608457 page 31, a fax
    # header and a footer over nothing): a Blank page goes only when it has a line in its body, between the header
    # band and the footer band (bj_blank_with_text); never for any other case.
    if flag == "blank":
        no_body = bool(layout_lines(layout)) and not body_lines(layout)  # no layout: judged on the text alone
        if no_body or len(re.findall(r"[A-Za-z0-9]", text or "")) <= MIN_BLANK_CHARS:
            return None
        return Case("bj_blank_with_text", ("this", "previous"),
                    {"char_count": len((text or "").strip()), "model_conf": "unknown",
                     "prev_verdict": _verdict(previous_row), "subtypes": list(SUBTYPES)})
    stats = votes.get("stats") or {}
    visual = bool(stats.get("visual")) or stats.get("document_type") == "visual"
    if visual and flag == "junk":
        if row.get("subtype") == "Cards":
            card = votes.get("card")
            return Case("bj_card", ("this",), {"card_clues": (card.get("type") if isinstance(card, dict) else card) or "card"})
        return Case("bj_low_confidence", ("this", "previous"),
                    {"verdict": _verdict(row) if not row.get("subtype") else f"junk / {row['subtype']}",
                     "confidence": round(float(row.get("confidence") or 0.0), 2), "model_conf": "visual page",
                     "reason": str(row.get("reason") or "")[:160], "prev_verdict": _verdict(previous_row),
                     "subtypes": list(SUBTYPES)})
    p_junk = votes.get("p_junk")
    p = None if p_junk is None else float(p_junk)
    main = flag == "not_blank_junk"
    prev_verdict = _verdict(previous_row)
    model_conf = "unknown" if p is None else f"p(junk) {p:.2f}"
    card = votes.get("card")
    if card:
        cards = row.get("subtype") == "Cards"
        weak = cards and row.get("confidence") is not None and float(row["confidence"]) < float(threshold("B3", "confidence_below", 0.70))
        disagree = cards and p is not None and p < 0.5
        vetoed = main and bool(votes.get("vetoed_by_model"))
        if weak or disagree or vetoed:
            clues = card.get("type") if isinstance(card, dict) else card
            return Case("bj_card", ("this",), {"card_clues": clues or "card"})
    if flag == "blank" and len(re.findall(r"[A-Za-z0-9]", text or "")) > MIN_BLANK_CHARS:
        return Case("bj_blank_with_text", ("this", "previous"),
                    {"char_count": len((text or "").strip()), "model_conf": model_conf,
                     "prev_verdict": prev_verdict, "subtypes": list(SUBTYPES)})
    rule = votes.get("short_rule")
    # 2026-12-15 (user: "Do the fix for the short page. also flag it for llm check"): a short page kept because it
    # carries the previous page's last section on (S1: a Care Timeline / Visit Diagnoses line) goes to the LLM too.
    if main and rule == "S1":
        return Case("bj_low_confidence", ("this", "previous"),
                    {"verdict": "main", "confidence": round(float(row.get("confidence") or 0.0), 2),
                     "model_conf": model_conf, "reason": str(row.get("reason") or "")[:160],
                     "prev_verdict": prev_verdict, "subtypes": list(SUBTYPES)})
    if flag == "junk" and (rule in SPILL_RULES or (rule in TAIL_RULES and prev_verdict == "main")):
        return Case("bj_spill_over", ("this", "previous"),
                    {"prev_verdict": prev_verdict, "reason": str(row.get("reason") or "")[:160]})
    if main and votes.get("is_short"):
        found = header_line(new_lines(layout, previous_layout), headers)
        if found:
            return Case("bj_header_only", ("previous", "this", "next"),
                        {"header_text": found[0][:80], "is_known": found[1], "model_verdict": "main",
                         "model_conf": model_conf, "prev_verdict": prev_verdict, "prev_type": "unknown",
                         "next_verdict": _verdict(next_row), "next_type": "unknown"})
    if main:
        stub = placeholder_line(text)
        if stub:
            return Case("bj_placeholder", ("this",), {"placeholder_line": stub[:120], "model_conf": model_conf,
                                                      "prev_verdict": prev_verdict, "next_verdict": _verdict(next_row)},
                        send_text=True)
    # 2026-12-14 (user; 52744658_48213586 page 6, a signer's page under a fax header): a page with a signature
    # line is never a fax / cover case.
    if main and not SIGNATURE_LINE.search(text or ""):
        word = fax_word(text, short=bool(votes.get("is_short")))
        if word:
            return Case("bj_fax_cover", ("this",), {"matched_word": word.group(1).lower(), "model_verdict": "main",
                                                    "model_conf": model_conf, "next_verdict": _verdict(next_row),
                                                    "next_type": "unknown"}, send_text=True)
    # 2026-12-14 (user: "LLM is screwing up Lab Pages and consent forms ... I am okay not sending all types of
    # non short"): a long page the rules keep goes to the LLM only for a placeholder / retrieval or fax / cover clue
    # (above), never for a disagreement or a low confidence.
    # 2026-12-15 (user: "LLM needs to sort these"; 65228589_55150916 page 1, a banner and "Office Notes" over an
    # empty page): a kept page, short or not, whose body is empty goes as bj_header_only; its answer may junk it.
    if main:
        title = empty_body_title(layout)
        if title:
            # 2026-12-15 (user: "This is the first page of the document so ... the previous page wont be sent"):
            # an empty-body page is judged on itself and the next page only.
            return Case("bj_header_only", ("this", "next"),
                        {"header_text": title[:80], "is_known": False, "model_verdict": "main",
                         "model_conf": model_conf, "prev_verdict": prev_verdict, "prev_type": "unknown",
                         "next_verdict": _verdict(next_row), "next_type": "unknown", "empty_body": True})
    if main and not votes.get("is_short"):
        return None
    if p is not None:
        model_side = "junk" if p > 0.5 else "main"
        rule_side = "main" if main else "junk"
        if model_side != rule_side or UNSURE[0] <= p <= UNSURE[1]:
            return Case("bj_overturned", ("this", "previous"),
                        {"model_class": model_side, "model_prob": round(p if model_side == "junk" else 1 - p, 2),
                         "rule_code": votes.get("rule") or "rules", "rule_verdict": _verdict(row) if not row.get("subtype")
                         else f"junk / {row['subtype']}", "rule_reason": str(row.get("reason") or "")[:160],
                         "prev_verdict": prev_verdict, "subtypes": list(SUBTYPES)})
    confidence = row.get("confidence")
    below = float(threshold("bj_low_confidence", "confidence_below", LOW_CONFIDENCE))
    if confidence is not None and float(confidence) < below:
        return Case("bj_low_confidence", ("this", "previous"),
                    {"verdict": _verdict(row) if not row.get("subtype") else f"junk / {row['subtype']}",
                     "confidence": round(float(confidence), 2), "model_conf": model_conf,
                     "reason": str(row.get("reason") or "")[:160], "prev_verdict": prev_verdict,
                     "subtypes": list(SUBTYPES)})
    return None


# 2026-12-13 (user: "It has to unjunk in these cases"; 65242907_55368110 page 52, 65240069_55025546 page
# 10): the questions after a Main page also ask whether the page continues that note; yes -> Main,
# whatever the verdict (the LLM called a carried-over "Care Timeline" box junk while describing it).
# 2026-12-15 (user: "Blank page unjunked"): not bj_blank_with_text -- a blank page does not carry a note on.
CONTINUES_TASKS = ("bj_spill_over", "bj_overturned", "bj_low_confidence")


def checked(task: str, found: Optional[dict[str, Any]], prev_verdict: Optional[str] = None) -> Optional[dict[str, Any]]:
    """{flag, junk_subtype, confidence} from the answer, or None when it is not usable. A card answer:
    card front / back -> Junk / Cards, not a card -> Main. Confidence: the LLM's, at most 0.90. After
    a Main page, ``continues_note`` true makes the page Main (CONTINUES_TASKS)."""
    from modules import confidence as conf
    from modules.blank_junk.stage import SUBTYPE_DB

    if not isinstance(found, dict):
        return None
    verdict = str(found.get("verdict") or "").strip().lower()
    if task == "bj_card":
        verdict = {"card_front": "junk", "card_back": "junk", "not_card": "main"}.get(verdict, "")
        subtype = "Cards" if verdict == "junk" else None
    else:
        subtype = None
    if task in CONTINUES_TASKS and prev_verdict == "main" and found.get("continues_note") is True:
        verdict = "main"
    flag = {"main": "not_blank_junk", "junk": "junk", "blank": "blank"}.get(verdict)
    if flag is None:
        return None
    if flag == "junk" and subtype is None:
        # The doc's subtypes onto the stored ones ("Continuation" has none of its own: Others).
        subtype = SUBTYPE_DB.get(str(found.get("junk_subtype") or "").strip().casefold(), "Others")
    return {"flag": flag, "junk_subtype": subtype, "confidence": conf.after_llm_capped(found.get("confidence"))}


def ready() -> bool:
    from modules.llm_assist.stage import status

    return bool(status(MODULE)["ready"])


def run(chart_id: int, chart_name: str, pages: list[dict[str, Any]], rows: list[dict[str, Any]],
        headers_by_id: dict[int, tuple[str, ...]]) -> dict[str, Any]:
    """Find each page's case and ask the LLM (no budget, no database connection held). 2026-12-12 (user):
    the stage's own verdict stays Extracted and Final; a usable answer is kept for Final (LLM) in
    staging/llm_answers.json (common/llm_answers). Rows in staging/llm_checks.csv."""
    from concurrent.futures import ThreadPoolExecutor

    from common import llm_answers, llm_checks, llm_flags, llm_usage
    from common.db import connect, get_ocr_texts
    from modules.llm_assist import caller, layout
    from modules.llm_assist.stage import _canon_value

    llm_flags.record(chart_name, MODULE, {}, {})  # the old LLM stage's B rows (asked here now)
    ordered = sorted(pages, key=lambda p: (int(p.get("page_number") or 0), p["id"]))
    by_row = {int(r["page_id"]): r for r in rows}
    with connect() as conn:
        raws = {e: get_ocr_texts(conn, chart_id, e) for e in layout.ENGINES}

    def page_raws(pid: int) -> dict[str, Any]:
        return {e: raws[e].get(pid) for e in layout.ENGINES}

    cases: dict[int, Case] = {}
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
        case = detect(row, text=own_text, layout=own_layout,
                      previous_row=by_row.get(prev_p["id"]) if prev_p else None, previous_layout=prev_layout,
                      next_row=by_row.get(next_p["id"]) if next_p else None, headers=headers_by_id.get(pid) or ())
        if case is not None:
            carried = own_list_header(own_layout) or (
                carried_list_header(prev_layout) if _verdict(by_row.get(prev_p["id"]) if prev_p else None) == "main" else None)
            # 2026-12-15 (user: "Why should it even go to LLM.. page header Visit Diagnosis and Care timeline"): a page
            # the rules keep that has such a list (its own, or carried on from the previous page) is not sent at all.
            if carried and _verdict(row) == "main":
                continue
            if carried:
                case.values.setdefault("carried_list", carried)
            if e_signed(own_text):
                case.values["e_signed"] = True
            cases[pid] = case

    on = ready()
    position = {p["id"]: i for i, p in enumerate(ordered)}

    def ask(pid: int) -> dict[str, Any]:
        case = cases[pid]
        i = position[pid]
        neighbours = {"previous": ordered[i - 1] if i > 0 else None, "this": ordered[i],
                      "next": ordered[i + 1] if i + 1 < len(ordered) else None}
        text = None
        if case.send_text:
            text = layout.layout_text(page_raws(pid))[0]
        images = []
        if not case.send_text or not (text or "").strip():
            text = None
            labels = {"previous": "the previous page", "this": "this page", "next": "the next page"}
            for which in case.images:
                page = neighbours[which]
                if page is not None:
                    images.append((labels[which], caller.page_image(chart_name, page["page_name"])))
        return caller.ask(case.task, case.values, module=MODULE, text=text, images=images, chart_id=chart_id,
                          page_id=pid, codes=(case.task,))

    answers: dict[int, dict[str, Any]] = {}
    if on and cases:
        with ThreadPoolExecutor(max_workers=max(1, int(_canon_value("workers", 2)))) as pool:
            futures = {pid: pool.submit(ask, pid) for pid in cases}
        answers = {pid: f.result() for pid, f in futures.items()}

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
        value = (checked(cases[pid].task, got.get("json"), cases[pid].values.get("prev_verdict"))
                     if "error" not in got else None)
        # 2026-12-14 (user: "Tell the LLM not to change decision unless very sure"): an answer that turns the
        # verdict round stands only at the LLM's own confidence of SURE_TO_CHANGE or more.
        # 2026-12-14 (user; 52784559_46399797 page 1, a full face sheet junked): on a long page the rules keep,
        # only a placeholder / retrieval answer may junk it.
        if (value is not None and value["flag"] in ("blank", "junk") and row.get("flag") not in ("blank", "junk")
                and not (row.get("votes") or {}).get("is_short") and cases[pid].task != "bj_placeholder"
                and not cases[pid].values.get("empty_body")):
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
                and cases[pid].values.get("e_signed")):
            got = {**got, "error": "an electronically signed page is never junked (only a 'note not downloaded' one)"}
            value = None
        # 2026-12-14 (user): an answer that junks a page it itself reads as signed is not used.
        if (value is not None and value["flag"] in ("blank", "junk") and row.get("flag") not in ("blank", "junk")
                and (got.get("json") or {}).get("signed") is True and cases[pid].task != "bj_placeholder"):
            got = {**got, "error": "a signed page is never junked"}
            value = None
        if value is not None and value["flag"] != row.get("flag"):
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
                         "empty_body": bool(cases[pid].values.get("empty_body"))}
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
