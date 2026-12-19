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
    get_provider_signature_map,
    connect,
    get_additional_page_details_map,
    get_blank_junk_final,
    get_dos_map,
    get_ocr_texts,
    get_page_classification_map,
    get_quality_map,
    page_type,
    revise_blank_junk_final,
    delete_encounter,
    upsert_continuity,
    upsert_encounter,
    delete_continuity,
)
from common.config import staging_dir
from common.db.paths import imaging_csv, write_csv
from apps.worker.stages._support import (
    INVOICE_DECIDED_BY, best_page_text, blank_junk_weights, mark_completed, stage_run,
    unwrap_ocr_content,
)
from modules.blank_junk.method import text_is_visual
from modules.blank_junk.stage import SHORT_MARK
from modules.continuity.engine import (
    PageInput,
    assign,
    load_rules,
    text_lines,
    trust_points,
)
from modules.continuity import dup_check, duplicates, encounter, pn_sections
from modules.continuity.layout import load_pages, page_layout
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
    # 2026-12-05 (user): a Progress Note document's Note / Additional pages and its note-end page.
    "note_section",
    "note_end",
    "note_end_reason",
    "note_end_confidence",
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


def _signed_at_end(text: str, extracted_in_footer: bool) -> bool:
    """Signed at the end of the note: the last signature, in the closing lines, with no other section
    (Additional Documentation, an addendum, results) after it on the page."""
    from modules.continuity.ml.clues import signature_kinds

    kinds = signature_kinds(text)
    if kinds["sig_before_section"]:
        return False
    return kinds["sig_end_tail"] or (extracted_in_footer and not kinds["sig_embedded"])


def _staged_signature(staged: Any) -> tuple[bool, bool]:
    """(signed anywhere, signed in the closing lines) from the accepted e-signatures. A handwritten
    signature counts as closing: its detector looks only where the page's text ends."""
    rows = staged.accepted("electronic_signature") if staged else []
    return bool(rows), any(str(row.get("region") or "") == "footer"
                           or str(row.get("source") or "").startswith("handwritten") for row in rows)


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
        from modules.continuity.engine import pair_view

        views = [pair_view(inputs[a], inputs[b]) for a, b in keys]
        scored = text_model.score([(va.text or "", vb.text or "") for va, vb in views]) if keys else None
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
            "gap": gap,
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
    "what": "Where does one document end and the next begin? One row per pair of neighbouring pages "
            "(2026-12-05, user: one output, written like blank_junk.json): every check with its points out "
            "of its weight, the break score, the model, the text model, the result. 'documents' lists the "
            "documents that came out.",
    "fields": {
        "pages": "the two neighbouring pages, 'A -> B'",
        "result": "Same document | New document starts at B",
        "decided_by": "what settled it: the rules' score (sum), a decisive check, a fixed rule, the clue model",
        "probability": "how sure the result is (B's continuity confidence)",
        "break_score": "the checks' points added up: above 0 leans to a new document, below 0 to the same one",
        "rules_say": "the rules' answer from break_score alone",
        "checks": "every check, in canon order: 'name (points / weight)'. Positive weight pushes toward a new "
                  "document, negative toward the same one; 0 = did not fire. 'not scored' when the rules skip "
                  "the pair (a blank, single junk or duplicate page)",
        "fixed_rule": "a rule that settled the pair whatever the score (Demographics boundary, signed page, "
                      "carried on, final pass ...)",
        "model": "the continuity clue model: its chance that B starts a new document, and its top clues",
        "text_model": "the page-pair text model's chance that B starts a new document (A's end, B's start)",
        "text_flow": "does A end mid-sentence, does B start mid-thought, how alike the closing / opening wording is",
        "short_page_check": "B is a short page blank / junk filed as Junk: continuity's chance it continues the page "
                            "before, the line it must reach, and whether the junk was undone",
        "review": "Yes when a person should check B",
    },
}

# The checks' names in words (canon continuity_canon.json "points"), in canon order.
_CHECK_WORDS = {
    "different_dos": "Different DOS", "same_dos": "Same DOS", "pagination_follows": "Page numbers run on",
    "signed_in_tail": "Previous page signed at its end", "signed_anywhere": "Previous page signed",
    "last_numbered_page": "Previous page is its last numbered page", "has_title": "Title at the top",
    "visit_heading": "Visit heading at the top", "page_type_change": "Page type changes",
    "junk_run": "Junk pages begin or end", "says_continued": "Says continued",
    "sections_forward": "Sections run on in order", "same_visit_number": "Same visit number",
    "page_fill": "Previous page ends early", "text_start": "Where the text starts (recorded only)",
    "same_header_line": "Same header line", "wording_char": "Wording runs on (characters)",
    "same_junk_kind": "Same kind of junk", "blank_between": "Blank page between",
    "same_footer_line": "Same footer line", "wording_word": "Wording runs on (words)",
    "cut_mid_sentence": "Previous page ends mid-sentence", "starts_mid_thought": "Starts mid-thought",
    "same_page_type": "Same page type",
}


def _num(value: float) -> str:
    return f"{value:+g}" if value else "0"


def _check_list(gap: Optional[dict[str, Any]], rules: Any) -> list[str]:
    """Every check of one scored pair: 'Different DOS (+5 / +5)', 'Same DOS (0 / -5)' ..."""
    parts = {**(gap.get("ending") or {}), **(gap.get("opening") or {}), **(gap.get("pair") or {})}
    out = []
    for name, spec in (getattr(rules, "points", None) or {}).items():
        weight = float(spec.get("points_three_or_more", spec.get("points", 0)) if name == "junk_run"
                       else spec.get("points", 0))
        value = round(float(parts.get(name, 0.0)), 2)
        out.append(f"{_CHECK_WORDS.get(name, name.replace('_', ' '))} ({_num(value)} / {_num(weight)})")
    return out


