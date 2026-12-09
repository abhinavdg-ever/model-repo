"""Stage: date-of-service extraction.

Runs ``dos_logic.detect_dos_per_page`` over the chart's combined OCR text with
the key/value extractor's best date per page, and writes one DB row and one CSV
row per page. Per page: the key/value date (its confidence is the model's score),
else a DOS label in the first or last 20 words — see the dos_logic docstring.
``extraction_method`` is ``kv`` for a key/value date, else ``rules``.

With DOS_DEBUG on, every DOS label found at a page's edges, its date and
whether it was chosen go to ``<chart>/debug/<chart>_dos_candidates.csv``.
"""
from __future__ import annotations

import logging
import re
import sys
from typing import Any, Optional

from common.config import CORE_ROOT, DOS_DEBUG, chart_dir
from common.db import (
    connect,
    get_blank_junk_flags,
    get_ocr_texts,
    get_page_classification_map,
    get_quality_map,
    upsert_dos,
)
from common.db.paths import imaging_csv, write_csv
from apps.worker.stages._support import (
    BJ_EXCLUDE,
    INVOICE_DECIDED_BY,
    best_page_text,
    unwrap_ocr_content,
    mark_completed,
    mark_skipped,
    stage_run,
)

logger = logging.getLogger(__name__)

STAGE = "dos_extract"

_DOS_LIB = CORE_ROOT / "modules" / "dos"
if str(_DOS_LIB) not in sys.path:
    sys.path.insert(0, str(_DOS_LIB))

from dos_logic import LabelledDate, detect_dos_per_page, to_iso_date  # noqa: E402

DOS_COLS = [
    "chart_name",
    "page_name",
    "page_number",
    "dos_from",
    "dos_to",
    "dos_from_iso",
    "dos_to_iso",
    "doc_dos_from",
    "doc_dos_to",
    "doc_dos_from_iso",
    "doc_dos_to_iso",
    "match_type",
    "final_dos",
    "keyword",
    "confidence",
    "extraction_method",
    # Which state gave the page's date: kv, edge, edge_tesseract, admit_discharge, dictation,
    # none.
    "source",
]


CANDIDATE_COLS = ["chart_name", "page_name", *LabelledDate.__dataclass_fields__]


def invoice_dates(hits: list[dict[str, Any]], kv_dates: dict[str, list[dict[str, Any]]],
                  invoice_names: set[str]) -> list[dict[str, Any]]:
    """2026-12-03 (user): on a page tagged Invoice, the date Key/Value Extract accepted and selected
    is the page's DOS at any model score (the first such row; a range keeps its end). Its
    confidence is the row's own (rule score x model score, never below the floor). A page with no
    selected date keeps what the rules found."""
    from modules import confidence as conf

    out = [hit for hit in hits if str(hit.get("page_name") or "") not in invoice_names]
    kept = {str(hit.get("page_name") or ""): hit for hit in hits if str(hit.get("page_name") or "") in invoice_names}
    for name in sorted(invoice_names):
        chosen = next((item for item in kv_dates.get(name) or [] if item.get("selected")), None)
        if chosen is None:
            if name in kept:
                out.append(kept[name])
            continue
        iso_to = chosen.get("iso_to") or chosen["iso"]
        out.append({
            **(kept.get(name) or {}),
            "page_name": name,
            "dos_from": chosen.get("raw") or chosen["iso"],
            "dos_to": chosen.get("raw") if iso_to == chosen["iso"] else iso_to,
            "dos_from_iso": chosen["iso"],
            "dos_to_iso": iso_to,
            "match_type": "invoice_kv_selected",
            "keyword": chosen.get("keyword") or "",
            "confidence": chosen.get("kv_confidence") if chosen.get("kv_confidence") is not None
            else conf.rules_find(),
            "page_source": "kv",
            "kv_backed": True,
        })
    return out


def page_texts(text: str) -> dict[str, str]:
    """Page name -> its text, from the chart text's ``===== page =====`` blocks."""
    out: dict[str, str] = {}
    parts = re.split(r"^===== (.+?) =====\n", text or "", flags=re.MULTILINE)
    for name, body in zip(parts[1::2], parts[2::2]):
        out[name] = body
    return out


