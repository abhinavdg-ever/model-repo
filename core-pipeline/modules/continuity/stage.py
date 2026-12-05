"""Stage: document continuity → ``page_continuity_results``.

Runs after page type and DOS. Scores every gap between consecutive pages (``engine``)
and groups the pages into documents and junk segments. It
writes only the grouping; Final values are written by the ``imaging_final`` stage.

The key/value extraction's staging (``<chart>/staging/extraction.json``) is the first
source for every per-page fact the scorer needs:

* **DOS trust** — the tier of the staged DOS row behind the page's Extracted DOS
  (service / admit / discharge = a label, weak = an edge keyword, keyless);
* **printed page number** — the selected ``page_no`` row (N of M);
* **signature** — accepted ``electronic_signature`` rows: any one signs the page, one in
  the footer signs its closing lines;
* **visit number** — accepted ``member_id`` rows whose key is an encounter-type ID
  (FIN, CSN, account, visit);
* **section headings** — accepted ``heading_heron`` section rows, beside the OCR JSON's.

The text regexes and the provider-signature CSV fill in where the staging has nothing.
Writes the grouping to ``page_continuity_results`` (the original columns: documents and junk
groups share ``document_seq``; ``score`` is the Break Before), every score and signal of
every gap to ``<chart>/staging/continuity.json``, and ``imaging/<chart>_continuity.csv``
for review-ui Local Mode.
"""
from __future__ import annotations

import json
import logging
from datetime import date, datetime, timezone
from typing import Any, Optional

from common.db import (
    connect,
    get_additional_page_details_map,
    get_blank_junk_final,
    get_dos_map,
    get_ocr_texts,
    get_page_classification_map,
    get_quality_map,
    page_type,
    revise_blank_junk_final,
    upsert_continuity,
)
from common.config import staging_dir
from common.db.paths import imaging_csv, write_csv
from apps.worker.stages._support import (
    INVOICE_DECIDED_BY, best_page_text, blank_junk_weights, mark_completed, pass1_ruled_out, pass2_undone_ids, stage_run,
)
from modules.blank_junk.method import text_is_visual
from modules.continuity.engine import (
    PageInput,
    assign,
    load_rules,
    text_lines,
    trust_points,
)
from modules.continuity import duplicates
from modules.continuity.layout import load_pages, page_layout
from modules.continuity.signature import has_signature_section, signed_page_names
from modules.extraction.dos.extract import TIER_RANK
from modules.extraction.member_id.id_types import guess_id_type
from modules.extraction.util.dates import canonical_date
from modules.page_classify import result as page_result

logger = logging.getLogger(__name__)

STAGE = "continuity"

CONTINUITY_COLS = [
    "chart_name",
    "page_name",
    "page_number",
    "kind",
    "document",
    "segment",
    "continuation",
    "tag",
    "position",
    "page_in_document",
    "relation",
    "break_before",
    "break_after",
    "confidence",
    "confidence_level",
    "decided_by",
    "link_strength",
    "start_confirmed",
    "page_no",
    "page_total",
    "page_type",
    "dos_from",
    "dos_to",
    "dos_trust",
    "section_headers",
    "layout_source",
    "evidence",
    "score",
    "review_required",
]


def _iso(value: Any) -> str:
    if isinstance(value, date):
        return value.isoformat()
    return str(value or "")


def _printed(details: Optional[dict[str, Any]]) -> Optional[tuple[int, int]]:
    """The printed ``page N of M`` the key/value stage stored (additional_page_details)."""
    if not details:
        return None
    try:
        number = int(details.get("printed_page_no") or 0)
        total = int(details.get("printed_page_total") or 0)
    except (TypeError, ValueError):
        return None
    return (number, total) if 1 <= number <= total else None


def _staged_printed(staged: Any, max_total: int) -> Optional[tuple[int, int]]:
    for row in staged.selected("page_no") if staged else []:
        try:
            number, total = int(row.get("page_no") or 0), int(row.get("page_total") or 0)
        except (TypeError, ValueError):
            continue
        if 1 <= number <= total <= max_total:
            return number, total
    return None


def _staged_trust(staged: Any, dos_from: str) -> Optional[int]:
    """Points for how the page's Extracted DOS was found: the best tier among the staged
    DOS rows that read that date; None when the staging has no such row."""
    if not staged or not dos_from:
        return None
    tiers = [
        str(row.get("tier") or "")
        for row in staged.accepted("dos")
        if canonical_date(str(row.get("dos_from") or row.get("value") or "")) == dos_from
    ]
    if not tiers:
        return None
    return trust_points(min(tiers, key=lambda t: TIER_RANK.get(t, 9)))


def _signed_anywhere(text: str, extracted: bool) -> bool:
    """Signed somewhere (2026-11-22, user; Brief 3 signature types): the extraction's accepted
    e-signature, or a signature in the text that is not only a header "Signed by" (page metadata) or a
    lab / radiologist signature inside a result block. Still the signature_break hard rule's input."""
    from modules.continuity.ml.clues import signature_kinds

    kinds = signature_kinds(text)
    return extracted or kinds["sig_end_tail"] or kinds["sig_before_section"] or (
        has_signature_section(text) and not kinds["sig_header"] and not kinds["sig_embedded"])


def _signed_at_end(text: str, extracted_in_footer: bool) -> bool:
    """Signed at the end of the note: the last signature, in the closing lines, with no other section
    (Additional Documentation, an addendum, results) after it on the page."""
    from modules.continuity.ml.clues import signature_kinds

    kinds = signature_kinds(text)
    if kinds["sig_before_section"]:
        return False
    return kinds["sig_end_tail"] or (extracted_in_footer and not kinds["sig_embedded"])


def _staged_signature(staged: Any) -> tuple[bool, bool]:
    """(signed anywhere, signed in the closing lines) from the accepted e-signatures."""
    rows = staged.accepted("electronic_signature") if staged else []
    return bool(rows), any(str(row.get("region") or "") == "footer" for row in rows)


