"""Stage: key/value extraction (runs after section headers).

Reads the word boxes Final2 (Azure) stored for each page, runs every extractor over the
chart in one pass (``engine.extract_chart``) and stages what they found
(``staging.py``). Member verification, date of service and page sequencing read
that file and add it to the rules they already run.

Headings are merged into the OCR JSON beside the section-header stage's own list.

A page with no word boxes cannot be extracted. Final2 (Azure) is read first.
When that page was skipped — a high-quality printed page skips the billed call —
Final1 word boxes are used instead. A page with neither is skipped as
``no_word_boxes`` and left out of staging; the stages that read staging treat it as a page
the extraction found nothing on.

Staging is chart-wide on purpose: a value's features include how often it repeats across the
document, so the pages are extracted together, not one by one.
"""
from __future__ import annotations

from modules import confidence as conf

import json
import logging
from pathlib import Path
from typing import Any, Optional

from common.config import KV_DEBUG, chart_dir, page_image_path
from common.db import (
    connect,
    get_ocr_texts,
    upsert_additional_page_details,
    upsert_ocr_result,
    upsert_provider_signature,
)
from common.db.paths import imaging_csv, ocr_dir, write_csv, write_final1_json, write_final2_json
from apps.worker.stages._support import (
    mark_completed,
    mark_processing,
    mark_skipped,
    pass1_ruled_out,
    stage_run,
)

from . import engine, staging
from .heading.extract import heading_fields
from .ocr_input import has_word_boxes, page_for_extraction
from .results import (
    ADDITIONAL_CSV_COLS,
    SIGNATURE_CSV_COLS,
    additional_csv_row,
    additional_fields,
    signature_csv_row,
    signature_fields,
)

logger = logging.getLogger(__name__)

STAGE = "kv_extract"

# Heading detector field ids → the section_headers level the review UI draws (1 = heading).
HEADING_LEVEL = {"Heading": 1, "Subheading": 2}


def _page_json(raw: Optional[str]) -> Optional[dict[str, Any]]:
    """A stored OCR row as a dict, or None for plain text (no boxes in it)."""
    if not raw:
        return None
    try:
        parsed = json.loads(raw)
    except (ValueError, TypeError):
        return None
    return parsed if isinstance(parsed, dict) else None


def _norm_box(box: list[float], page_w: float, page_h: float) -> Optional[dict[str, float]]:
    """CSS fractions (0–1) of a top-left pixel box, the ``norm`` the section_headers items carry."""
    if page_w <= 0 or page_h <= 0:
        return None

    def clip(value: float) -> float:
        return round(max(0.0, min(1.0, float(value))), 5)

    left, top, right, bottom = box
    return {
        "left": clip(left / page_w),
        "top": clip(top / page_h),
        "width": clip((right - left) / page_w),
        "height": clip((bottom - top) / page_h),
    }


def section_headers_of(staged_page: staging.StagedPage) -> list[dict[str, Any]]:
    """The page's headings in the shape the OCR JSON and the review UI read."""
    page_w = float(staged_page.width or 0)
    page_h = float(staged_page.height or 0)
    headers: list[dict[str, Any]] = []
    for field_id in heading_fields():
        for row in staged_page.selected(field_id):
            box = row.get("box")
            headers.append(
                {
                    "text": row.get("text") or "",
                    "level": HEADING_LEVEL.get(row.get("level") or "", 2),
                    "bbox": list(box) if box else [],
                    "page_width": page_w or None,
                    "page_height": page_h or None,
                    "coord_origin": "TOPLEFT" if box else None,
                    "norm": _norm_box(box, page_w, page_h) if box else None,
                }
            )
    headers.sort(key=_header_top_left)
    return headers


def heading_candidates_of(staged_page: Optional[staging.StagedPage]) -> dict[str, Any]:
    """Every heading row the detector found on the page, accepted or not, with the page size:
    the staged page cut down to its heading fields. review-ui's Production Mode draws the
    headings and the lighter candidates from it, as Local Mode does from the staging file."""
    if staged_page is None:
        return {}
    fields = {field_id: staged_page.rows(field_id) for field_id in heading_fields()}
    if not any(fields.values()):
        return {}
    return {"width": staged_page.width, "height": staged_page.height, "fields": fields}


