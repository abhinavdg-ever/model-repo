"""Stage: final OCR 1 (Docling layout + RapidOCR) → ocr_results + JSON file.

Preferred engine is Docling with local RapidOCR ``.pth`` models (layout,
TableFormer, reading order) — the V1 ``os_ocr.py`` path. When Docling or the
model files are missing, falls back to RapidOCR-onnxruntime only (Tesseract is
already stage 2 / prelim — it is not repeated here).

``ocr_results.ocr_type`` stays ``'docling'`` — that is the slot the review UI
labels "Final (OSS)".
"""
from __future__ import annotations

import json
import logging
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Optional

from common.config import (
    DOCLING_PAGE_TIMEOUT_SECONDS,
    DOCLING_WORKERS,
    STAGE_WORKERS,
    page_image_path,
)
from common.db import (
    connect,
    get_ocr_texts,
    upsert_ocr_result,
)
from common.db.paths import write_final1_json
from apps.worker.stages._support import (
    mark_completed,
    mark_failed,
    mark_processing,
    stage_run,
    unwrap_ocr_content,
)

logger = logging.getLogger(__name__)

STAGE = "ocr_final1"

_engine_lock = threading.Lock()
_onnx_engine: Any = None
_onnx_ready = False


def _get_onnx_engine() -> Any:
    """Fallback RapidOCR (onnxruntime) when Docling is unavailable."""
    global _onnx_engine, _onnx_ready
    if _onnx_ready:
        return _onnx_engine
    with _engine_lock:
        if _onnx_ready:
            return _onnx_engine
        try:
            from rapidocr_onnxruntime import RapidOCR

            _onnx_engine = RapidOCR()
        except Exception as exc:
            logger.warning("RapidOCR-onnx unavailable (%s)", exc)
            _onnx_engine = None
        _onnx_ready = True
        return _onnx_engine


def _ocr_onnx(image_path: Path) -> dict[str, Any]:
    """RapidOCR-onnx text plus word boxes cut from each detected line."""
    engine = _get_onnx_engine()
    if engine is None:
        raise RuntimeError(
            "RapidOCR-onnxruntime is not installed; final1 has no Tesseract "
            "fallback (prelim already uses Tesseract). "
            "Install rapidocr-onnxruntime or enable Docling + .pth models."
        )
    from modules.image_preprocess._cv2 import LOCK as CV_LOCK

    # RapidOCR runs OpenCV inside: one page at a time, never beside stage 1's OpenCV
    # calls (heap corruption on the VM with several at once; 2026-11-01).
    with CV_LOCK:
        result, _ = engine(str(image_path))
    from PIL import Image

    from modules.extraction.ocr_input import words_from_line

    with Image.open(image_path) as image:
        width, height = image.size
    lines: list[str] = []
    words: list[dict[str, Any]] = []
    for item in result or []:
        if not isinstance(item, (list, tuple)) or len(item) < 2:
            continue
        box, text = item[0], str(item[1] or "")
        if not text.strip():
            continue
        lines.append(text)
        points = list(box or [])
        xs = [float(point[0]) for point in points if len(point) >= 2]
        ys = [float(point[1]) for point in points if len(point) >= 2]
        if xs and ys:
            words.extend(words_from_line(text, min(xs), min(ys), max(xs), max(ys)))
    return {"content": "\n".join(lines), "words": words, "width": width, "height": height}