def _staged_visits(staged: Any) -> frozenset[str]:
    """Encounter / visit / FIN / CSN / account numbers the extraction accepted."""
    return frozenset(
        str(row.get("value") or "").strip().casefold()
        for row in (staged.accepted("member_id") if staged else [])
        if str(row.get("value") or "").strip() and guess_id_type(str(row.get("key") or "")) == "encounter"
    )


def _staged_sections(staged: Any) -> list[dict[str, Any]]:
    return [
        {"text": str(row.get("text") or ""), "matched_canonical": "", "top": None}
        for row in (staged.rows("heading_heron") if staged else [])
        if row.get("accepted") and row.get("kind") == "section" and row.get("text")
    ]


def _tail_text(lines: list[Any], fraction: float = 0.33) -> str:
    """The page's last third of lines: where a closing signature sits."""
    if not lines:
        return ""
    keep = max(1, int(round(len(lines) * fraction)))
    return "\n".join(line.text for line in lines[-keep:])


STAGING_FILE = "continuity.json"
# 2026-12-05 (user: one continuity JSON): the old side files; their content is continuity.json's
# "detail" (every signal of every gap) and "model_check" (the model vs the rules); an old copy
# from an earlier run is removed.
DETAIL_FILE = "continuity_detail.json"


def scores_path(chart_name: str):
    return staging_dir(chart_name) / STAGING_FILE


# Each signal in words, for continuity.json's "because" (2026-10-23, user: make it simple).
_SAYS = {
    "different_dos": "different DOS",
    "same_dos": "same DOS",
    "pagination_follows": "page numbers run on",
    "signed_in_tail": "previous page signed at its end",
    "signed_anywhere": "previous page signed",
    "last_numbered_page": "previous page is its last numbered page",
    "has_title": "title at the top",
    "visit_heading": "visit heading",
    "page_type_change": "page type changes",
    "junk_run": "junk pages begin or end",
    "says_continued": "says continued",
    "sections_forward": "sections run on in order",
    "same_visit_number": "same visit number",
    "text_start": "where the text starts",
    "same_header_line": "same header line",
    "same_footer_line": "same footer line",
    "wording_char": "wording runs on",
    "wording_word": "wording runs on (words)",
    "same_junk_kind": "same kind of junk",
    "blank_between": "blank page between",
    "cut_mid_sentence": "previous page ends mid-sentence",
    "starts_mid_thought": "starts mid-sentence",
    "same_page_type": "same page type",
}


def _because(gap: dict[str, Any]) -> list[str]:
    """The gap's strongest reasons in words, strongest first (at most four), after any
    rule that forced it."""
    out: list[str] = []
    evidence = gap.get("evidence") or {}
    if evidence.get("demographics_boundary"):
        out.append("Demographics page beside another kind of page: always a break")
    parts = {**(gap.get("ending") or {}), **(gap.get("opening") or {}), **(gap.get("pair") or {})}
    for name, value in sorted(parts.items(), key=lambda kv: -abs(kv[1]))[:4]:
        if name == "page_fill":
            words = "previous page ends early" if value > 0 else "previous page is full"
        elif name == "visit_heading" and evidence.get("visit_heading"):
            words = f"visit heading '{evidence['visit_heading']}'"
        else:
            words = _SAYS.get(name, name.replace("_", " "))
        out.append(f"{words} {value:+g}")
    if gap.get("final_pass"):
        out.append(f"final pass: {gap['final_pass']}")
    return out


def _gap_view(gap: Optional[dict[str, Any]], edge: str) -> Any:
    if not gap:
        return edge
    return {
        "decision": "Break" if gap.get("decision") == "break" else "Same document",
        "score": gap.get("score"),
        "sure": gap.get("level"),
        "because": _because(gap),
    }


def _features(gap: Optional[dict[str, Any]]) -> dict[str, Any]:
    """Every signal of one gap with its score (ending, opening and pair parts), strongest first."""
    parts = {**((gap or {}).get("ending") or {}), **((gap or {}).get("opening") or {}), **((gap or {}).get("pair") or {})}
    return {name: value for name, value in sorted(parts.items(), key=lambda kv: -abs(kv[1]))}


def _pairs_view(inputs: list[PageInput], rows: list[dict[str, Any]],
                model_pairs: Optional[dict[tuple[int, int], dict[str, Any]]]) -> list[dict[str, Any]]:
    """2026-11-28 (user): one entry per pair of consecutive pages -- p1, p2, the features (each
    signal and its points), the rules' score and decision, the clue model's P(break) and clues
    (when it ran; it compares content pages, so its pair may skip junk pages between), and the
    final decision."""
    out: list[dict[str, Any]] = []
    model_by_first = {a: (b, d) for (a, b), d in (model_pairs or {}).items()}
    # 2026-11-28 (user): the text continuity (closing paragraph -> opening paragraph) of every
    # consecutive pair, junked short pages included; and of each junk / blank / duplicate page
    # against the last content page before it when that is not its neighbour.
    from modules.continuity.engine import text_continuity

    consecutive = [(i, i + 1) for i in range(len(inputs) - 1)]
    back: list[tuple[int, int]] = []
    last_main: Optional[int] = None
    for i, item in enumerate(inputs):
        if item.kind != "main" and last_main is not None and last_main != i - 1:
            back.append((last_main, i))
        if item.kind == "main":
            last_main = i
    try:
        wording = text_continuity(inputs, consecutive + back)
    except Exception as exc:  # noqa: BLE001 - a debugging measure must never stop continuity
        logger.warning("continuity text measure skipped: %s", str(exc)[:200])
        wording = {}
    text_probs: dict[tuple[int, int], tuple[float, float]] = {}
    try:
        from modules.continuity.ml import text_model

        keys = consecutive + back
        scored = text_model.score([(inputs[a].text or "", inputs[b].text or "") for a, b in keys]) if keys else None
        if scored:
            text_probs = dict(zip(keys, scored))
    except Exception as exc:  # noqa: BLE001
        logger.debug("continuity text model skipped: %s", exc)

    def text_view(key: tuple[int, int]) -> Optional[dict[str, Any]]:
        record = dict(wording.get(key) or {})
        if key in text_probs:
            record["text_model_p_break"] = round(text_probs[key][0], 4)
            record["text_model_p_continues"] = round(text_probs[key][1], 4)
        return record or None
    for (item, row), (nxt, nrow) in zip(zip(inputs, rows), zip(inputs[1:], rows[1:])):
        gap = row["signals"]["after"] or {}
        same = row["document_seq"] is not None and row["document_seq"] == nrow["document_seq"]
        entry: dict[str, Any] = {
            "p1": item.page_name, "p2": nxt.page_name,
            "p1_kind": item.kind, "p2_kind": nxt.kind,
            "features": _features(gap),
            "evidence": gap.get("evidence") or {},
            "rules": {"score": gap.get("score"), "level": gap.get("level"),
                      "decision": "Break" if gap.get("decision") == "break" else "Same document" if gap else None,
                      "final_pass": gap.get("final_pass")},
            "model": None,
            "text_continuity": None,
            "final_decision": "Same document" if same else "Break",
            "decided_by": nrow.get("decided_by"),
        }
        found = model_by_first.get(item.page_id)
        if found is not None:
            other, d = found
            entry["model"] = {"compared_with": next((i.page_name for i in inputs if i.page_id == other), None),
                              "p_break": d.get("p_break"), "decision": "Break" if d.get("break") else "Same document",
                              "decided_by": d.get("decided_by"), "clues": d.get("evidence")}
        index = len(out)
        entry["text_continuity"] = text_view((index, index + 1))
        out.append(entry)
    # A junk / blank page against the last content page before it (not its neighbour).
    for a, b in back:
        out.append({"p1": inputs[a].page_name, "p2": inputs[b].page_name, "p1_kind": inputs[a].kind,
                    "p2_kind": inputs[b].kind, "against": "last content page before it",
                    "text_continuity": text_view((a, b))})
    return out