def _fixed_rule(gap: dict[str, Any]) -> Optional[str]:
    found = [str(f) for f in gap.get("flags") or []]
    if gap.get("final_pass"):
        found.append(f"final pass: {gap['final_pass']}")
    if (gap.get("evidence") or {}).get("demographics_boundary"):
        found.insert(0, "Demographics page beside another kind of page: always a break")
    if gap.get("decided_by") in ("decisive", "decisive_conflict") and not found:
        found.append("a decisive check (5 points) settled it")
    return "; ".join(dict.fromkeys(found)) or None


def _pair_rows(pairs: list[dict[str, Any]], rows_by_name: dict[str, dict[str, Any]], rules: Any,
               short_checks: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    """continuity.json 'summary': one row per neighbouring pair, everything about it in one place."""
    from common.staging_files import drop_empty, pct, yes_no

    out = []
    for pair in pairs:
        if pair.get("against"):
            continue
        a, b = pair["p1"], pair["p2"]
        row = rows_by_name.get(b) or {}
        gap = pair.get("gap") or {}
        model = pair.get("model") or {}
        text = pair.get("text_continuity") or {}
        brk = pair.get("final_decision") == "Break"
        points = round(sum(float(v) for v in (pair.get("features") or {}).values()), 2) if gap else None
        short = short_checks.get(b)
        out.append(drop_empty({
            "pages": f"{a} -> {b}",
            "page_numbers": f"{pair.get('p1_number')} -> {pair.get('p2_number')}",
            "kinds": f"{pair.get('p1_kind')} -> {pair.get('p2_kind')}",
            "result": f"New document starts at {b}" if brk else "Same document",
            "decided_by": pair.get("decided_by"),
            "probability": pct(row.get("confidence")),
            "break_score": f"{points:+g}" if points is not None else None,
            "rules_say": ("New document" if points > 0 else "Same document") if points is not None else None,
            "checks": _check_list(gap, rules) if gap else
                      f"not scored: {pair.get('p2_kind') if pair.get('p2_kind') != 'main' else pair.get('p1_kind')} "
                      "page (the rules skip blank, single junk and duplicate pages)",
            "fixed_rule": _fixed_rule(gap) if gap else None,
            "model": drop_empty({
                "chance of a new document": pct(model.get("p_break")),
                "answer": model.get("decision"),
                "compared with": model.get("compared_with") if model.get("compared_with") != a else None,
                "decided by": model.get("decided_by"),
                "top clues": model.get("clues"),
            }) if model else None,
            "text_model": drop_empty({"chance of a new document": pct(text.get("text_model_p_break"))}) or None,
            "text_flow": drop_empty({
                "A ends mid-sentence": yes_no(text.get("ends_mid_sentence")) if text else None,
                "B starts mid-thought": yes_no(text.get("starts_mid_thought")) if text else None,
                "Wording alike (words)": pct(text.get("word_similarity")),
                "Wording alike (characters)": pct(text.get("char_similarity")),
            }),
            "short_page_check": drop_empty({
                "page before": short.get("page_before"),
                "chance same document": pct(short.get("p_same_document")),
                "from": short.get("source"),
                "needs": pct(short.get("needs")),
                "model chance of a new document": pct((short.get("model") or {}).get("p_break")),
                "text model chance of a new document": pct((short.get("text_model") or {}).get("p_break")),
                "result": short.get("result"),
            }) if short else None,
            "review": yes_no(row.get("review_required")),
        }))
    # A short page judged against a content page that is not its neighbour (blank pages between).
    shown = {r["pages"].split(" -> ")[1] for r in out}
    for name, short in short_checks.items():
        if name not in shown:
            out.append(drop_empty({"pages": f"{short.get('page_before')} -> {name}",
                                   "short_page_check": {k: v for k, v in short.items() if v is not None}}))
    return out


def _write_scores(chart_name: str, inputs: list[PageInput], rows: list[dict[str, Any]], rules: Any,
                  model_pairs: Optional[dict[tuple[int, int], dict[str, Any]]] = None,
                  model_check: Optional[dict[str, Any]] = None,
                  short_checks: Optional[dict[str, dict[str, Any]]] = None,
                  extras: Optional[dict[str, Any]] = None) -> str:
    """``continuity.json``, the one continuity output (2026-12-05, user: "write like the blank junk ..
    just one output"): header, about, one summary row per neighbouring pair (every check as points /
    weight, the break score, the model, the text model, the short-page check, the result), the
    documents, the clue model's status and (2026-12-06) each document's encounter type ("encounters")."""
    documents: dict[int, dict[str, Any]] = {}
    for item, row in zip(inputs, rows):
        number = row["document_seq"]
        if number is None:
            continue
        junk = row["segment_kind"] == "junk"
        doc = documents.setdefault(number, {
            "document": number, "kind": "Junk" if junk else "Document", "page_type": row["final_page_type"],
            "dos": "Skipped" if junk else row["final_dos_from"], "pages": []})
        doc["pages"].append(item.page_name)
        if row.get("pn_section"):
            # 2026-12-05 (user): a Progress Note's Note / Additional pages and its note-end page.
            doc.setdefault("note_pages" if row["pn_section"] == pn_sections.NOTE else "additional_pages",
                           []).append(item.page_name)
            if row.get("is_note_end"):
                doc["note_end"] = {"page": item.page_name, "reason": row.get("note_end_reason"),
                                   "confidence": row.get("note_end_confidence")}
    pairs = _pairs_view(inputs, rows, model_pairs)
    numbers = {i.page_name: i.page_number for i in inputs}
    for pair in pairs:
        pair["p1_number"], pair["p2_number"] = numbers.get(pair["p1"]), numbers.get(pair["p2"])
    try:
        summary = _pair_rows(pairs, {i.page_name: r for i, r in zip(inputs, rows)}, rules, short_checks or {})
    except Exception as exc:  # noqa: BLE001 - never lose the file over the summary
        logger.warning("continuity.json summary skipped: %s", exc)
        summary = []
    from common.staging_files import with_summary

    body: dict[str, Any] = {
        "version": 3,
        "chart_name": chart_name,
        "written_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "documents": list(documents.values()),
        **(extras or {}),
    }
    if model_check is not None:
        body["model"] = {k: model_check.get(k) for k in ("mode", "ran", "reason", "points", "disagreements",
                                                           "model_breaks") if model_check.get(k) is not None}
    payload = with_summary(body, CONTINUITY_ABOUT, summary)
    path = scores_path(chart_name)
    path.parent.mkdir(parents=True, exist_ok=True)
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
              "R4a", "R4b", "R4c", "R4d",
              # 2026-12-08 (user, a lab's "Fax Transmission Cover Sheet" printed with the visit's
              # header was carried on into a Progress Note): a fax cover sheet (R4e; "FAX:" on older
              # rows) is never carried on or unjunked.
              "R4e", "FAX:")