def _ocr_one(args: tuple[dict[str, Any], Path, bool, str]) -> dict[str, Any]:
    page, image_path, prefer_docling, chart_name = args
    from common.logging_setup import reset_current_chart, set_current_chart, set_worker_name

    set_worker_name(f"page-{page.get('page_number') or page['id']}")
    chart_token = set_current_chart(chart_name)
    out: dict[str, Any] = {
        "page_id": page["id"],
        "page_name": page["page_name"],
        "page_number": page.get("page_number"),
        "content": "",
        "markdown": "",
        "document": None,
        "section_header_candidates": [],
        "section_headers": [],
        "engine": "unknown",
        "error": "",
    }
    try:
        if not image_path.is_file():
            raise FileNotFoundError(f"Missing page image: {image_path}")

        if prefer_docling:
            from modules.ocr.docling_ocr import (
                convert_image_with_timeout,
                get_converter,
            )

            converter = get_converter()
            if converter is not None:
                try:
                    extracted = convert_image_with_timeout(
                        image_path,
                        converter=converter,
                        timeout_seconds=DOCLING_PAGE_TIMEOUT_SECONDS,
                    )
                    content = extracted.get("content") or ""
                    elapsed = extracted.get("elapsed_seconds")
                    # Docling's result stands whatever its length. The only
                    # fallback is a hard failure — the page timeout or an
                    # exception. A thin page is reported, not replaced: with
                    # cell matching on, short output is the page, not a
                    # half-finished convert.
                    out["content"] = content
                    out["markdown"] = extracted.get("markdown") or content
                    out["document"] = extracted.get("document")
                    out["section_header_candidates"] = (
                        extracted.get("section_header_candidates") or []
                    )
                    out["section_headers"] = extracted.get("section_headers") or []
                    # High-quality printed pages skip Final2. Extraction then
                    # reads these boxes, so they have to land on the stored page.
                    out["words"] = extracted.get("words") or []
                    out["width"] = extracted.get("width")
                    out["height"] = extracted.get("height")
                    out["engine"] = "docling+rapidocr"
                    logger.info(
                        "Final1 Docling ok %s in %.1fs (chars=%d)",
                        page["page_name"],
                        elapsed or 0.0,
                        len(content),
                    )
                    return out
                except TimeoutError as exc:
                    logger.warning("%s — falling back to RapidOCR-onnx", exc)
                except Exception as exc:
                    logger.warning(
                        "Docling failed for %s (%s) — falling back to RapidOCR-onnx",
                        page["page_name"],
                        exc,
                    )

        read = _ocr_onnx(image_path)
        out["content"] = read.get("content") or ""
        out["markdown"] = out["content"]
        out["words"] = read.get("words") or []
        out["width"] = read.get("width")
        out["height"] = read.get("height")
        out["engine"] = "rapidocr-onnx"
        return out
    except Exception as exc:
        logger.exception("Final1 OCR failed for %s", page["page_name"])
        out["error"] = str(exc)
        return out
    finally:
        reset_current_chart(chart_token)