def extraction_fields_of(staged_page: Optional[staging.StagedPage], model_version: str = "") -> dict[str, Any]:
    """Every field the extraction staged for the page, as in the staging file: review-ui's
    Production Mode builds the Extraction tab from it, as Local Mode does from the file."""
    if staged_page is None or not staged_page.fields:
        return {}
    return {
        "width": staged_page.width,
        "height": staged_page.height,
        "model_version": model_version,
        "fields": staged_page.fields,
        "absent": staged_page.absent,
    }


def _header_top_left(item: dict[str, Any]) -> tuple[float, float]:
    box = item.get("bbox")
    if isinstance(box, (list, tuple)) and len(box) >= 2:
        try:
            return (float(box[1]), float(box[0]))
        except (TypeError, ValueError):
            pass
    return (float("inf"), float("inf"))


def _load_json(path: Path) -> Optional[dict[str, Any]]:
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        logger.warning("Could not read %s: %s", path, exc)
        return None
    return data if isinstance(data, dict) else None


def _merge_headers(
    existing: Any, extra: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Keep the section-header stage's headings and add extraction headings it missed."""
    kept = [item for item in existing if isinstance(item, dict)] if isinstance(existing, list) else []
    seen = {(item.get("text") or "").strip().casefold() for item in kept}
    merged = list(kept)
    for item in extra:
        key = (item.get("text") or "").strip().casefold()
        if not key or key in seen:
            continue
        merged.append(item)
        seen.add(key)
    return merged


def _rewrite_ocr_json(
    chart_name: str, kind: str, headers_by_page: dict[str, list[dict[str, Any]]]
) -> bool:
    """Add each page's extraction headings to ``ocr/<chart>_final1.json`` or ``_final2.json``."""
    path = ocr_dir(chart_name) / f"{chart_name}_{kind}.json"
    doc = _load_json(path)
    if doc is None:
        return False
    pages = []
    for page in doc.get("pages") or []:
        if isinstance(page, dict) and str(page.get("fileName") or "") in headers_by_page:
            name = str(page["fileName"])
            page = {
                **page,
                "section_headers": _merge_headers(
                    page.get("section_headers"), headers_by_page[name]
                ),
            }
        pages.append(page)
    if kind == "final1":
        write_final1_json(chart_name, pages, model=str(doc.get("model") or "docling+rapidocr"))
    else:
        write_final2_json(chart_name, pages)
    return True


def _store_headings(
    conn: Any, chart_id: int, page_ids: dict[str, int], headers_by_page: dict[str, list[dict[str, Any]]]
) -> None:
    """Merge the headings into the stored ``ocr_results`` JSON of every engine that read the page."""
    for ocr_type in ("azuredocintel", "docling"):
        stored = get_ocr_texts(conn, chart_id, ocr_type)
        for name, headers in headers_by_page.items():
            page_json = _page_json(stored.get(page_ids[name]))
            if page_json is None:
                continue
            page_json["section_headers"] = _merge_headers(
                page_json.get("section_headers"), headers
            )
            upsert_ocr_result(
                conn,
                chart_id=chart_id,
                page_id=page_ids[name],
                ocr_type=ocr_type,
                raw_text=json.dumps(page_json, default=str),
            )


def run(chart_id: int, *, force: bool = False) -> dict[str, Any]:
    with stage_run(chart_id, STAGE, force=force) as ctx:
        if not ctx.todo:
            return {"chart_id": chart_id, "pages_done": 0, "skipped": ctx.skipped, "reason": "nothing_to_do"}

        ready = engine.readiness()
        if not ready.get("ready"):
            reason = str(ready.get("reason") or "extraction_not_ready")
            logger.warning("kv_extract skipped for chart %s: %s", ctx.chart_name, reason)
            with connect() as conn:
                mark_skipped(conn, ctx, list(ctx.todo), "extraction_not_ready")
            return {
                "chart_id": chart_id,
                "ready": False,
                "reason": reason,
                "pages_done": 0,
                "skipped": ctx.skipped,
            }

        with connect() as conn:
            final2 = get_ocr_texts(conn, chart_id, "azuredocintel")
            final1 = get_ocr_texts(conn, chart_id, "docling")
            # 2026-11-04 (user): pass-1 blank / junk pages are read too (Final OCR 1 word boxes),
            # so member name, ID and DOB are extracted on them; only a pass-1 duplicate (it
            # takes its original's values) is skipped.
            from common.db import get_blank_junk_flags

            pass1_flags = get_blank_junk_flags(conn, chart_id, pass_no=1)
            ruled_out = {pid for pid in pass1_ruled_out(conn, chart_id) if pass1_flags.get(pid) == "duplicate"}
            mark_skipped(conn, ctx, sorted(ruled_out & ctx.todo), "duplicate_pass1")

        # The whole chart is extracted together, whichever pages are still to do.
        pages: list[dict[str, Any]] = []
        no_boxes: list[int] = []
        from_final1 = 0
        for page in ctx.pages:
            if page["id"] in ruled_out:
                continue
            image = page_image_path(ctx.chart_name, page["page_name"])
            extractable = page_for_extraction(
                _page_json(final2.get(page["id"])),
                _page_json(final1.get(page["id"])),
                page_name=page["page_name"],
                page_number=page.get("page_number"),
                image_path=image,
            )
            if extractable is None:
                no_boxes.append(page["id"])
                continue
            if not has_word_boxes(_page_json(final2.get(page["id"]))):
                from_final1 += 1
            pages.append(extractable)

        with connect() as conn:
            mark_skipped(conn, ctx, no_boxes, "no_word_boxes")
            for page in ctx.pages_todo:
                mark_processing(conn, ctx, page["id"])
        if from_final1:
            logger.info(
                "chart %s: %d page(s) extracted from Final1 word boxes (no Final2 read)",
                ctx.chart_name, from_final1,
            )
        if no_boxes:
            logger.warning(
                "chart %s: %d of %d page(s) have no word boxes in Final2 or Final1; "
                "nothing is extracted from them",
                ctx.chart_name, len(no_boxes), len(ctx.pages),
            )

        version = engine.model_version()
        result = engine.extract_chart(ctx.chart_name, pages) if pages else None
        payload = staging.build(ctx.chart_name, result, version) if result else {
            "version": staging.SCHEMA_VERSION,
            "chart_name": ctx.chart_name,
            "model_version": version,
            "pages": {},
        }
        path = staging.write(ctx.chart_name, payload)
        debug_path = write_kv_debug(ctx.chart_name, payload)
        staged = staging.read(ctx.chart_name)

        # Headings go where the section-header stage wrote them.
        page_ids = {page["page_name"]: page["id"] for page in ctx.pages}
        headers_by_page = {
            staged_page.name: section_headers_of(staged_page)
            for staged_page in staged or []
            if staged_page.name in page_ids
        }
        signature_rows: list[dict[str, Any]] = []
        additional_rows: list[dict[str, Any]] = []
        flagged: dict[int, list[dict[str, Any]]] = {}
        finishing = {item["id"] for item in ctx.pages_todo}
        with connect() as conn:
            _store_headings(conn, chart_id, page_ids, headers_by_page)
            for page in ctx.pages:
                staged_page = staged.page(page["page_name"]) if staged else None
                page_no = _chosen(staged_page, "page_no")
                headers = headers_by_page.get(page["page_name"]) or []
                sig = page_signature(staged_page)
                found_flags = provider_llm_flags(sig, staged_page)
                if found_flags:
                    flagged[page["id"]] = found_flags
                extra = additional_fields(page_no, headers, heading_candidates_of(staged_page))
                extra["extraction_fields"] = extraction_fields_of(
                    staged_page, getattr(staged, "model_version", "") if staged else ""
                )
                upsert_additional_page_details(
                    conn, chart_id=chart_id, page_id=page["id"], fields=extra
                )
                # The same row as the signature CSV; imaging_final reads it from here.
                upsert_provider_signature(conn, chart_id=chart_id, page_id=page["id"], fields=sig)
                signature_rows.append(
                    signature_csv_row(
                        ctx.chart_name, page["page_name"], page.get("page_number"), sig
                    )
                )
                additional_rows.append(
                    additional_csv_row(
                        ctx.chart_name, page["page_name"], page.get("page_number"), extra
                    )
                )
                if page["id"] in finishing:
                    mark_completed(conn, ctx, page["id"])
        # 2026-12-06 (user): P1-P4, the very bad, unsure signature reads, for the LLM stage.
        from common import llm_flags

        llm_flags.record(ctx.chart_name, "provider", flagged)
        signature_csv = write_csv(
            imaging_csv(ctx.chart_name, "provider_signature"),
            SIGNATURE_CSV_COLS,
            signature_rows,
        )
        additional_csv = write_csv(
            imaging_csv(ctx.chart_name, "additional_page_details"),
            ADDITIONAL_CSV_COLS,
            additional_rows,
        )
        for kind in ("final1", "final2"):
            _rewrite_ocr_json(ctx.chart_name, kind, headers_by_page)

        headings = sum(len(headers) for headers in headers_by_page.values())
        logger.info(
            "Key/value extraction: %d page(s) staged, %d heading(s) (model %s)",
            len(headers_by_page), headings, version,
        )
        return {
            "chart_id": chart_id,
            "staging": str(path),
            "model_version": version,
            "pages_done": ctx.done,
            "pages_extracted": len(pages),
            "pages_no_word_boxes": len(no_boxes),
            "headings": headings,
            "provider_signature_csv": str(signature_csv),
            "additional_page_details_csv": str(additional_csv),
            "kv_debug": str(debug_path) if debug_path else "",
            "skipped": ctx.skipped,
        }


def write_kv_debug(chart_name: str, payload: dict[str, Any]) -> Optional[Path]:
    """Raw extractor rows for a check. Written only when KV_DEBUG is on."""
    if not KV_DEBUG:
        return None
    path = chart_dir(chart_name) / "debug" / f"{chart_name}_kv.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    logger.info("Key/value debug: %s", path)
    return path


def _selected(staged_page: Optional[staging.StagedPage], field_id: str) -> list[dict[str, Any]]:
    if staged_page is None:
        return []
    return staged_page.selected(field_id)


def _text_bounds(staged_page: staging.StagedPage) -> Optional[tuple[float, float]]:
    """The page's text extent (top, bottom) from every staged row's box, any field: where the
    page's text starts and ends (2026-12-02, signature position). None without boxes."""
    tops, bottoms = [], []
    for rows in (staged_page.fields or {}).values():
        for row in rows or []:
            box = row.get("box") if isinstance(row, dict) else None
            if isinstance(box, (list, tuple)) and len(box) >= 4:
                try:
                    tops.append(float(box[1]))
                    bottoms.append(float(box[3]))
                except (TypeError, ValueError):
                    continue
    return (min(tops), max(bottoms)) if tops else None


def provider_llm_flags(sig: dict[str, Any], staged_page: Optional[staging.StagedPage]) -> list[dict[str, Any]]:
    """P1-P4 (2026-12-06, user; llm_canon.json flags): the very bad, unsure signature reads for the
    LLM stage, from the page's own Key/Value rows only.

    P1 provider credentials in the page's last lines (the last 35% of its text), outside the
       header, but no signature read;
    P2 a signature key was read ("Electronically signed by" ...) but no signer name after it, or a
       name that is not a name (under two words of two letters or more);
    P3 a signature was found but its confidence is under 0.40;
    P4 the handwritten-signature detector found a signer at 0.80+ that no row used."""
    import re

    from common.llm_flags import flag, threshold
    from modules.extraction.results import _ignored_credential

    if staged_page is None:
        return []
    signed = bool(sig.get("signature_present"))
    confidence = sig.get("confidence")
    confidence = None if confidence is None else float(confidence)
    top, bottom = _text_bounds(staged_page) or (0.0, float(staged_page.height or 0))

    def low_on_page(row: dict[str, Any]) -> bool:
        box = row.get("box")
        if not isinstance(box, (list, tuple)) or len(box) < 4 or not bottom > top:
            return True  # no box: the region alone decides
        centre = (float(box[1]) + float(box[3])) / 2
        return (centre - top) / (bottom - top) >= 1 - float(threshold("P1", "last_lines_share", 0.35))

    def accepted(field: str) -> list[dict[str, Any]]:
        return [r for r in staged_page.rows(field) if isinstance(r, dict) and r.get("accepted")]

    out: list[dict[str, Any]] = []
    if not signed and any(r.get("value") and "header" not in str(r.get("region") or "")
                          and not _ignored_credential(str(r.get("value"))) and low_on_page(r)
                          for r in accepted("provider_credentials")):
        out.append(flag("P1", confidence))
    esigs = [r for r in accepted("electronic_signature") if not str(r.get("source") or "").startswith("handwritten")]
    names = [str(r.get("provider_name") or r.get("ner_text") or "").strip() for r in esigs if r.get("key")]
    if names and any(len([w for w in re.findall(r"[A-Za-z]+", n) if len(w) >= 2]) < 2 for n in names):
        out.append(flag("P2", confidence, keys=len(names)))
    if signed and confidence is not None and confidence < float(threshold("P3", "confidence_below", 0.40)):
        out.append(flag("P3", confidence))
    hand = [r for r in staged_page.rows("electronic_signature") if isinstance(r, dict)
            and str(r.get("source") or "").startswith("handwritten")]
    best = max((float(r.get("model_score") if r.get("model_score") is not None else r.get("score") or 0) for r in hand),
               default=0.0)
    if not signed and best >= float(threshold("P4", "score_min", 0.80)):
        out.append(flag("P4", confidence, score=best))
    return out


def page_signature(staged_page: Optional[staging.StagedPage]) -> dict[str, Any]:
    """The page's provider signature row (results.signature_fields): its accepted
    electronic signatures; with a single one, its accepted provider_name and
    provider_credentials rows for what that signature lacks."""
    if staged_page is None:
        # 2026-12-03 (user): Key/Value Extract never read the page: Signature No, still with a
        # low confidence -- the backup (0.40), flagged -- never blank.
        return {**signature_fields(None), "confidence": conf.backup()}
    # Every row: signature_fields counts the accepted ones and those scored above 0.7.
    fields = signature_fields(
        staged_page.rows("electronic_signature"),
        staged_page.rows("provider_name"),
        staged_page.rows("provider_credentials"),
        page_height=staged_page.height,
        text_bounds=_text_bounds(staged_page),
    )
    if fields.get("confidence") is None:
        # No signature and no provider: how sure the page has none (2026-10-25, user).
        fields["confidence"] = staged_page.absent.get("electronic_signature")
    if fields.get("confidence") is None:
        # 2026-11-19 (user): a Not Found always has a confidence: a signature row was there but
        # gave no name or credentials -> how sure there is no provider name (1 - the best
        # turned-down candidate's p), else the backup.
        fields["confidence"] = staged_page.absent.get("provider_name", conf.backup())
    # 2026-11-01 (user): a signature block's role words are never part of the name.
    from modules.names import trim_provider_name, trim_signers

    if fields.get("provider_name"):
        trimmed = trim_provider_name(fields["provider_name"]) or None
        if trimmed is None and fields.get("signature_present"):
            # A clinic / hospital left after trimming (2026-11-19, user): Signature Yes, the
            # provider Not Found, the confidence capped at 0.30.
            fields["provider_dropped"] = "facility"
            fields["confidence"] = conf.dropped(fields.get("confidence"))
        fields["provider_name"] = trimmed
    if isinstance(fields.get("signers"), list):
        fields["signers"] = trim_signers(fields["signers"])
    return fields


def _chosen(staged_page: Optional[staging.StagedPage], field_id: str) -> Optional[dict[str, Any]]:
    chosen = _selected(staged_page, field_id)
    return chosen[0] if chosen else None


def ensure_staging(chart_id: int, chart_name: str) -> staging.Staged:
    """The chart's staging, running the extraction first when there is none.

    Re-running one later stage on its own (``only=["member_verify"]``) finds no
    file yet. The extraction reads stored OCR, so it is run again. When the
    weights are not installed, an empty staging is returned and the caller
    keeps its own rules.
    """
    staged = staging.read(chart_name)
    if staged is not None:
        return staged
    if not engine.readiness().get("ready"):
        logger.info("chart %s: extraction weights are not ready; later stages use their own rules", chart_name)
        return staging.Staged({"version": staging.SCHEMA_VERSION, "pages": {}, "model_version": ""})
    logger.info("chart %s: no extraction staging; running the extraction first", chart_name)
    run(chart_id, force=True)
    staged = staging.read(chart_name)
    if staged is None:
        return staging.Staged({"version": staging.SCHEMA_VERSION, "pages": {}, "model_version": ""})
    return staged
