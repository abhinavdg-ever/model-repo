"""Stage: section-header match from on-disk Final1 / Final2 OCR JSON.

Reads ``ocr/<chart>_final1.json`` and ``*_final2.json``, derives header
candidates from stored structure (``section_header_candidates``, Azure
``pagesMeta`` lines, or Docling ``document``), filters against
``section_header_canon.json``, and writes ``section_headers`` back — no OCR.
Then (2026-12-19) the chart's and each page's language: ``tag_language``.

Re-run after editing the canon list or matcher:

    curl -X POST .../api/charts/run -d '{"chart_id": N, "only": ["section_headers"]}'
    python cli.py run --chart-id N --only section_headers
"""
from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

from common.db import connect, get_ocr_text, get_ocr_texts, upsert_ocr_result
from common.db.paths import ocr_dir, write_final1_json, write_final2_json
from apps.worker.stages._support import (
    mark_completed,
    mark_failed,
    mark_processing,
    mark_skipped,
    stage_run,
)
from modules.ocr.section_headers_io import (
    page_has_ocr_payload,
    refresh_page_headers,
)

logger = logging.getLogger(__name__)

STAGE = "section_headers"

# Best text first, as utilities/spanish_check.py reads it.
LANGUAGE_ENGINES = ("azuredocintel", "docling", "tesseract")


def tag_language(chart_id: int) -> dict[str, Any]:
    """2026-12-19 (user: "can spanish check be run during the pipeline and updates?"): once every OCR engine has
    read the chart, write chart_list.language and page_list.language (modules/ocr/language.py, the rule
    utilities/spanish_check.py uses). Never fails the stage: a problem is logged and returned."""
    from common.db import list_pages, set_languages
    from modules.ocr.language import chart_call

    try:
        with connect() as conn:
            pages = sorted(list_pages(conn, chart_id), key=lambda p: (int(p.get("page_number") or 0), int(p["id"])))
            texts = {engine: get_ocr_texts(conn, chart_id, engine) for engine in LANGUAGE_ENGINES}
            best = [(int(p["id"]), next((texts[e][p["id"]] for e in LANGUAGE_ENGINES
                                         if (texts[e].get(p["id"]) or "").strip()), "")) for p in pages]
            whole, calls = chart_call(best)
            set_languages(conn, chart_id, chart_language=whole.language, chart_share=whole.spanish_share,
                          page_languages={pid: c.language for pid, c in calls.items()},
                          page_shares={pid: c.spanish_share for pid, c in calls.items()})
        spanish = sum(1 for c in calls.values() if c.language == "spanish")
        logger.info("Language: chart %s (Spanish %.0f%%), %d of %d page(s) Spanish", whole.language,
                    whole.spanish_share * 100, spanish, len(calls))
        return {"language": whole.language, "spanish_share": round(whole.spanish_share, 4), "spanish_pages": spanish}
    except Exception as exc:  # the language is a filter, never a reason to stop a chart
        logger.warning("Language check failed for chart %s: %s", chart_id, exc)
        return {"language": None, "language_error": str(exc)}


def _load_json(path: Path) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        logger.warning("Could not read %s: %s", path, exc)
        return None
    return data if isinstance(data, dict) else None


def _pages_by_name(doc: dict[str, Any] | None) -> dict[str, dict[str, Any]]:
    if not doc:
        return {}
    out: dict[str, dict[str, Any]] = {}
    for page in doc.get("pages") or []:
        if not isinstance(page, dict):
            continue
        name = str(page.get("fileName") or "").strip()
        if name:
            out[name] = page
    return out


def _sync_db_page(
    conn: Any,
    *,
    chart_id: int,
    page_id: int,
    ocr_type: str,
    page_doc: dict[str, Any],
) -> None:
    """Merge refreshed headers into the stored ``ocr_results.raw_text`` JSON."""
    stored = get_ocr_text(conn, chart_id, page_id, ocr_type)
    base: dict[str, Any] = {}
    if stored:
        try:
            parsed = json.loads(stored)
            if isinstance(parsed, dict):
                base = parsed
        except (ValueError, TypeError):
            base = {"content": str(stored)}
    base.update(
        {
            "section_header_candidates": page_doc.get("section_header_candidates")
            or [],
            "section_headers": page_doc.get("section_headers") or [],
        }
    )
    for key in (
        "pageNumber",
        "fileName",
        "content",
        "markdown",
        "pagesMeta",
        "engine",
        "languages",
        "features",
        "document",
        "skippedReason",
    ):
        if key in page_doc and page_doc[key] is not None:
            base[key] = page_doc[key]
    upsert_ocr_result(
        conn,
        chart_id=chart_id,
        page_id=page_id,
        ocr_type=ocr_type,
        raw_text=json.dumps(base, default=str),
    )