CONTINUITY_ABOUT = {
    "what": "Where does one document end and the next begin? 'summary' has one plain-English row per pair of "
            "neighbouring pages; 'documents' lists the documents; 'pages' and 'pairs' below have every signal.",
    "fields": {
        "pages": "the two neighbouring pages, 'A -> B'",
        "result": "Same document | New document starts at B",
        "decided_by": "what settled it (the rules, the model, a fixed rule such as a demographics page)",
        "probability": "how sure the result is (the page's continuity confidence)",
        "model_chance_of_break": "the continuity model's chance that B starts a new document (when it ran)",
        "text_model_chance_of_break": "the text model's chance, from A's closing paragraph and B's opening one",
        "rules": "the rule score (positive = break, negative = runs on), how sure, and the rules' own answer",
        "reasons": "the strongest signals, in words, with their points",
        "text_flow": "does A end mid-sentence, does B start mid-thought, how alike the closing / opening wording is",
        "review": "Yes when a person should check B",
    },
}


def _summary_rows(pairs: list[dict[str, Any]], pages: dict[str, Any],
                  rows_by_name: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    """continuity.json 'summary' (2026-11-29, user): one plain-English row per neighbouring pair."""
    from common.staging_files import drop_empty, pct, yes_no

    out = []
    for pair in pairs:
        if pair.get("against"):
            continue
        a, b = pair["p1"], pair["p2"]
        row = rows_by_name.get(b) or {}
        rules = pair.get("rules") or {}
        model = pair.get("model") or {}
        text = pair.get("text_continuity") or {}
        gap = (pages.get(a) or {}).get("this_to_next")
        brk = pair.get("final_decision") == "Break"
        out.append(drop_empty({
            "pages": f"{a} -> {b}",
            "kinds": f"{pair.get('p1_kind')} -> {pair.get('p2_kind')}",
            "result": f"New document starts at {b}" if brk else "Same document",
            "decided_by": pair.get("decided_by"),
            "probability": pct(row.get("confidence")),
            "model_chance_of_break": pct(model.get("p_break")),
            "text_model_chance_of_break": pct(text.get("text_model_p_break")),
            "rules": drop_empty({"score": rules.get("score"), "how_sure": rules.get("level"),
                                 "answer": rules.get("decision")}),
            "reasons": (gap or {}).get("because") if isinstance(gap, dict) else None,
            "text_flow": drop_empty({
                "A ends mid-sentence": yes_no(text.get("ends_mid_sentence")) if text else None,
                "B starts mid-thought": yes_no(text.get("starts_mid_thought")) if text else None,
                "Wording alike (words)": pct(text.get("word_similarity")),
                "Wording alike (characters)": pct(text.get("char_similarity")),
            }),
            "review": yes_no(row.get("review_required")),
        }))
    return out


def _write_scores(chart_name: str, inputs: list[PageInput], rows: list[dict[str, Any]], rules: Any,
                  model_pairs: Optional[dict[tuple[int, int], dict[str, Any]]] = None,
                  model_check: Optional[dict[str, Any]] = None) -> str:
    """``continuity.json`` (the one continuity file, 2026-12-05): the documents, then each page's
    gap before (prev_to_this), gap after (this_to_next) and final result, in words; ``pairs``;
    ``model_check`` (where the clue model and the rules disagree); ``detail`` (every signal of
    every gap)."""
    documents: dict[int, dict[str, Any]] = {}
    detail_documents: dict[int, dict[str, Any]] = {}
    pages: dict[str, Any] = {}
    detail_pages = []
    for item, row in zip(inputs, rows):
        number = row["document_seq"]
        junk = row["segment_kind"] == "junk"
        if number is not None:
            doc = detail_documents.setdefault(number, {
                "document": number, "kind": row["segment_kind"], "pages": [],
                # A junk group has no visit: its DOS is skipped.
                "dos_from": "Skipped" if junk else row["final_dos_from"],
                "dos_to": "Skipped" if junk else row["final_dos_to"],
                "page_type": row["final_page_type"],
            })
            doc["pages"].append(item.page_name)
            documents.setdefault(number, {
                "document": number,
                "kind": "Junk" if junk else "Document",
                "page_type": row["final_page_type"],
                "dos": "Skipped" if junk else row["final_dos_from"],
                "pages": doc["pages"],
            })
        before, after = row["signals"]["before"], row["signals"]["after"]
        pages[item.page_name] = {
            "page": item.page_number,
            "kind": item.kind,
            "prev_to_this": _gap_view(before, "first page"),
            "this_to_next": _gap_view(after, "last page"),
            "final": {
                "document": number,
                "tag": row["label"],
                "page_type": row.get("final_page_type"),
                "dos": row.get("final_dos_from"),
                "review": bool(row["review_required"]),
            },
        }
        detail_pages.append({
            "page_name": item.page_name,
            "page_number": item.page_number,
            "kind": item.kind,
            "document": number,
            "label": row["label"],
            "tag": row["tag"],
            "break_before": row["break_before"],
            "break_after": row["break_after"],
            "decided_by": row["decided_by"],
            "confidence": row["confidence"],
            "confidence_level": row["confidence_level"],
            "review_required": row["review_required"],
            "dos_from": item.dos_from,
            "dos_trust": item.dos_trust,
            "printed": list(item.printed) if item.printed else None,
            "signed": item.signed,
            "signed_in_tail": item.signed_in_tail,
            "title": item.title_hit,
            "page_type": item.page_type,
            "visit_ids": sorted(item.visit_ids),
            "gap_before": before,
            "gap_after": after,
        })
    written_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    path = scores_path(chart_name)
    path.parent.mkdir(parents=True, exist_ok=True)
    # The encounter stage, which runs next, appends "encounters" to this file.
    payload: dict[str, Any] = {
        "version": 2,
        "chart_name": chart_name,
        "written_at": written_at,
        "documents": list(documents.values()),
        "pages": pages,
        # 2026-11-28 (user): every pair of consecutive pages -- features, rules / model, final.
        "pairs": _pairs_view(inputs, rows, model_pairs),
    }
    detail = {
        "version": 1,
        "chart_name": chart_name,
        "written_at": written_at,
        "canon_version": 4,
        "documents": list(detail_documents.values()),
        "pages": detail_pages,
    }
    try:
        summary = _summary_rows(payload["pairs"], pages, {i.page_name: r for i, r in zip(inputs, rows)})
    except Exception as exc:  # noqa: BLE001 - never lose the file over the summary
        logger.warning("continuity.json summary skipped: %s", exc)
        summary = []
    from common.staging_files import with_summary

    payload = with_summary(payload, CONTINUITY_ABOUT, summary)
    if model_check is not None:
        payload["model_check"] = model_check
    payload["detail"] = {k: v for k, v in detail.items() if k not in ("chart_name", "written_at")}
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(payload, indent=2, default=str), encoding="utf-8")
    tmp.replace(path)
    for old in (DETAIL_FILE, SHADOW_FILE):
        path.with_name(old).unlink(missing_ok=True)
    return str(path)