# 2026-11-29 (user): a junk page right after a content page (blank pages between at most) that
# shares its date of service and its visit number or running header line carries that page on:
# Main, and it joins that page's document (engine: PageInput.joins_previous).
CARRIED_ON_MARK = "unjunked_carried_on:"
# 2026-12-08 (user: "Remove the continuity junk logic for whatever is there for now"): off. A page an
# earlier run carried on is junk again (its subtype).
UNJUNK_CARRIED_ON = False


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


# 2026-12-05 (user): "for short pages continuity should still run and judge, and undo the junk on
# high probability". A page blank / junk filed as Junk on its short-page route (reason short_page:) is
# judged against the content page before it (blank pages between at most): the clue model's chance
# that the two are one document (the page-pair text model when the clue model is not installed). At or
# over continuity_canon.json short_page_rejoin.min_p_same_document the junk is undone: Main, joined to
# that page's document. Re-checked every run: a page no longer over the line is junk again.
SHORT_JOINED_MARK = "short_page_joined:"


def _short_rejoin_settings() -> dict[str, Any]:
    from modules.canon_store import CANON_DIR

    try:
        data = json.loads((CANON_DIR / "continuity_canon.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    found = data.get("short_page_rejoin")
    return found if isinstance(found, dict) else {}


def _previous_content(inputs: list[PageInput], i: int) -> Optional[int]:
    """The content page right before page i (blank pages between at most), else None."""
    k = i - 1
    while k >= 0 and inputs[k].kind == "blank":
        k -= 1
    return k if k >= 0 and inputs[k].kind == "main" else None


def short_page_odds(inputs: list[PageInput], i: int, k: int, classification: dict[Any, dict[str, Any]],
                    context: int = 4) -> dict[str, Any]:
    """How likely page i continues content page k's document: the clue model on up to ``context``
    content pages ending at k, then page i (its last decision); the text model on (k, i) beside it.
    ``p_same_document`` = 1 - the clue model's P(break), else 1 - the text model's."""
    out: dict[str, Any] = {}
    try:
        from modules.continuity.ml import model as ml_model

        idx = [j for j in range(k + 1) if inputs[j].kind == "main"][-max(1, context):] + [i]
        gaps = {n: idx[n + 1] - idx[n] - 1 for n in range(len(idx) - 1) if idx[n + 1] - idx[n] > 1}
        decisions = ml_model.decide([_ml_record(inputs[j], classification) for j in idx], gaps)
        if decisions:
            d = decisions[-1]
            out["model"] = {"p_break": d.get("p_break"), "decided_by": d.get("decided_by"), "clues": d.get("evidence")}
    except Exception as exc:  # noqa: BLE001 - a missing model only means no clue-model answer
        out["model_error"] = f"{type(exc).__name__}: {str(exc)[:120]}"
    try:
        from modules.continuity.ml import text_model

        scored = text_model.score([(inputs[k].text or "", inputs[i].text or "")])
        if scored:
            out["text_model"] = {"p_break": round(float(scored[0][0]), 4)}
    except Exception as exc:  # noqa: BLE001
        out["text_model_error"] = f"{type(exc).__name__}: {str(exc)[:120]}"
    for source, key in (("clue model", "model"), ("text model", "text_model")):
        p = (out.get(key) or {}).get("p_break")
        if p is not None:
            out["p_same_document"], out["source"] = round(1 - float(p), 4), source
            break
    return out


def _judge_short_pages(
    chart_id: int,
    chart_name: str,
    inputs: list[PageInput],
    rows: list[dict[str, Any]],
    bj: dict[int, dict[str, Any]],
    rules: Any,
    texts: dict[int, str],
    classification: dict[Any, dict[str, Any]],
    odds: Any = None,
) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]]]:
    """Continuity's judgement of every short junk page (and of every page an earlier run rejoined):
    the rows (re-assigned when a verdict changed) and, per page name, what was measured and decided
    (for continuity.json). ``odds``: short_page_odds, replaceable in tests."""
    cfg = _short_rejoin_settings()
    checks: dict[str, dict[str, Any]] = {}
    # 2026-12-08 (user): off for now (canon short_page_rejoin.enabled false). A page an earlier run
    # rejoined is junk again; no new page is rejoined.
    enabled = bool(cfg.get("enabled", True))
    at = float(cfg.get("min_p_same_document", 0.90))
    context = int(cfg.get("context_pages", 4))
    odds = odds or short_page_odds
    join: list[tuple[int, int, float, str]] = []
    rejunk: list[tuple[int, str, str]] = []
    for i, item in enumerate(inputs):
        reason = str((bj.get(item.page_id) or {}).get("reason") or "")
        earlier = reason.startswith(SHORT_JOINED_MARK)
        if not (earlier or (item.kind == "junk" and reason.startswith(SHORT_MARK))):
            continue
        subtype = (reason[len(SHORT_JOINED_MARK):].split(" (", 1)[0].strip() if earlier else item.junk_subtype) or "Others"
        if not enabled:
            if earlier:
                rejunk.append((i, subtype, "kept as junk: continuity's short-page rejoin is off"))
                checks[item.page_name] = {"result": "kept as junk: continuity's short-page rejoin is off"}
            continue
        k = _previous_content(inputs, i)
        record: dict[str, Any] = {"needs": at}
        if k is None:
            record["result"] = "kept as junk: no content page right before it"
            measured: dict[str, Any] = {}
        else:
            record["page_before"] = inputs[k].page_name
            measured = odds(inputs, i, k, classification, context)
            record.update(measured)
        p = measured.get("p_same_document")
        if k is not None and p is not None and p >= at:
            join.append((i, k, float(p), str(measured.get("source"))))
            record["result"] = f"junk undone -> Main, joins page {inputs[k].page_number}'s document"
        else:
            if k is not None:
                record["result"] = (f"kept as junk: P(same document) {p:.0%} under {at:.0%}" if p is not None
                                    else "kept as junk: no continuity model answer")
            if earlier:
                rejunk.append((i, subtype, record["result"]))
        checks[item.page_name] = record
    if not (join or rejunk):
        return rows, checks
    with connect() as conn:
        for i, k, p, source in join:
            item = inputs[i]
            why = f"continuity: P(same document as page {inputs[k].page_number}) {p:.0%} ({source})"
            if item.kind != "main":
                revise_blank_junk_final(
                    conn, item.page_id, blank_junk_flag="not_blank_junk", duplicate_of_page_id=None,
                    reason=f"{SHORT_JOINED_MARK}{item.junk_subtype or 'Others'} ({why} -> Main)",
                )
                item.kind, item.junk_subtype = "main", ""
                item.text = texts.get(item.page_id) or item.text
                item.lines = item.lines or text_lines(item.text)
            item.joins_why = f"a short page {why}"
            _join_previous(inputs, i)
        for i, subtype, result in rejunk:
            item = inputs[i]
            revise_blank_junk_final(
                conn, item.page_id, blank_junk_flag="junk", duplicate_of_page_id=None,
                reason=f"{SHORT_MARK}re-checked by continuity, {result} -> Junk / {subtype}", junk_subtype=subtype,
            )
            item.kind, item.junk_subtype, item.joins_previous = "junk", subtype, False
        _rewrite_junk_csv(conn, chart_id, chart_name)
    logger.info("continuity chart=%s short pages: %d junk undone (joined), %d back to junk",
                chart_name, len(join), len(rejunk))
    return assign(inputs, rules), checks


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
        mains.append(item)
        records.append(_ml_record(item, classification))
    return mains, records, gaps