def run(chart_id: int, *, force: bool = False) -> dict[str, Any]:
    with stage_run(chart_id, STAGE, force=force) as ctx:
        final1_path = ocr_dir(ctx.chart_name) / f"{ctx.chart_name}_final1.json"
        final2_path = ocr_dir(ctx.chart_name) / f"{ctx.chart_name}_final2.json"
        final1_doc = _load_json(final1_path)
        final2_doc = _load_json(final2_path)

        if final1_doc is None and final2_doc is None:
            with connect() as conn:
                mark_skipped(
                    conn,
                    ctx,
                    sorted(ctx.todo),
                    "no_final_ocr_json",
                )
            logger.warning(
                "Section headers: no %s or %s — nothing to derive",
                final1_path.name,
                final2_path.name,
            )
            return {
                "chart_id": chart_id,
                "final1_path": str(final1_path),
                "final2_path": str(final2_path),
                "pages_done": ctx.done,
                "skipped": ctx.skipped,
                "errors": ctx.errors,
                "headers_kept": 0,
                **tag_language(chart_id),
            }

        f1_by_name = _pages_by_name(final1_doc)
        f2_by_name = _pages_by_name(final2_doc)

        # 2026-11-14 (user): Docling runs on every page, so pass-1 blank / junk / duplicate pages
        # get their section headers too (were skipped as "blank_junk_pass1").
        todo_pages = [p for p in ctx.pages if p["id"] in ctx.todo]
        with connect() as conn:
            for page in todo_pages:
                mark_processing(conn, ctx, page["id"])

        headers_kept = 0
        touched_final1 = False
        touched_final2 = False

        with connect() as conn:
            for page in todo_pages:
                name = page["page_name"]
                try:
                    # 2026-12-06 (user; Overview stage 5): headers on BOTH engines' text, each
                    # stored with its own engine (no mirroring of Azure's onto Docling). Readers
                    # pick: one page -> Doc Intel, else Docling; between two pages -> the same
                    # engine on both (modules/ocr/same_engine.py).
                    f2_page = f2_by_name.get(name)
                    f1_page = f1_by_name.get(name)
                    done_any = False
                    # HQ-printed / no-ink Final2 stubs are empty: nothing to match there.
                    if f2_page is not None and page_has_ocr_payload(f2_page) and (
                        not str(f2_page.get("skippedReason") or "").strip()
                        or f2_page.get("pagesMeta") or f2_page.get("section_header_candidates")
                    ):
                        refreshed = refresh_page_headers(f2_page, kind="final2", use_minilm=True)
                        headers_kept += len(refreshed.get("section_headers") or [])
                        f2_by_name[name] = refreshed
                        touched_final2 = done_any = True
                        _sync_db_page(conn, chart_id=chart_id, page_id=page["id"],
                                      ocr_type="azuredocintel", page_doc=refreshed)
                    if f1_page is not None and page_has_ocr_payload(f1_page):
                        refreshed = refresh_page_headers(f1_page, kind="final1", use_minilm=True)
                        headers_kept += len(refreshed.get("section_headers") or [])
                        f1_by_name[name] = refreshed
                        touched_final1 = done_any = True
                        _sync_db_page(conn, chart_id=chart_id, page_id=page["id"],
                                      ocr_type="docling", page_doc=refreshed)
                    if not done_any:
                        mark_skipped(conn, ctx, [page["id"]], "no_ocr_payload")
                        continue

                    mark_completed(conn, ctx, page["id"])
                except Exception as exc:
                    logger.exception(
                        "Section headers failed for %s", page["page_name"]
                    )
                    mark_failed(
                        conn, ctx, page["id"], str(exc), page["page_name"]
                    )

        # Rewrite JSON files from the refreshed page maps (full chart).
        if touched_final1 or final1_doc is not None:
            model = (final1_doc or {}).get("model") or "docling+rapidocr"
            # Keep pages that were not in todo unchanged from the original doc.
            if final1_doc is not None:
                pages = []
                for page in final1_doc.get("pages") or []:
                    if not isinstance(page, dict):
                        continue
                    name = str(page.get("fileName") or "")
                    pages.append(f1_by_name.get(name, page))
                write_final1_json(ctx.chart_name, pages, model=str(model))
            elif f1_by_name:
                write_final1_json(
                    ctx.chart_name, list(f1_by_name.values()), model=str(model)
                )

        if touched_final2 or final2_doc is not None:
            if final2_doc is not None:
                pages = []
                for page in final2_doc.get("pages") or []:
                    if not isinstance(page, dict):
                        continue
                    name = str(page.get("fileName") or "")
                    pages.append(f2_by_name.get(name, page))
                write_final2_json(ctx.chart_name, pages)
            elif f2_by_name:
                write_final2_json(ctx.chart_name, list(f2_by_name.values()))

        # If we only had disk JSON and refreshed via refresh_ocr_json_doc path
        # for pages outside todo — already handled page-by-page above.

        logger.info(
            "Section headers: %d page(s), %d header(s) kept (final1=%s final2=%s)",
            ctx.done,
            headers_kept,
            final1_path.name if final1_path.is_file() else "missing",
            final2_path.name if final2_path.is_file() else "missing",
        )
        return {
            "chart_id": chart_id,
            "final1_path": str(final1_path),
            "final2_path": str(final2_path),
            "pages_done": ctx.done,
            "skipped": ctx.skipped,
            "errors": ctx.errors,
            "headers_kept": headers_kept,
            **tag_language(chart_id),
        }