def _kind(final: Optional[dict[str, Any]]) -> str:
    flag = (final or {}).get("blank_junk_flag") or "not_blank_junk"
    if _content_copy(final) or _carried_copy(final):
        return "duplicate"  # an earlier run's duplicate content / carried-forward page: checked again
    return {"blank": "blank", "junk": "junk", "duplicate": "duplicate"}.get(flag, "main")


# A junk page inside a Progress Note made Main again carries this, then its junk subtype.
# 2026-11-03 (user), undone 2026-11-04, restored 2026-11-06 (user).
UNJUNK_MARK = "unjunked_in_progress_note:"
# 2026-11-08 (user): off for now. A page an earlier run unjunked is junk again (its subtype).
UNJUNK_IN_NOTES = False
# Junk that stays junk inside a note: blank / tiny / cover mark (R1, R2), a short page (blank_junk
# SHORT_MARK; the 2026-11-03 contained mark on older rows), a contents page (INDEX), and cards
# (junk_subtype Cards).
_KEEP_JUNK = ("R1", "R2", "short_page:", "short_page_contained_in_page_id:", "INDEX",
              # 2026-11-23 (user): Financials heading, model p(blank) over the cut; 2026-11-24: retrieval cover (RC) -- never undone.
              "RF", "RB", "RC",
              # 2026-11-28 (user): the same checks by their new IDs (R1a-f / R2a-c start with R1 / R2):
              # R4a Financials, R4b retrieval cover, R4c model p(blank), R4d contents page.
              "R4a", "R4b", "R4c", "R4d")


# 2026-11-29 (user): a junk page right after a content page (blank pages between at most) that
# shares its date of service and its visit number or running header line carries that page on:
# Main, and it joins that page's document (engine: PageInput.joins_previous).
CARRIED_ON_MARK = "unjunked_carried_on:"
UNJUNK_CARRIED_ON = True


def _unjunked(final: Optional[dict[str, Any]]) -> Optional[str]:
    """The junk subtype of a page an earlier run unjunked (inside a Progress Note, or carrying
    the page before it on)."""
    reason = str((final or {}).get("reason") or "")
    for mark in (UNJUNK_MARK, CARRIED_ON_MARK):
        if reason.startswith(mark):
            return reason[len(mark):].split(" (", 1)[0].strip() or "Others"
    return None


def text_dates(text: str) -> frozenset[str]:
    """The dates printed on a page, ISO form (kv_extract's date reader)."""
    from modules.blank_junk.method import ANY_DATE
    from modules.extraction.util.dates import canonical_date

    out = set()
    for found in ANY_DATE.finditer(text or ""):
        try:
            value = canonical_date(found.group(0))
        except Exception:  # noqa: BLE001 - a date it cannot read is no date
            value = None
        if value:
            out.add(str(value))
    return frozenset(out)


def _join_previous(inputs: list[PageInput], i: int) -> None:
    """Page i joins the content page before it (blank pages between at most) and, having no page
    type of its own (the stages after blank / junk skipped it as junk), reads as that page's kind."""
    item = inputs[i]
    item.joins_previous = True
    k = i - 1
    while k >= 0 and inputs[k].kind == "blank":
        k -= 1
    if k >= 0 and not item.page_type:
        source = inputs[k]
        item.page_type, item.page_subtype, item.names = source.page_type, source.page_subtype, source.names