def _ml_record(item: PageInput, classification: dict[Any, dict[str, Any]]) -> dict[str, Any]:
    """One page as the clue model reads it."""
    stored = page_result.stored(classification.get(item.page_id) or {})
    top = [str(t.get("path") or "").split(" > ")[0] for t in ((stored.get("leaf") or {}).get("model_top") or [])]
    return {"text": item.text, "L1": item.page_type, "L2": stored.get("l2") or "",
            "specialty": stored.get("specialty") or "", "top5_l1": list(dict.fromkeys(top)) or None,
            "visual": item.visual}


def _continuity_ml(chart_name: str, inputs: list[PageInput], rows: list[dict[str, Any]], rules: Any,
                   classification: dict[Any, dict[str, Any]]) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """The clue model's documents (``_continuity_ml_run``); any error in it keeps the rules' rows
    (2026-11-23, user: continuity must always run)."""
    try:
        return _continuity_ml_run(chart_name, inputs, rows, rules, classification)
    except Exception as exc:  # noqa: BLE001 - the model must never stop continuity
        reason = f"{type(exc).__name__}: {(str(exc).splitlines() or [''])[0][:200]}"
        logger.error("continuity chart=%s: the clue model failed (%s); the rules' documents are kept",
                     chart_name, reason)
        return rows, {"mode": "hybrid", "ran": False, "reason": f"model failed: {reason}"}


def _continuity_ml_run(chart_name: str, inputs: list[PageInput], rows: list[dict[str, Any]], rules: Any,
                       classification: dict[Any, dict[str, Any]]) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """The one way continuity runs (2026-12-05, user: "make the ML model or hybrid as default, remove
    any options like shadow"): the rules scored every meeting point (``rows``); the clue model, with the
    text model, decides each one and the engine runs again with its decisions (the fixed rules still
    apply after it; same rows and columns). Where the model and the rules disagree, the meeting point
    goes to continuity.json's "model_check" (page names, both decisions, P(break), the top clues; no
    text). A missing model keeps the rules' rows, and says so."""
    from modules.continuity.ml import model as ml_model

    mains, records, gaps = _ml_pages(inputs, classification)
    decisions = ml_model.decide(records, gaps)
    if decisions is None:
        return rows, {"mode": "hybrid", "ran": False, "reason": ml_model.status().get("reason")}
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
    summary = {"mode": "hybrid", "ran": True, "points": len(pairs), "disagreements": len(disagree),
               "model_breaks": sum(d["break"] for d in decisions),
               # For continuity.json's pairs; popped before the summary is stored.
               "_pairs": pairs}
    from common.staging_files import pct, with_summary

    rows_simple = [{
        "pages": f"{d['page_before']} -> {d['page_after']}",
        "written": "the model's answer: " + ("New document" if d["model"] == "break" else "Same document"),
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
                 "on whether a new document starts. The model's answer is written. No page text.",
         "fields": {"pages": "the two content pages, 'A -> B' (junk pages between them are skipped)",
                    "written": "which answer went into continuity.json and the database",
                    "rules_say / model_says": "each side's answer",
                    "model_chance_of_break": "the model's chance that B starts a new document",
                    "model_decided_by": "the model's step that settled it (a hard rule, the clue model, ...)",
                    "points / disagreements / model_breaks": "pairs compared, pairs that disagree, breaks the model made"}},
        rows_simple)
    # 2026-12-05 (user: one continuity JSON): written by _write_scores as "model_check".
    summary["_model_check"] = body
    rows = assign(inputs, rules, model=pairs)
    logger.info("continuity chart=%s hybrid points=%d disagreements=%d", chart_name, len(pairs), len(disagree))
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