def note_start_dates(hits: list[dict[str, Any]], texts: dict[str, str]) -> list[dict[str, Any]]:
    """2026-12-09 (user: "Its a new encounter"): a page on which a new note starts partway down
    (modules/continuity/note_start.py) takes the new note's date -- the "Encounter Date" under its
    banner -- whatever else the page's rules picked; the old pick's LLM flags go with it."""
    from modules.continuity import note_start

    by_name = {str(hit.get("page_name") or ""): hit for hit in hits}
    out = [hit for hit in hits]
    for name, body in texts.items():
        found = note_start.find(body)
        if found is None or not found.dos:
            continue
        hit = {**(by_name.get(name) or {}), "page_name": name, "dos_from": found.dos, "dos_to": found.dos,
               "dos_from_iso": found.dos, "dos_to_iso": found.dos, "match_type": "note_start",
               # The key only: the header line also carries the provider's and patient's names.
               "keyword": "note start", "confidence": note_start.dos_confidence(), "page_source": "rules",
               "kv_backed": False, "llm_flags": []}
        out = [h for h in out if str(h.get("page_name") or "") != name] + [hit]
    return out


def _page_method(hit: dict[str, Any]) -> str:
    return "kv" if hit.get("kv_backed") or hit.get("page_source") == "kv" else "rules"


def _combined_text(
    conn: Any, chart_id: int, pages: list[dict[str, Any]], eligible: set[int]
) -> tuple[str, dict[str, str]]:
    """Rebuild the chart's text with ``===== page =====`` markers.

    The reference splits on exactly this marker (``UI_PAGE_MARKER_RE``), and the
    document-level carry-forward depends on seeing pages in order — so every
    page gets a block, with an empty body for pages this stage does not read.

    Text preference: final2 → final1 → prelim. Prelim is never used for
    handwritten / uncertain / mixed / low-quality pages.

    Also returns the Tesseract text of each page that has no Final2 text
    (same restriction): the edge rule reads its top and bottom words when the
    Final1 text has no DOS label there, because Docling can drop the page's
    top banner (fixed in ``docling_ocr.export_markdown``, but OCR reused with
    ``skip_ocr`` still has it missing).
    """
    from common.db import page_blocks_prelim

    prelim = get_ocr_texts(conn, chart_id, "tesseract")
    final1 = get_ocr_texts(conn, chart_id, "docling")
    final2 = get_ocr_texts(conn, chart_id, "azuredocintel")
    quality = get_quality_map(conn, chart_id)

    blocks: list[str] = []
    tesseract: dict[str, str] = {}
    for page in pages:
        page_id = page["id"]
        if page_id in eligible:
            text = best_page_text(
                final2=final2.get(page_id),
                final1=final1.get(page_id),
                prelim=prelim.get(page_id),
                quality_row=quality.get(page_id),
            )
            # Only without Final2: Final1 (Docling) can drop the top banner.
            if (
                not unwrap_ocr_content(final2.get(page_id)).strip()
                and prelim.get(page_id)
                and not page_blocks_prelim(quality.get(page_id))
            ):
                tesseract[page["page_name"]] = prelim[page_id]
        else:
            text = ""
        blocks.append(f"===== {page['page_name']} =====\n{text.rstrip()}\n")
    return "\n".join(blocks), tesseract


def _split_dates(raw: Optional[str]) -> list[str]:
    if not raw:
        return []
    return [part.strip() for part in str(raw).split(",") if part.strip()]


def _date_rows(hit: dict[str, Any]) -> list[dict[str, Any]]:
    """Every date this page carries, for the `dates` array on the DOS row.

    The reference emits comma-separated lists when a page names several dates;
    a single from/to column pair can only keep one.
    """
    froms = _split_dates(hit.get("dos_from"))
    tos = _split_dates(hit.get("dos_to"))
    rows: list[dict[str, Any]] = []
    for index, value in enumerate(froms):
        to_value = tos[index] if index < len(tos) else (tos[-1] if tos else value)
        rows.append(
            {
                "dos_from": to_iso_date(value) or None,
                "dos_to": to_iso_date(to_value) or None,
                "source_keyword": (hit.get("keyword") or hit.get("match_type") or "")[:100],
                "confidence": hit.get("confidence"),
            }
        )
    return rows