def carries_on(
    inputs: list[PageInput], document: list[Any], i: int, page_dates: dict[Any, frozenset[str]], rules: Any,
) -> Optional[str]:
    """Why page i carries the content page before it on, else None (2026-11-29, user): that page
    (blank pages between at most) is in a document; its date of service is among page i's dates
    (kv_extract's, page i being junk has no DOS of its own); and the two share a visit number or
    the running header line. Returns e.g. "page 28: same DOS 2026-02-23, same visit number"."""
    from modules.continuity.engine import same_encounter

    if not UNJUNK_CARRIED_ON:
        return None
    k = i - 1
    while k >= 0 and inputs[k].kind == "blank":
        k -= 1
    if k < 0 or inputs[k].kind != "main" or document[k] is None:
        return None
    prev, page = inputs[k], inputs[i]
    dos = getattr(prev, "dos_from", "")
    if not dos or dos not in (page_dates.get(page.page_id) or frozenset()) | text_dates(getattr(page, "text", "")):
        return None
    same = same_encounter(prev, page, rules)
    why = [label for key, label in (("visit", "same visit number"), ("header", "same header line")) if same[key]]
    if not why:
        return None
    return f"page {prev.page_number}: same DOS {dos}, {', '.join(why)}"


def _unjunk_inside_notes(
    chart_id: int,
    chart_name: str,
    inputs: list[PageInput],
    rows: list[dict[str, Any]],
    bj: dict[int, dict[str, Any]],
    rules: Any,
    texts: Optional[dict[int, str]] = None,
) -> list[dict[str, Any]]:
    """2026-11-06 (user): continuity may undo a junk. A junk page whose nearest Main pages before
    and after it are in one document that opens on a Progress Note is a Main page again, unless
    it is a short page (R1 / R2 blank, tiny or cover mark; contained in a nearby page) or a card.
    Re-checked every run: a page no longer inside a note is junk again, with its subtype."""
    document = [row.get("document_seq") if row.get("segment_kind") == "main" else None for row in rows]
    first_type: dict[Any, str] = {}
    for item, doc in zip(inputs, document):
        if doc is not None and doc not in first_type:
            first_type[doc] = item.page_type or ""

    def inside_note(i: int) -> bool:
        if not UNJUNK_IN_NOTES:
            return False
        before = next((document[k] for k in range(i - 1, -1, -1) if document[k] is not None), None)
        after = next((document[k] for k in range(i + 1, len(inputs)) if document[k] is not None), None)
        return before is not None and before == after and first_type.get(before) == "Progress Note"

    from modules.blank_junk.stage import extracted_dos

    by_name = {getattr(item, "page_name", None): item.page_id for item in inputs}
    page_dates = ({by_name[name]: dates for name, dates in extracted_dos(chart_name).items() if name in by_name}
                  if UNJUNK_CARRIED_ON else {})
    by_id = {item.page_id: i for i, item in enumerate(inputs)}

    unjunk, rejunk = [], []
    carried: dict[Any, str] = {}  # page id -> why it carries the page before it on
    for i, item in enumerate(inputs):
        final = bj.get(item.page_id) or {}
        earlier = _unjunked(final)
        if item.kind == "junk" and earlier is None:
            reason = str(final.get("reason") or "")
            if item.junk_subtype == "Cards" or reason.startswith(_KEEP_JUNK):
                continue
            if inside_note(i):
                unjunk.append((item, item.junk_subtype or "Others"))
            else:
                why = carries_on(inputs, document, i, page_dates, rules)
                if why:
                    carried[item.page_id] = why
                    unjunk.append((item, item.junk_subtype or "Others"))
        elif earlier is not None:
            why = carries_on(inputs, document, i, page_dates, rules) if str(final.get("reason") or "").startswith(CARRIED_ON_MARK) else None
            if why:
                _join_previous(inputs, i)
            elif not inside_note(i):
                rejunk.append((item, earlier))
    if not (unjunk or rejunk):
        return assign(inputs, rules) if any(getattr(item, "joins_previous", False) for item in inputs) else rows
    with connect() as conn:
        for item, subtype in unjunk:
            why = carried.get(item.page_id)
            reason = (f"{CARRIED_ON_MARK}{subtype} (carries {why} on -> Main)" if why
                      else f"{UNJUNK_MARK}{subtype} (junk inside a Progress Note, not a short page -> Main)")
            revise_blank_junk_final(
                conn, item.page_id, blank_junk_flag="not_blank_junk", duplicate_of_page_id=None, reason=reason,
            )
            item.kind, item.junk_subtype = "main", ""
            item.text = (texts or {}).get(item.page_id) or item.text
            item.lines = item.lines or text_lines(item.text)
            if why:
                _join_previous(inputs, by_id[item.page_id])
        for item, subtype in rejunk:
            revise_blank_junk_final(
                conn, item.page_id, blank_junk_flag="junk", duplicate_of_page_id=None,
                reason=f"re-checked: no longer inside a Progress Note -> Junk / {subtype}", junk_subtype=subtype,
            )
            item.kind, item.junk_subtype = "junk", subtype
        _rewrite_junk_csv(conn, chart_id, chart_name)
    logger.info("continuity chart=%s junk inside a Progress Note / carrying the page before on: %d -> Main "
                "(%d carried on), %d back to junk", chart_name, len(unjunk), len(carried), len(rejunk))
    return assign(inputs, rules)


def _carried_copy(final: Optional[dict[str, Any]]) -> bool:
    """A Rule A / B duplicate an earlier run's date-of-service block made a plain Main page."""
    reason = str((final or {}).get("reason") or "")
    return duplicates.CARRIED_MARK in reason and duplicates.DOS_NOTE in reason


def _carried_original(final: Optional[dict[str, Any]]) -> Optional[int]:
    import re as _re

    found = _re.search(_re.escape(duplicates.CARRIED_MARK) + r"(\d+)", str((final or {}).get("reason") or ""))
    return int(found.group(1)) if found else None


def _content_copy(final: Optional[dict[str, Any]]) -> bool:
    """An exact duplicate an earlier run's date-of-service block made a "Copy of" page (blank /
    junk's own Copy of pages carry no DOS_NOTE: they are never duplicates)."""
    reason = str((final or {}).get("reason") or "")
    return (bool((final or {}).get("duplicate_of_page_id")) and duplicates.CONTENT_MARK in reason
            and duplicates.DOS_NOTE in reason)