def _engine_views(json2: Optional[dict[str, Any]], json1: Optional[dict[str, Any]], raw2: Optional[str],
                  raw1: Optional[str], prelim: Optional[str], quality_row: Optional[dict[str, Any]],
                  staged_sections: list[dict[str, Any]]) -> dict[str, tuple[str, list[Any], list[dict[str, Any]]]]:
    """2026-12-06 (user; the same-engine rule): the page as each engine read it -- text, positioned
    lines and section headers -- for comparing it with another page on one engine
    (engine.pair_view). Tesseract only where the page may use it (common.db.page_blocks_prelim)."""
    from common.db import page_blocks_prelim
    from modules.continuity.layout import lines_from_final1, lines_from_final2, section_headers

    out: dict[str, tuple[str, list[Any], list[dict[str, Any]]]] = {}
    for engine, raw, doc, read in (("azuredocintel", raw2, json2, lines_from_final2),
                                   ("docling", raw1, json1, lines_from_final1)):
        text = unwrap_ocr_content(raw)
        if text.strip():
            lines = read(doc) if doc else []
            out[engine] = (text, lines or text_lines(text), section_headers(doc) + staged_sections)
    if (prelim or "").strip() and not page_blocks_prelim(quality_row):
        out["tesseract"] = (prelim.strip(), text_lines(prelim.strip()), list(staged_sections))
    return out


def build_inputs(chart_id: int, chart_name: str, pages: list[dict[str, Any]], *,
                 post_llm: bool = True) -> dict[str, Any]:
    """Every page as the engine reads it, and what the stage needs beside it. ``post_llm``: the DOS
    and provider signature after LLM assist (the stage); False reads the Extracted values only
    (LLM assist's own preliminary documents, ``preview``)."""
    with connect() as conn:
        bj = get_blank_junk_final(conn, chart_id)
        prelim = get_ocr_texts(conn, chart_id, "tesseract")
        final1 = get_ocr_texts(conn, chart_id, "docling")
        final2 = get_ocr_texts(conn, chart_id, "azuredocintel")
        quality = get_quality_map(conn, chart_id)
        classification = get_page_classification_map(conn, chart_id)
        dos = get_dos_map(conn, chart_id)
        signatures = get_provider_signature_map(conn, chart_id) if post_llm else {}
        details = get_additional_page_details_map(conn, chart_id)

    # 2026-12-12 (user): continuity reads the stages' own DOS and signatures; LLM answers on them go to
    # Final (LLM) only (was: post-LLM inputs, 2026-12-05).
    llm_signed: dict[int, bool] = {}
    from modules.extraction.stage import ensure_staging

    staging = ensure_staging(chart_id, chart_name)
    json2 = load_pages(chart_name, "final2")
    json1 = load_pages(chart_name, "final1")

    rules = load_rules()
    # 2026-11-14: the weights continuity has always read (the page type's and the junk
    # verdict's pre-2026-11-14 confidences), so the new confidences change no break.
    junk_weights = blank_junk_weights(chart_name)
    # Continuity is chart-global: every page is an input even on a resume.
    inputs: list[PageInput] = []
    sources: dict[Any, str] = {}
    # Every page's own text, duplicates included, for the duplicate check.
    own_texts: dict[int, str] = {}
    for page in pages:
        page_id = page["id"]
        name = page["page_name"]
        final = bj.get(page_id)
        kind = _kind(final)
        staged = staging.page(name) if staging else None
        own_texts[page_id] = "" if kind == "blank" else best_page_text(
            final2=final2.get(page_id),
            final1=final1.get(page_id),
            prelim=prelim.get(page_id),
            quality_row=quality.get(page_id),
        )
        text = "" if kind in ("blank", "duplicate") else own_texts[page_id]
        lines, headers, source = (
            page_layout(json2.get(name), json1.get(name))
        )
        lines = lines or text_lines(text)
        sources[page_id] = source or "text"
        staged_sections = _staged_sections(staged)
        by_engine = {} if kind in ("blank", "duplicate") else _engine_views(
            json2.get(name), json1.get(name), final2.get(page_id), final1.get(page_id),
            prelim.get(page_id), quality.get(page_id), staged_sections)
        page_dos = dos.get(page_id) or {}
        dos_from = _iso(page_dos.get("date_of_service_from"))
        kind_row = classification.get(page_id) or {}
        _sig_any, sig_tail = _staged_signature(staged)
        inputs.append(
            PageInput(
                page_id=page_id,
                page_name=name,
                page_number=page.get("page_number"),
                text=text,
                lines=lines,
                section_headers=headers + staged_sections,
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
                # 2026-12-05 (user): a signature in the middle of the page does not count; only one at
                # the end of the note (its closing lines). LLM assist's answer wins where it ran.
                signed=llm_signed.get(page_id, _signed_at_end(text, sig_tail)),
                signed_in_tail=llm_signed.get(page_id, _signed_at_end(text, sig_tail)),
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
                by_engine=by_engine,
                engine={"final2": "azuredocintel", "final1": "docling"}.get(source, ""),
            )
        )

    return {"inputs": inputs, "bj": bj, "classification": classification, "own_texts": own_texts,
            "rules": rules, "sources": sources}


def preview(chart_id: int, chart_name: str, pages: list[dict[str, Any]]) -> dict[int, dict[str, Any]]:
    """The documents before LLM assist (2026-12-05: LLM assist runs before continuity and needs each
    page's document and position): the rules and the clue model on the Extracted values, nothing
    written. page_id -> {"document_seq", "position"}."""
    built = build_inputs(chart_id, chart_name, pages, post_llm=False)
    inputs, rules = built["inputs"], built["rules"]
    rows = assign(inputs, rules)
    rows, _summary = _continuity_ml(chart_name, inputs, rows, rules, built["classification"])
    # 2026-12-05 (user): the note-end page of each Progress Note document (LLM assist's P2).
    pn_sections.apply(rows, inputs, rules.note_section_families)
    return {item.page_id: {"document_seq": row.get("document_seq"), "position": row.get("position"),
                           "pn_section": row.get("pn_section"), "is_note_end": bool(row.get("is_note_end"))}
            for item, row in zip(inputs, rows) if row.get("document_seq") is not None}