def run(chart_id: int, *, force: bool = False) -> dict[str, Any]:
    # Docling is used automatically when the package + RapidOCR .pth models are
    # present — no enable flag. Otherwise RapidOCR-onnx only.
    prefer_docling = False
    engine_label = "rapidocr-onnx"
    try:
        from modules.ocr.docling_ocr import converter_reason, get_converter

        if get_converter() is not None:
            prefer_docling = True
            engine_label = "docling+rapidocr"
        else:
            logger.info(
                "Docling final1 not ready (%s); using RapidOCR-onnx. "
                "Output is still {chart}_final1.json.",
                converter_reason() or "unavailable",
            )
    except Exception as exc:
        logger.info("Docling final1 unavailable (%s); using RapidOCR-onnx", exc)

    with stage_run(chart_id, STAGE, force=force) as ctx:
        with connect() as conn:
            # Every page (2026-12-06, user): Final OCR 1 runs right after Tesseract, before
            # blank / junk pass 1; later stages set the pages pass 1 settles aside
            # (stages/_support.pass1_ruled_out).
            todo = [p for p in ctx.pages if p["id"] in ctx.todo]
            for page in todo:
                mark_processing(conn, ctx, page["id"])

        from common.db import get_quality_map, page_blocks_prelim
        from modules.ocr.edge_check import check as edge_check, fix_text, spacing_fix

        # Docling's first / last row against Tesseract's (2026-11-19, user): a row only
        # split or run together differently takes Tesseract's line; a missing one is
        # recorded for the routing (modules/ocr/edge_check.py). Trusted Tesseract only.
        tesseract: dict[int, str] = {}
        quality: dict[int, Any] = {}
        if todo:
            with connect() as conn:
                tesseract = get_ocr_texts(conn, chart_id, "tesseract")
                quality = get_quality_map(conn, chart_id)

        def write_page(conn: Any, item: dict[str, Any]) -> None:
            nonlocal engine_label
            if item.get("error"):
                mark_failed(
                    conn, ctx, item["page_id"], item["error"], item["page_name"]
                )
                return
            page_doc = {
                "pageNumber": item.get("page_number"),
                "fileName": item["page_name"],
                "content": item.get("content") or "",
                "markdown": item.get("markdown") or item.get("content") or "",
                "engine": item.get("engine"),
                "section_header_candidates": item.get("section_header_candidates")
                or [],
                "section_headers": item.get("section_headers") or [],
            }
            tess = unwrap_ocr_content(tesseract.get(item["page_id"]))
            if tess.strip() and page_doc["content"].strip() and not page_blocks_prelim(quality.get(item["page_id"])):
                fixed, edges = edge_check(page_doc["content"], tess)
                page_doc["edge_check"] = edges
                if fixed != page_doc["content"]:
                    page_doc["content"] = fixed
                    page_doc["markdown"] = fix_text(page_doc["markdown"], tess)
                # 2026-12-06 (user; Overview stage 3): every line that differs from Tesseract's only
                # in spacing takes Tesseract's line.
                spaced, n = spacing_fix(page_doc["content"], tess)
                page_doc["spacing_fixed"] = n
                if n:
                    page_doc["content"] = spaced
                    page_doc["markdown"] = spacing_fix(page_doc["markdown"], tess)[0]
            page_doc["words"] = list(item.get("words") or [])
            if item.get("width"):
                page_doc["width"] = item["width"]
            if item.get("height"):
                page_doc["height"] = item["height"]
            if item.get("document") is not None:
                page_doc["document"] = item["document"]
            upsert_ocr_result(
                conn,
                chart_id=chart_id,
                page_id=item["page_id"],
                ocr_type="docling",
                raw_text=json.dumps(page_doc, default=str),
            )
            mark_completed(conn, ctx, item["page_id"])
            if item.get("engine"):
                engine_label = str(item["engine"])

        if todo:
            # Docling is heavy; still fan out, but keep the shared converter.
            if prefer_docling:
                from modules.ocr.docling_ocr import get_converter

                get_converter()
            else:
                _get_onnx_engine()
            workers = max(1, min(STAGE_WORKERS, len(todo)))
            if prefer_docling:
                # Torch RapidOCR + Docling thrash under fan-out; serial by default.
                workers = max(1, min(DOCLING_WORKERS, workers))
                logger.info(
                    "Final1 Docling workers=%d timeout=%.0fs",
                    workers,
                    DOCLING_PAGE_TIMEOUT_SECONDS,
                )
            else:
                logger.info("Final1 RapidOCR-onnx workers=%d", workers)
            # 2026-12-26 (memory): each page is written as it comes back, in page order (pool.map), and
            # dropped -- the stage used to hold every page's Docling document, words and markdown until the
            # last page was read. One short transaction per page.
            with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="page") as pool:
                for item in pool.map(
                    _ocr_one,
                    [
                        (
                            p,
                            page_image_path(ctx.chart_name, p["page_name"]),
                            prefer_docling,
                            ctx.chart_name,
                        )
                        for p in todo
                    ],
                ):
                    with connect() as conn:
                        write_page(conn, item)
                    del item
        del tesseract, quality

        with connect() as conn:
            stored = get_ocr_texts(conn, chart_id, "docling")

        # 2026-12-26 (memory): one page at a time -- parsed, written, dropped (was every page's parsed
        # document in one list, then one json.dumps of the whole chart).
        def out_pages():
            for page in ctx.pages:
                raw = stored.get(page["id"])
                page_doc: dict[str, Any] = {
                    "pageNumber": page.get("page_number"),
                    "fileName": page["page_name"],
                    "content": "",
                    "markdown": "",
                    "section_header_candidates": [],
                    "section_headers": [],
                }
                if raw:
                    try:
                        parsed = json.loads(raw)
                        if isinstance(parsed, dict):
                            page_doc.update(parsed)
                            page_doc["fileName"] = page["page_name"]
                            page_doc["pageNumber"] = page.get("page_number")
                        else:
                            page_doc["content"] = str(parsed)
                            page_doc["markdown"] = page_doc["content"]
                    except (ValueError, TypeError):
                        page_doc["content"] = raw
                        page_doc["markdown"] = raw
                yield page_doc

        out = write_final1_json(ctx.chart_name, out_pages(), model=engine_label, page_count=len(ctx.pages))
        # Remove a stale .txt from older runs so Local Mode prefers the JSON.
        legacy_txt = out.with_suffix(".txt")
        if legacy_txt.is_file():
            try:
                legacy_txt.unlink()
            except OSError:
                pass

        return {
            "chart_id": chart_id,
            "ocr_path": str(out),
            "engine": engine_label,
            "pages_done": ctx.done,
            "skipped": ctx.skipped,
            "errors": ctx.errors,
        }