def _review_duplicates(
    chart_id: int,
    chart_name: str,
    inputs: list[PageInput],
    rows: list[dict[str, Any]],
    texts: dict[int, str],
    bj: dict[int, dict[str, Any]],
    rules: Any,
) -> list[dict[str, Any]]:
    """The date-of-service block on duplicates (duplicates.dos_block, 2026-11-11, user): a
    blocked duplicate is a Main page again; a page an earlier run blocked is a duplicate again
    when the dates no longer differ. Documents are assigned again when anything changed."""
    from modules.blank_junk.stage import extracted_dos

    by_name = {item.page_name: item.page_id for item in inputs}
    dos = {by_name[name]: dates for name, dates in extracted_dos(chart_name).items() if name in by_name}
    blocked = duplicates.dos_block(inputs, rows, dos)
    earlier = {item.page_id for item in inputs
               if _content_copy(bj.get(item.page_id)) or _carried_copy(bj.get(item.page_id))}
    restore = [item for item in inputs if item.page_id in earlier and item.page_id not in blocked]
    if not blocked and not restore:
        return rows
    same = duplicates.exact_text(texts)
    by_id = {item.page_id: item for item in inputs}
    with connect() as conn:
        for page_id, (original, mine, theirs) in blocked.items():
            final = bj.get(page_id) or {}
            was = str(final.get("reason") or "")
            if page_id in earlier:  # blocked again: keep the duplicate reason it had
                was = duplicates.restored_reason(was, original)
            exact = same(page_id, original)
            revise_blank_junk_final(
                conn, page_id, blank_junk_flag="not_blank_junk",
                duplicate_of_page_id=original if exact else None,
                reason=duplicates.blocked_reason(original, exact, mine, theirs, was),
            )
            # A Main page with its original's page type (the stages after blank / junk skipped
            # it as a duplicate); its DOS is its document's, never its original's.
            item, source = by_id[page_id], by_id.get(original)
            item.kind, item.duplicate_of, item.text = "main", None, texts.get(page_id) or ""
            item.lines = item.lines or text_lines(item.text)
            if source is not None:
                item.page_type, item.page_subtype, item.names = source.page_type, source.page_subtype, source.names
                item.page_confidence, item.title_hit = source.page_confidence, source.title_hit
        for item in restore:
            final = bj[item.page_id]
            original = final.get("duplicate_of_page_id") or _carried_original(final)
            if not original:
                continue
            revise_blank_junk_final(
                conn, item.page_id, blank_junk_flag="duplicate", duplicate_of_page_id=original,
                reason=duplicates.restored_reason(str(final.get("reason") or ""), int(original)),
            )
        _rewrite_junk_csv(conn, chart_id, chart_name)
    logger.info("continuity chart=%s date-of-service block: %d duplicate(s) -> Main, %d restored",
                chart_name, len(blocked), len(restore))
    return assign(inputs, rules) if blocked else rows


SHADOW_FILE = "continuity_shadow.json"  # merged into continuity.json's "model_check" (2026-12-05)


def _ml_pages(inputs: list[PageInput], classification: dict[Any, dict[str, Any]]) -> tuple[list[PageInput], list[dict[str, Any]], dict[int, int]]:
    """The content pages in order, their clue records and the removed pages between them."""
    mains, records, gaps = [], [], {}
    removed = 0
    for item in inputs:
        if item.kind != "main":
            removed += 1
            continue
        if mains:
            gaps[len(mains) - 1] = removed
        removed = 0
        stored = page_result.stored(classification.get(item.page_id) or {})
        top = [str(t.get("path") or "").split(" > ")[0] for t in ((stored.get("leaf") or {}).get("model_top") or [])]
        mains.append(item)
        records.append({"text": item.text, "L1": item.page_type, "L2": stored.get("l2") or "",
                        "specialty": stored.get("specialty") or "", "top5_l1": list(dict.fromkeys(top)) or None,
                        "visual": item.visual})
    return mains, records, gaps


def _continuity_ml(chart_name: str, inputs: list[PageInput], rows: list[dict[str, Any]], rules: Any,
                   classification: dict[Any, dict[str, Any]]) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """The clue model's documents (``_continuity_ml_run``); any error in it keeps the rules' rows
    (2026-11-23, user: continuity must always run)."""
    from common.config import CONTINUITY_MODE

    try:
        return _continuity_ml_run(chart_name, inputs, rows, rules, classification)
    except Exception as exc:  # noqa: BLE001 - the model must never stop continuity
        reason = f"{type(exc).__name__}: {(str(exc).splitlines() or [''])[0][:200]}"
        logger.error("continuity chart=%s: the clue model failed (%s); the rules' documents are kept",
                     chart_name, reason)
        return rows, {"mode": CONTINUITY_MODE, "ran": False, "reason": f"model failed: {reason}"}