ENCOUNTER_COLS = ["chart_name", "page_name", "page_number", "document", "encounter_type", "confidence",
                  "decided_by", "reason", "model_class", "model_p"]


def decide_encounters(inputs: list[PageInput], rows: list[dict[str, Any]], classification: dict[Any, dict[str, Any]],
                      signed: dict[int, bool], families: Any = None) -> tuple[dict[int, dict[str, Any]], list[dict[str, Any]]]:
    """2026-12-06 (user; Overview stage 10): each document's encounter type from its pages' encounter-model
    answers (modules/continuity/encounter.py). Returns ({page_id: decision + encounter_seq}, the staged
    list, one entry per document). Blank, junk and duplicate pages belong to no document: no decision."""
    from modules.imaging_final.stage import _final_page
    from modules.page_classify import result as page_result
    from modules.page_classify.arbitration import agree_document_type

    cfg = encounter.canon()
    by_document: dict[Any, list[tuple[PageInput, dict[str, Any]]]] = {}
    for item, row in zip(inputs, rows):
        if row.get("document_seq") is not None and item.kind == "main" and row.get("segment_kind", "main") == "main":
            by_document.setdefault(row["document_seq"], []).append((item, row))
    out: dict[int, dict[str, Any]] = {}
    staged: list[dict[str, Any]] = []
    for seq, members in sorted(by_document.items(), key=lambda kv: kv[0]):
        finals = [_final_page(item.page_id, classification.get(item.page_id) or {}, row, text=item.text,
                              signed=bool(signed.get(item.page_id))) for item, row in members]
        family, _basis = agree_document_type(finals)
        from modules.llm_assist import page_type_stage as llm_page_type  # the LLM's encounter, else the model's

        pages = [{"page_id": item.page_id, "page_number": item.page_number,
                  "names": list(page_result.names_of(classification.get(item.page_id) or {})),
                  "model": llm_page_type.encounter_of(classification.get(item.page_id) or {}),
                  "votes": row.get("pn_section") != pn_sections.ADDITIONAL}
                 for item, row in members]
        decision = encounter.decide(pages, family, cfg)
        for page in pages:
            out[page["page_id"]] = {**decision, "encounter_seq": seq}
        staged.append({"seq": seq, "document": seq, "page_family": family,
                       "pages": [item.page_name for item, _row in members], **decision})
    return out, staged


def _write_encounters(conn: Any, chart_id: int, chart_name: str, inputs: list[PageInput],
                      decisions: dict[int, dict[str, Any]], classification: dict[Any, dict[str, Any]]) -> str:
    """encounter_type_results for every page of a document (rows of other pages removed) and
    ``imaging/<chart>_encounter.csv``."""
    from modules.llm_assist import page_type_stage as llm_page_type  # the LLM's encounter, else the model's

    csv_rows = []
    for item in inputs:
        d = decisions.get(item.page_id)
        if d is None:
            continue
        upsert_encounter(conn, chart_id=chart_id, page_id=item.page_id, encounter_type=d["encounter_type"],
                         confidence=float(d["confidence"]), encounter_seq=d["encounter_seq"],
                         decided_by=d["decided_by"], reason=d["reason"], conflict=False,
                         contenders=d.get("contenders") or ())
        answer = llm_page_type.encounter_of(classification.get(item.page_id) or {}) or {}
        csv_rows.append({"chart_name": chart_name, "page_name": item.page_name, "page_number": item.page_number,
                         "document": d["encounter_seq"], "encounter_type": d["encounter_type"],
                         "confidence": d["confidence"], "decided_by": d["decided_by"], "reason": d["reason"],
                         "model_class": answer.get("class") or "", "model_p": answer.get("p") or ""})
    delete_encounter(conn, chart_id, [item.page_id for item in inputs if item.page_id not in decisions])
    return str(write_csv(imaging_csv(chart_name, "encounter"), ENCOUNTER_COLS, csv_rows))


def run(chart_id: int, *, force: bool = False) -> dict[str, Any]:
    """Stage ``continuity``: the documents, Progress Note sections and encounter types. Duplicates are
    the next stage's (2026-12-12, user; overhaul doc 6a): an earlier run's duplicate verdicts
    (blank_junk_classification pass 3) are dropped first, so every Main page is grouped."""
    with stage_run(chart_id, STAGE, force=force) as ctx:
        if dup_check.enabled():
            with connect() as conn:
                dup_check.clear(conn, chart_id, [page["id"] for page in ctx.pages])
        return build_documents(chart_id, ctx, check_duplicates=False)


def split_flags(inputs: list[PageInput], rows: list[dict[str, Any]]) -> dict[Any, list[str]]:
    """2026-12-12 (user; overhaul doc stage 6): page_id -> the in-page split clues (note_start.split_clues)
    of each Main page that does not already start a new encounter there (``is_shared_start``)."""
    from modules.continuity import note_start

    out: dict[Any, list[str]] = {}
    for item, row in zip(inputs, rows):
        if item.kind != "main" or row.get("is_shared_start") or row.get("document_seq") is None:
            continue
        clues = note_start.split_clues(item.text)
        if clues:
            out[item.page_id] = clues
    return out