def _kv_items(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Staged DOS rows as the dates dos_logic reads; ``confidence`` is the model's score, or
    the rules' score when no model ran."""
    from modules import confidence as conf
    from modules.extraction.results import row_confidence
    from modules.extraction.util.dates import canonical_date, is_iso_date

    found: list[dict[str, Any]] = []
    for row in rows:
        raw = str(row.get("dos_from") or row.get("value") or "")
        iso = canonical_date(raw)
        if not is_iso_date(iso):
            continue
        # A range ("Date of Service: a - b") keeps its end date.
        iso_to = canonical_date(str(row.get("dos_to") or ""))
        found.append(
            {
                "iso": iso,
                "iso_to": iso_to if is_iso_date(iso_to) and iso_to > iso else "",
                "raw": raw,
                "sentence": row.get("sentence") or "",
                "tier": row.get("tier") or "",
                "keyword": row.get("key") or "",
                "confidence": row.get("model_score") if row.get("model_score") is not None else row.get("score"),
                "model_scored": row.get("model_score") is not None,
                "rule_score": row.get("score"),
                # What a chosen KV date stores (2026-12-04, user): the model's score alone, at
                # least the floor (0.30); a rules-only row (no model score) keeps the rules' 0.60.
                "kv_confidence": conf.at_least_floor(float(row["model_score"]))
                if row.get("model_score") not in (None, "") else row_confidence(row),
                # KV Extract's own pick (accepted and selected): credited when rows share a date.
                "selected": bool(row.get("accepted") and row.get("selected")),
            }
        )
    return found


def run(chart_id: int, *, force: bool = False) -> dict[str, Any]:
    with stage_run(chart_id, STAGE, force=force) as ctx:
        with connect() as conn:
            bj = get_blank_junk_flags(conn, chart_id, final_only=True)
            # 2026-12-02 (user): a Junk / Invoice page is read as any other page (its DOS too).
            from common.db import get_blank_junk_final

            invoices = {pid for pid, row in get_blank_junk_final(conn, chart_id).items()
                        if row.get("blank_junk_flag") == "junk" and str(row.get("junk_subtype") or "") == "Invoice"
                        } if "junk" in bj.values() else set()
            drop = [
                pid for pid in ctx.todo
                if bj.get(pid, "not_blank_junk") in BJ_EXCLUDE and pid not in invoices
            ]
            mark_skipped(conn, ctx, drop, "blank_junk")
            eligible = set(ctx.todo)
            text, tesseract = _combined_text(conn, chart_id, ctx.pages, eligible)
            classification = get_page_classification_map(conn, chart_id)
            # 2026-12-03 (user): a page blank / junk kept as Main because it is an invoice (page type
            # Invoice) is an Invoice page too.
            invoices |= {pid for pid, kind in classification.items()
                         if (kind or {}).get("decided_by") == INVOICE_DECIDED_BY
                         or str((kind or {}).get("page_type") or "") == "Invoice"}
            # Every page's Tesseract text, read only for print stamps (never a DOS).
            prelim = get_ocr_texts(conn, chart_id, "tesseract")

        from modules.page_classify import result as page_result

        # The page kind (discharge / lab / other) is its classification L1.
        families = {page["page_name"]: page_result.family_of(classification.get(page["id"]) or {}) for page in ctx.pages}

        candidates: Optional[list[dict[str, Any]]] = [] if DOS_DEBUG else None
        from modules.extraction.stage import ensure_staging

        staged = ensure_staging(chart_id, ctx.chart_name)
        from modules.extraction.util.dates import canonical_date, is_iso_date
        # Every key/value date the rules accepted; dos_logic picks by the page's priority.
        kv_dates: dict[str, list[dict[str, Any]]] = {}
        print_texts: dict[str, str] = {}
        # 2026-11-01 (user): every electronic signature's date, in page order (the last is the
        # main doctor's): the DOS when the page has none, or a weak one.
        signature_dates: dict[str, list[str]] = {}
        for page in ctx.pages:
            staged_page = staged.page(page["page_name"])
            if staged_page is not None:
                signed = [canonical_date(str(row.get("signature_date") or ""))
                          for row in staged_page.accepted("electronic_signature")]
                signed = [iso for iso in signed if is_iso_date(iso)]
                if signed:
                    signature_dates[page["page_name"]] = signed
            # The print keys' sentences ('Printed: 10/30/20258:10 AM'), read or not.
            print_texts[page["page_name"]] = "\n".join(
                [unwrap_ocr_content(prelim.get(page["id"]))]
                + [str(row.get("sentence") or "") for row in (staged_page.rows("dos") if staged_page else [])
                   if row.get("tier") == "printed"]
            )
            # Print-key rows go along even when rejected: dos_logic drops their dates.
            rows: list[dict[str, Any]] = []
            if staged_page is not None:
                rows = staged_page.candidates("dos")
                rows += [row for row in staged_page.rows("dos")
                         if row.get("tier") == "printed" and row.get("value") and row not in rows]
            found = _kv_items(rows)
            if found:
                kv_dates[page["page_name"]] = found
        hits = detect_dos_per_page(
            text,
            candidate_log=candidates,
            kv_dates=kv_dates,
            tesseract_texts=tesseract,
            page_families=families,
            print_texts=print_texts,
            signature_dates=signature_dates,
        )

        by_name = {p["page_name"]: p for p in ctx.pages}
        # 2026-12-03 (user): a page tagged Invoice takes Key/Value Extract's selected date,
        # whatever the model scored it.
        invoice_names = {p["page_name"] for p in ctx.pages if p["id"] in invoices}
        hits = invoice_dates(hits, kv_dates, invoice_names)
        hits = note_start_dates(hits, page_texts(text))
        csv_rows: list[dict[str, Any]] = []
        written: set[int] = set()
        flagged: dict[int, list[dict[str, Any]]] = {}

        with connect() as conn:
            for hit in hits:
                page = by_name.get(str(hit.get("page_name") or ""))
                if page is None or page["id"] not in eligible or page["id"] in written:
                    continue
                page_id = page["id"]
                written.add(page_id)
                if hit.get("llm_flags"):
                    flagged[page_id] = list(hit["llm_flags"])
                date_rows = _date_rows(hit)
                upsert_dos(
                    conn,
                    chart_id=chart_id,
                    page_id=page_id,
                    date_of_service_from=hit.get("dos_from_iso") or None,
                    date_of_service_to=hit.get("dos_to_iso") or None,
                    date_of_service_from_doclevel=hit.get("doc_dos_from_iso") or None,
                    date_of_service_to_doclevel=hit.get("doc_dos_to_iso") or None,
                    confidence=hit.get("confidence"),
                    all_dates=date_rows,
                    extraction_method=_page_method(hit),
                )
                mark_completed(conn, ctx, page_id)

                csv_rows.append(
                    {
                        "chart_name": ctx.chart_name,
                        "page_name": page["page_name"],
                        "page_number": page.get("page_number"),
                        "dos_from": hit.get("dos_from") or "",
                        "dos_to": hit.get("dos_to") or "",
                        "dos_from_iso": hit.get("dos_from_iso") or "",
                        "dos_to_iso": hit.get("dos_to_iso") or "",
                        "doc_dos_from": hit.get("doc_dos_from") or "",
                        "doc_dos_to": hit.get("doc_dos_to") or "",
                        "doc_dos_from_iso": hit.get("doc_dos_from_iso") or "",
                        "doc_dos_to_iso": hit.get("doc_dos_to_iso") or "",
                        "match_type": hit.get("match_type") or "",
                        "final_dos": hit.get("final_dos") or "",
                        "keyword": hit.get("keyword") or "",
                        "confidence": hit.get("confidence"),
                        "extraction_method": _page_method(hit),
                        "source": hit.get("page_source") or "none",
                    }
                )

            # Eligible pages with no DOS hit still finish the stage (empty DOS).
            for page in ctx.pages:
                page_id = page["id"]
                if page_id not in eligible or page_id in written:
                    continue
                upsert_dos(
                    conn,
                    chart_id=chart_id,
                    page_id=page_id,
                    date_of_service_from=None,
                    date_of_service_to=None,
                    date_of_service_from_doclevel=None,
                    date_of_service_to_doclevel=None,
                    confidence=None,
                    all_dates=[],
                    extraction_method="rules",
                )
                mark_completed(conn, ctx, page_id)

        # 2026-12-09 (user): D6 -- a Progress Note page whose DOS differs from both neighbouring
        # Progress Notes' (blank / junk pages are nobody's neighbour).
        from modules.dos.dos_logic import neighbour_flags

        order = [p["page_name"] for p in sorted(ctx.pages, key=lambda p: (p.get("page_number") or 0, p["id"]))
                 if p["id"] in eligible]
        page_dos = {r["page_name"]: r["dos_from_iso"] or None for r in csv_rows}
        page_conf = {r["page_name"]: r["confidence"] for r in csv_rows}
        # A page on which a new note starts takes that note's date (note_start_dates): it differs
        # from its neighbours on purpose -- no D6 (2026-12-09, user).
        starts = {r["page_name"] for r in csv_rows if r.get("match_type") == "note_start"}
        for name, d6 in neighbour_flags(order, page_dos, families, page_conf).items():
            if name in starts:
                continue
            page_id = by_name[name]["id"]
            flagged.setdefault(page_id, []).append(d6)

        # 2026-12-06 (user): D1-D6, the very bad, unsure picks, for the LLM stage.
        from common import llm_flags

        llm_flags.record(ctx.chart_name, "dos", flagged, {p["id"]: p.get("page_number") for p in ctx.pages})
        path = write_csv(imaging_csv(ctx.chart_name, "dos"), DOS_COLS, csv_rows)
        if candidates is not None:
            debug_path = chart_dir(ctx.chart_name) / "debug" / f"{ctx.chart_name}_dos_candidates.csv"
            write_csv(
                debug_path,
                CANDIDATE_COLS,
                ({"chart_name": ctx.chart_name, **row} for row in candidates),
            )

        return {
            "chart_id": chart_id,
            "dos_csv": str(path),
            "pages_done": ctx.done,
            "skipped": ctx.skipped,
            "kv_pages": sum(1 for r in csv_rows if r["source"] == "kv"),
            "edge_pages": sum(1 for r in csv_rows if r["source"] in ("edge", "edge_tesseract")),
            "admit_discharge_pages": sum(1 for r in csv_rows if r["source"] == "admit_discharge"),
        }