def _continuity_ml_run(chart_name: str, inputs: list[PageInput], rows: list[dict[str, Any]], rules: Any,
                       classification: dict[Any, dict[str, Any]]) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """CONTINUITY_MODE: rules -> the rows as they are; shadow -> the clue model runs too and every
    meeting point where it disagrees with the rules goes to continuity.json's "model_check" (page
    names, both decisions, P(break), the top clues; no text); ml -> the engine again with the
    model's decisions (same rows and columns). A missing model keeps the rules' rows."""
    from common.config import CONTINUITY_MODE
    from modules.continuity.ml import model as ml_model

    if CONTINUITY_MODE not in ("shadow", "ml"):
        return rows, {"mode": "rules"}
    mains, records, gaps = _ml_pages(inputs, classification)
    decisions = ml_model.decide(records, gaps)
    if decisions is None:
        return rows, {"mode": CONTINUITY_MODE, "ran": False, "reason": ml_model.status().get("reason")}
    pairs = {(a.page_id, b.page_id): d for a, b, d in zip(mains, mains[1:], decisions)}
    seq = {item.page_id: row.get("document_seq") for item, row in zip(inputs, rows)}
    disagree = []
    for (a, b), d in pairs.items():
        rules_break = seq.get(a) != seq.get(b)
        if rules_break != d["break"]:
            name = {i.page_id: i.page_name for i in mains}
            disagree.append({"page_before": name[a], "page_after": name[b], "rules": "break" if rules_break else "joined",
                             "model": "break" if d["break"] else "joined", "p_break": d["p_break"],
                             "decided_by": d["decided_by"], "evidence": d["evidence"]})
    summary = {"mode": CONTINUITY_MODE, "ran": True, "points": len(pairs), "disagreements": len(disagree),
               "model_breaks": sum(d["break"] for d in decisions),
               # For continuity.json's pairs; popped before the summary is stored.
               "_pairs": pairs}
    from common.staging_files import pct, with_summary

    rows_simple = [{
        "pages": f"{d['page_before']} -> {d['page_after']}",
        "written": ("the model's answer: " if CONTINUITY_MODE == "ml" else "the rules' answer: ")
        + ("New document" if (d["model"] if CONTINUITY_MODE == "ml" else d["rules"]) == "break" else "Same document"),
        "rules_say": "New document" if d["rules"] == "break" else "Same document",
        "model_says": "New document" if d["model"] == "break" else "Same document",
        "model_chance_of_break": pct(d.get("p_break")),
        "model_decided_by": d.get("decided_by"),
    } for d in disagree]
    body = with_summary(
        {"version": 2, "chart_name": chart_name,
         "updated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
         **{k: v for k, v in summary.items() if k != "_pairs"},
         "model": ml_model.status(), "disagreements": disagree},
        {"what": "Pairs of neighbouring content pages where the continuity model and the rules disagree "
                 "on whether a new document starts. CONTINUITY_MODE=ml: the model's answer is written; "
                 "shadow: the rules' answer is written. No page text.",
         "fields": {"pages": "the two content pages, 'A -> B' (junk pages between them are skipped)",
                    "written": "which answer went into continuity.json and the database",
                    "rules_say / model_says": "each side's answer",
                    "model_chance_of_break": "the model's chance that B starts a new document",
                    "model_decided_by": "the model's step that settled it (a hard rule, the clue model, ...)",
                    "points / disagreements / model_breaks": "pairs compared, pairs that disagree, breaks the model made"}},
        rows_simple)
    # 2026-12-05 (user: one continuity JSON): written by _write_scores as "model_check".
    summary["_model_check"] = body
    if CONTINUITY_MODE == "ml":
        rows = assign(inputs, rules, model=pairs)
    logger.info("continuity ML chart=%s mode=%s points=%d disagreements=%d", chart_name, CONTINUITY_MODE,
                len(pairs), len(disagree))
    return rows, summary


def _rewrite_junk_csv(conn: Any, chart_id: int, chart_name: str) -> None:
    """The junk CSV after the duplicate check changed verdicts (as the blank / junk stage
    writes it)."""
    try:
        from modules.blank_junk.stage import _rewrite_csv
    except Exception:  # noqa: BLE001 - the CSV is a convenience; the database is the record
        logger.warning("continuity chart=%s: junk CSV not rewritten after the duplicate check", chart_name)
        return
    _rewrite_csv(conn, chart_id, chart_name)