def _split_and_llm(chart_id: int, chart_name: str, inputs: list[PageInput], rows: list[dict[str, Any]], rules: Any,
                   ml_summary: dict[str, Any], pn_summary: dict[str, Any]) -> tuple[list[dict[str, Any]], dict[str, Any], dict[str, Any]]:
    """The split flags and continuity's LLM check (modules/continuity/llm_check.py). A changed break
    assigns the documents again (Progress Note sections too); a section answer moves the note end; a
    split answer flags the page. Split pages go to review and wait for llm_final (staging/llm_flags.csv,
    module continuity, code S1). Every check is listed in staging/llm_checks.csv."""
    from common import llm_checks, llm_flags, llm_usage
    from modules.continuity import llm_check

    split = split_flags(inputs, rows)
    pairs = ml_summary.get("_pairs") or {}
    mains = [i for i in inputs if i.kind == "main"]
    by_id = {i.page_id: i for i in inputs}
    rows_by_id = {r.get("page_id"): r for r in rows}
    found = llm_check.candidates(mains, rows_by_id, pairs, split)
    n = llm_check.calls_for(len(inputs))
    chosen, on = found[:n], llm_check.ready()
    answers = llm_check.ask_all(chart_id, chart_name, chosen, by_id, rows_by_id, pairs) if on and chosen else {}
    check_rows: list[dict[str, Any]] = []
    breaks_changed = sections_moved = 0
    llm_split: dict[Any, str] = {}
    section_answers: list[tuple[Any, str]] = []
    for c in found:
        key = (c["a"], c["b"])
        page = {"id": c["b"], "page_name": by_id[c["b"]].page_name, "page_number": by_id[c["b"]].page_number}
        decision = pairs.get(key)
        own = {"break": None if decision is None else bool(decision.get("break")), "confidence": c["confidence"]}
        if key not in answers:
            check_rows.append(llm_checks.row("continuity", page, "continuity", case=" ".join(c["kinds"]), sent=False,
                                             not_sent_why="LLM_CONTINUITY off or not configured" if c in chosen
                                             else f"not among the {n} least sure calls", extracted=own))
            continue
        got = answers[key]
        ok = llm_check.checked(got.get("json"), c["confidence"]) if "error" not in got else None
        if ok is None:
            check_rows.append(llm_checks.row("continuity", page, "continuity", case=" ".join(c["kinds"]), sent=True,
                                             answer=got, extracted=own, method="rejected",
                                             error=got.get("error") or "answer not usable"))
            continue
        if decision is not None and ok["break"] != bool(decision.get("break")):
            p = ok["confidence"] if ok["break"] else 1 - ok["confidence"]
            pairs[key] = {**decision, "break": ok["break"], "p_break": round(p, 4), "decided_by": "llm",
                          "evidence": f"llm: {ok['reason']}"[:300]}
            breaks_changed += 1
        if ok["section"] and not ok["break"]:  # B in A's note: Main or Additional
            section_answers.append((c["b"], ok["section"]))
        if ok["split"]:
            llm_split[c["b"]] = ok["reason"]
        check_rows.append(llm_checks.row("continuity", page, "continuity", case=" ".join(c["kinds"]), sent=True,
                                         answer=got, extracted=own, kept=ok, method="llm", confidence=ok["confidence"],
                                         agrees=decision is None or ok["break"] == bool(decision.get("break"))))
    if breaks_changed:
        rows = assign(inputs, rules, model=pairs)
        pn_summary = pn_sections.apply(rows, inputs, rules.note_section_families)
        split = split_flags(inputs, rows)
    for b, section in section_answers:
        sections_moved += int(llm_check.move_note_end(rows, b, section))
    for pid, why in llm_split.items():
        split.setdefault(pid, []).append("llm")
    numbers = {i.page_id: i.page_number for i in inputs}
    flags: dict[int, list[dict[str, Any]]] = {}
    for row in rows:
        clues = split.get(row.get("page_id"))
        if not clues or row.get("document_seq") is None:
            continue
        row["review_required"] = True
        row["evidence"] = "; ".join(x for x in (row.get("evidence") or "", "in-page split: " + ", ".join(clues)) if x)
        flags[row["page_id"]] = [llm_flags.flag("S1", None, clues=len(clues))]
    llm_flags.record(chart_name, "continuity", flags, numbers)
    llm_checks.record(chart_name, "continuity", check_rows)
    llm_usage.record(chart_name, "continuity", "continuity", llm_checks.usage_rows(check_rows, "continuity", "continuity"))
    summary = {"candidates": len(found), "calls_allowed": n, "asked": len(answers), "llm_on": on,
               "breaks_changed": breaks_changed, "note_ends_moved": sections_moved, "split_pages": len(flags)}
    logger.info("continuity chart=%s llm check: %s", chart_name, summary)
    return rows, pn_summary, summary


def reorder(pages: list[dict[str, Any]], seq_rows: dict[int, dict[str, Any]]) -> list[dict[str, Any]]:
    """The pages in the sequencing model's order: the Main pages it ordered (a ``seq`` from v9) take their scan
    slots in ``seq`` order; every other page (blank / junk / duplicate, J-series) keeps its own slot. Scan order
    when the model did not run."""
    scan = sorted(pages, key=lambda p: (int(p.get("page_number") or 0), int(p["id"])))
    ordered = [p for p in scan if (seq_rows.get(p["id"]) or {}).get("sequence_method") == "v9"
               and (seq_rows.get(p["id"]) or {}).get("seq") is not None]
    if not ordered:
        return scan
    slots = iter(sorted(ordered, key=lambda p: int(seq_rows[p["id"]]["seq"])))
    ids = {p["id"] for p in ordered}
    return [next(slots) if p["id"] in ids else p for p in scan]