def run(chart_id: int, *, force: bool = False) -> dict[str, Any]:
    with stage_run(chart_id, STAGE, force=force) as ctx:
        with connect() as conn:
            bj = get_blank_junk_final(conn, chart_id)
            prelim = get_ocr_texts(conn, chart_id, "tesseract")
            final1 = get_ocr_texts(conn, chart_id, "docling")
            final2 = get_ocr_texts(conn, chart_id, "azuredocintel")
            quality = get_quality_map(conn, chart_id)
            classification = get_page_classification_map(conn, chart_id)
            dos = get_dos_map(conn, chart_id)
            details = get_additional_page_details_map(conn, chart_id)
            # Pages pass 1 settled are read as before Final OCR 1 ran on them (2026-10-22):
            # their Tesseract text, no Final layout -- that OCR changes nothing downstream.
            # U1 (2026-11-29, user): a signed page pass 2 undid is read like any other page.
            settled = pass1_ruled_out(conn, chart_id) - pass2_undone_ids(conn, chart_id)

        from modules.extraction.stage import ensure_staging

        staging = ensure_staging(chart_id, ctx.chart_name)
        signed_names = signed_page_names(ctx.chart_name)
        json2 = load_pages(ctx.chart_name, "final2")
        json1 = load_pages(ctx.chart_name, "final1")

        rules = load_rules()
        # 2026-11-14: the weights continuity has always read (the page type's and the junk
        # verdict's pre-2026-11-14 confidences), so the new confidences change no break.
        junk_weights = blank_junk_weights(ctx.chart_name)
        # Continuity is chart-global: every page is an input even on a resume.
        inputs: list[PageInput] = []
        sources: dict[Any, str] = {}
        # Every page's own text, duplicates included, for the duplicate check.
        own_texts: dict[int, str] = {}
        for page in ctx.pages:
            page_id = page["id"]
            name = page["page_name"]
            final = bj.get(page_id)
            kind = _kind(final)
            staged = staging.page(name) if staging else None
            pass1_only = page_id in settled
            own_texts[page_id] = "" if kind == "blank" else best_page_text(
                final2=None if pass1_only else final2.get(page_id),
                final1=None if pass1_only else final1.get(page_id),
                prelim=prelim.get(page_id),
                quality_row=quality.get(page_id),
            )
            text = "" if kind in ("blank", "duplicate") else own_texts[page_id]
            lines, headers, source = (
                ([], [], "") if pass1_only else page_layout(json2.get(name), json1.get(name))
            )
            lines = lines or text_lines(text)
            sources[page_id] = source or "text"
            page_dos = dos.get(page_id) or {}
            dos_from = _iso(page_dos.get("date_of_service_from"))
            kind_row = classification.get(page_id) or {}
            sig_any, sig_tail = _staged_signature(staged)
            inputs.append(
                PageInput(
                    page_id=page_id,
                    page_name=name,
                    page_number=page.get("page_number"),
                    text=text,
                    lines=lines,
                    section_headers=headers + _staged_sections(staged),
                    # Pages are compared on their family (L1) and full type path.
                    page_type=page_result.family_of(kind_row),
                    page_subtype=kind_row.get("page_subtype") or "",
                    names=page_result.names_of(kind_row),
                    page_confidence=(
                        junk_weights[name] if kind_row.get("decided_by") == INVOICE_DECIDED_BY and name in junk_weights
                        else page_result.decision_confidence(kind_row)
                    ),
                    title_hit=bool(page_result.title_of(kind_row)) if page_result.stored(kind_row) else bool(kind_row.get("keyword_title_hit")),
                    dos_from=dos_from if kind == "main" else "",
                    dos_to=_iso(page_dos.get("date_of_service_to")) if kind == "main" else "",
                    dos_trust=(_staged_trust(staged, dos_from) or trust_points(None, rules)) if dos_from else None,
                    signed=_signed_anywhere(text, sig_any or name in signed_names),
                    signed_in_tail=_signed_at_end(text, sig_tail),
                    printed=_staged_printed(staged, rules.max_total) or _printed(details.get(page_id)),
                    visit_ids=_staged_visits(staged),
                    kind=kind,
                    junk_subtype=str((final or {}).get("junk_subtype") or "") if kind == "junk" else "",
                    junk_confidence=(
                        junk_weights[name] if kind == "junk" and junk_weights.get(name) is not None
                        else float(final["confidence"]) if kind == "junk" and (final or {}).get("confidence") is not None
                        else None
                    ),
                    duplicate_of=(
                        (final or {}).get("duplicate_of_page_id") or _carried_original(final)
                    ) if kind == "duplicate" else None,
                    visual=kind == "main" and text_is_visual(page_type(quality.get(page_id)), text),
                )
            )

        rows = assign(inputs, rules)
        # 2026-11-11 (user): two Progress Note pages whose documents' Final DOS differ are never
        # duplicates (Duplicate_Logic.md block 1).
        rows = _review_duplicates(chart_id, ctx.chart_name, inputs, rows, own_texts, bj, rules)
        # The short page contained in a nearby page is junked in blank / junk pass 2 since
        # 2026-11-03 (user); continuity reads it as any junk page.
        # 2026-11-06 (user): a junk page inside a Progress Note that is not a short page is Main.
        rows = _unjunk_inside_notes(chart_id, ctx.chart_name, inputs, rows, bj, rules, own_texts)
        # 2026-11-22 (Brief 3): the continuity clue model beside the rules (CONTINUITY_MODE).
        rows, ml_summary = _continuity_ml(ctx.chart_name, inputs, rows, rules, classification)
        model_pairs = ml_summary.pop("_pairs", None)
        model_check = ml_summary.pop("_model_check", None)
        scores_file = _write_scores(ctx.chart_name, inputs, rows, rules, model_pairs, model_check)

        csv_rows: list[dict[str, Any]] = []
        documents = junk_segments = 0
        with connect() as conn:
            for page, row, item in zip(ctx.pages, rows, inputs):
                page_id = page["id"]
                # Content and junk pages get a row (one numbering for documents and junk
                # groups); blank pages and duplicates have none (a duplicate takes its
                # original's values in imaging_final).
                if row["document_seq"] is not None and item.kind in ("main", "junk"):
                    upsert_continuity(conn, chart_id=chart_id, page_id=page_id, row=row)
                if page_id in ctx.todo:
                    mark_completed(conn, ctx, page_id)
                if row["segment_kind"] == "main" and row["tag"] in ("new", "standalone"):
                    documents += 1
                elif row["segment_kind"] == "junk" and row["tag"] in ("new", "standalone"):
                    junk_segments += 1
                csv_rows.append(
                    {
                        "chart_name": ctx.chart_name,
                        "page_name": page["page_name"],
                        "page_number": page.get("page_number"),
                        "kind": item.kind,
                        "document": row["document_seq"] or "",
                        "segment": (
                            f"Doc {row['document_seq']}" if row["segment_kind"] == "main"
                            else f"Junk {row['document_seq']}" if row["segment_kind"] == "junk" else ""
                        ),
                        "continuation": row["label"],
                        "tag": row["tag"] or "",
                        "position": row["position"] or "",
                        "page_in_document": row["seq"] or "",
                        "relation": row["relation"],
                        "break_before": "" if row["break_before"] is None else row["break_before"],
                        "break_after": "" if row["break_after"] is None else row["break_after"],
                        "confidence": "" if row["confidence"] is None else row["confidence"],
                        "confidence_level": row["confidence_level"],
                        "decided_by": row["decided_by"],
                        "link_strength": row["link_strength"] or "",
                        "start_confirmed": "y" if row["start_confirmed"] else ("n" if row["relation"] else ""),
                        "page_no": row["page_no"] or "",
                        "page_total": row["page_total"] or "",
                        "page_type": row["page_type"],
                        # A junk group has no visit: its DOS is skipped.
                        "dos_from": "Skipped" if row["segment_kind"] == "junk" else row["dos_from"],
                        "dos_to": "Skipped" if row["segment_kind"] == "junk" else row["dos_to"],
                        "dos_trust": item.dos_trust or "",
                        "section_headers": json.dumps(
                            [h.get("matched_canonical") or h.get("text") for h in row["section_headers"]]
                        ),
                        "layout_source": sources.get(page_id, ""),
                        "evidence": row["evidence"],
                        "score": "" if row.get("score") is None else row["score"],
                        "review_required": "y" if row.get("review_required") else ("n" if row["relation"] else ""),
                    }
                )

        path = write_csv(imaging_csv(ctx.chart_name, "continuity"), CONTINUITY_COLS, csv_rows)
        logger.info(
            "continuity chart=%s pages=%d documents=%d junk_segments=%d → %s",
            ctx.chart_name, len(rows), documents, junk_segments, path,
        )
        return {
            "chart_id": chart_id,
            "continuity_ml": ml_summary,
            "continuity_csv": str(path),
            "continuity_json": scores_file,
            "documents": documents,
            "junk_segments": junk_segments,
            "pages_done": ctx.done,
            "skipped": ctx.skipped,
        }