def sequenced_order(chart_id: int, pages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    from common.db import get_sequencing_map

    try:
        with connect() as conn:
            seq_rows = get_sequencing_map(conn, chart_id)
    except Exception as exc:  # noqa: BLE001 - no sequence: scan order
        logger.warning("continuity chart=%s: page sequence not read (%s); scan order", chart_id, exc)
        seq_rows = {}
    ordered = reorder(pages, seq_rows)
    moved = sum(1 for a, b in zip(ordered, sorted(pages, key=lambda p: (int(p.get("page_number") or 0), int(p["id"]))))
                if a["id"] != b["id"])
    if moved:
        logger.info("continuity chart=%s: %d page(s) read in the sequenced order", chart_id, moved)
    return ordered


def build_documents(chart_id: int, ctx: Any, *, check_duplicates: bool) -> dict[str, Any]:
    """Group the chart into documents and write them. ``check_duplicates`` (the duplicates stage,
    2026-12-12): run the duplicate check on the documents; a duplicate joins its original's document,
    and the documents are written again only when one was found (else continuity's stand).
    2026-12-19 (user: "sequencing before continuity as it may be impacted"): the pages are read in the page
    sequencing stage's order (``sequenced_order``)."""
    ctx.pages = sequenced_order(chart_id, ctx.pages)
    built = build_inputs(chart_id, ctx.chart_name, ctx.pages)
    inputs, bj, classification = built["inputs"], built["bj"], built["classification"]
    own_texts, rules, sources = built["own_texts"], built["rules"], built["sources"]
    rows = assign(inputs, rules)
    if not dup_check.enabled():
        # DUPLICATE_CHECK_AT=blank_junk (2026-11-11, user): two Progress Note pages whose
        # documents' Final DOS differ are never duplicates (Duplicate_Logic.md block 1).
        rows = _review_duplicates(chart_id, ctx.chart_name, inputs, rows, own_texts, bj, rules)
    # The short page contained in a nearby page is junked in blank / junk pass 2 since
    # 2026-11-03 (user); continuity reads it as any junk page.
    # 2026-11-06 (user): a junk page inside a Progress Note that is not a short page is Main.
    rows = _unjunk_inside_notes(chart_id, ctx.chart_name, inputs, rows, bj, rules, own_texts)
    # 2026-12-05 (user): a short junk page is still judged; a high P(same document) undoes the junk.
    rows, short_checks = _judge_short_pages(chart_id, ctx.chart_name, inputs, rows, bj, rules, own_texts,
                                            classification)
    # The clue model decides every meeting point the rules scored (the hybrid, the one mode since 2026-12-05).
    rows, ml_summary = _continuity_ml(ctx.chart_name, inputs, rows, rules, classification)
    duplicate_summary: Optional[dict[str, Any]] = None
    if check_duplicates:
        # 2026-12-05 (user): the duplicate check, once the documents exist (its own stage since
        # 2026-12-12). A duplicate joins its original's document: the documents are assigned again.
        with connect() as conn:
            bj_now = get_blank_junk_final(conn, chart_id)
        duplicate_summary = dup_check.run(chart_id, ctx.chart_name, ctx.pages, inputs, rows, bj_now,
                                          families=rules.progress_note_families)
        if not (duplicate_summary["duplicates"] or duplicate_summary.get("junk_copies")):
            with connect() as conn:
                for page in ctx.pages:
                    if page["id"] in ctx.todo:
                        mark_completed(conn, ctx, page["id"])
            return {"chart_id": chart_id, "duplicate_check": duplicate_summary, "documents_rewritten": False,
                    "pages_done": ctx.done, "skipped": ctx.skipped}
        rows = assign(inputs, rules)
        rows, ml_summary = _continuity_ml(ctx.chart_name, inputs, rows, rules, classification)
    # 2026-12-05 (user): Progress Note documents -- Note / Additional pages and the note-end page.
    pn_summary = pn_sections.apply(rows, inputs, rules.note_section_families)
    # 2026-12-12 (user; overhaul doc stage 6): the in-page split flag, then the LLM on the weakest calls.
    rows, pn_summary, llm_summary = _split_and_llm(chart_id, ctx.chart_name, inputs, rows, rules, ml_summary, pn_summary)
    # 2026-12-06 (user): each document's encounter type, from the page-type stage's model answers.
    with connect() as conn:
        signed = {pid: bool(r.get("signature_present")) for pid, r in get_provider_signature_map(conn, chart_id).items()}
    encounters, staged_encounters = decide_encounters(inputs, rows, classification, signed)
    model_pairs = ml_summary.pop("_pairs", None)
    model_check = ml_summary.pop("_model_check", None)
    scores_file = _write_scores(ctx.chart_name, inputs, rows, rules, model_pairs, model_check, short_checks,
                                extras={"progress_notes": pn_summary["documents"], "encounters": staged_encounters,
                                        **({"duplicate_check": duplicate_summary} if duplicate_summary else {})})

    csv_rows: list[dict[str, Any]] = []
    dropped: list[int] = []
    documents = junk_segments = 0
    with connect() as conn:
        for page, row, item in zip(ctx.pages, rows, inputs):
            page_id = page["id"]
            # Content and junk pages get a row (one numbering for documents and junk
            # groups); blank pages and duplicates have none (a duplicate takes its
            # original's values in imaging_final).
            if row["document_seq"] is not None and item.kind in ("main", "junk"):
                upsert_continuity(conn, chart_id=chart_id, page_id=page_id, row=row)
            elif check_duplicates:
                dropped.append(page_id)  # continuity wrote it a row; now a duplicate (or blank): none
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
                    "note_section": {"note": "Note", "additional": "Additional"}.get(row.get("pn_section") or "", ""),
                    "note_end": "y" if row.get("is_note_end") else "",
                    "note_end_reason": row.get("note_end_reason") or "",
                    "note_end_confidence": "" if row.get("note_end_confidence") is None else row["note_end_confidence"],
                }
            )

        delete_continuity(conn, chart_id, dropped)
        encounter_csv = _write_encounters(conn, chart_id, ctx.chart_name, inputs, encounters, classification)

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
        "progress_notes": len(pn_summary["documents"]),
        "encounters": len(staged_encounters),
        "encounter_csv": encounter_csv,
        "duplicate_check": duplicate_summary,
        "llm_check": llm_summary,
        "pages_done": ctx.done,
        "skipped": ctx.skipped,
    }

