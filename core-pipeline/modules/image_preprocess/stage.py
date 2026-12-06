"""Stage: page quality + page kind (handwritten / printed ...) → ocr_quality_results.

Runs on the page as the rotation stage left it (``rotation_stage.py``, run first since 2026-12-06:
the handwritten share reads tall, vertically spread ink, which a sideways page would fake), and
keeps that stage's columns and ``quality_detail.rotation`` / rotation confidences.

Uses:
  * ConvNeXt HW classifier (``hw_printed``), with RF pickle fallback.
    Empty sheets are uncertain (``blank_page``) and never reach the model.
    Faint marks are uncertain. Spread ink can upgrade printed to handwritten.
  * Engineering quality analyzer (``quality_analyzer``) — real scores, not a placeholder
  * Label post-process: Handwritten + High → Medium, the score capped to 0.69 (raw kept)
"""
from __future__ import annotations

import json
import logging
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any

from common.config import STAGE_WORKERS, page_image_path
from common.db import connect, get_quality_map, upsert_quality
from common.db.paths import imaging_csv, write_csv
from apps.worker.stages._support import mark_completed, mark_failed, mark_processing, stage_run

logger = logging.getLogger(__name__)

# Charts of a batch run stage 1 at the same time. The first use of torch, the
# ConvNeXt checkpoint, OpenCV and pytesseract from several threads at once can
# deadlock on Linux (imports of C extensions are not reliably thread-safe), so
# each is loaded here once, by one thread, before any page thread starts.
_warm_lock = threading.Lock()
_warmed = False


def _warm_up() -> None:
    """Import the libraries and load the ConvNeXt model once per process."""
    global _warmed
    if _warmed:
        return
    with _warm_lock:
        if _warmed:
            return
        try:
            from modules.image_preprocess._cv2 import cv2  # noqa: F401
            import numpy  # noqa: F401
            import pytesseract  # noqa: F401
            from PIL import Image  # noqa: F401

            from modules.image_preprocess import hw_printed, osd, quality_analyzer, rotation  # noqa: F401

            hw_printed.load_model()
        except Exception as exc:  # the stage still runs; each page loads lazily
            logger.warning("Stage 1 warm-up incomplete: %s", exc)
        _warmed = True

STAGE = "ocr_quality"


def _classify_hw(image_path: Path) -> tuple[str, float | None, str, dict[str, Any]]:
    """Return (printed|handwritten|mixed|uncertain, confidence, method, page tags).

    The model is loaded inside classify_page, after the blank check, so an
    empty page does not load ConvNeXt. Page tags are the ocr_quality_results
    page-type columns; visibility and area come from the page-tag model only.
    """
    try:
        from modules.image_preprocess.hw_printed import classify_page

        page = classify_page(image_path.read_bytes())
        label, conf, method = page.as_tuple()
        text = str(label).strip().lower()
        method_s = str(method or "model")
        conf_out = None if conf is None else float(conf)
        if "uncertain" in text:
            hw_label = "uncertain"
        elif "mix" in text:
            hw_label = "mixed"
        elif "hand" in text:
            hw_label = "handwritten"
        # RF historically: class 0 = Handwritten, 1 = Printed.
        elif method_s not in {
            "convnext_tiny",
            "convnext_page_tags",
            "page_convnext_plus_ink",
            "blank_page",
            "faint_marks_only",
        } and label in (0, "0"):
            hw_label = "handwritten"
            conf_out = conf_out if conf_out is not None else 0.0
        else:
            hw_label = "printed"
        tags = page.tags()
        tags["document_type"] = tags["document_type"] or hw_label
        # Not a column: stage 1 files it with the other measured values' confidences.
        tags["_visibility_confidence"] = page.visibility_confidence
        # The model's own type probability (before the handwritten-share rule): the area's.
        tags["_area_confidence"] = getattr(page, "model_confidence", None)
        return hw_label, conf_out, method_s, tags
    except Exception as exc:
        logger.warning("HW classify fallback for %s: %s", image_path, exc)
        # Nothing judged the page: a stand-in default, flagged (2026-11-14: confidence.backup).
        from modules import confidence as conf

        return "printed", conf.backup(), "fallback", {"document_type": "printed"}


def _review_required(quality_tag: str | None, tags: dict[str, Any]) -> bool:
    """Low quality, uncertain page type, or not visible.

    A blank sheet's sharpness and contrast say nothing, so its quality is ignored.
    """
    document_type = tags.get("document_type")
    low_quality = quality_tag == "low" and document_type != "blank"
    return low_quality or document_type == "uncertain" or tags.get("is_visible") is False


def _measure_quality(image_path: Path) -> dict[str, Any]:
    """Run the engineering quality analyzer. Never raises."""
    try:
        from modules.image_preprocess._cv2 import cv2

        from modules.image_preprocess.quality_analyzer import analyze_quality, read_embedded_dpi

        arr = cv2.imread(str(image_path))
        if arr is None:
            raise RuntimeError(f"Could not read image: {image_path}")
        dpi = read_embedded_dpi(image_path)
        result = analyze_quality(arr, dpi)
        return {
            "quality_tag": result.quality_tag,
            "quality_score": result.score_01,
            "quality_detail": result.detail_dict(),
            "input_dpi": result.input_dpi,
        }
    except Exception as exc:
        logger.warning("Quality analyzer failed for %s: %s", image_path, exc)
        return {
            "quality_tag": None,
            "quality_score": None,
            "quality_detail": {"error": str(exc)},
            "input_dpi": None,
        }


def _apply_quality_postprocess(
    quality: dict[str, Any],
    document_type: str | None,
) -> dict[str, Any]:
    """Handwritten type + High → Medium (teammate image_preprocessing rule)."""
    from modules.image_preprocess.quality_label_postprocess import (
        apply_quality_label_postprocess,
    )

    tag = apply_quality_label_postprocess(
        quality_tag=quality.get("quality_tag"),
        quality_score=quality.get("quality_score"),
        document_type=document_type,
    )
    detail = dict(quality.get("quality_detail") or {})
    # 2026-12-06 (user): the analyzer's own score, kept; a grade flip caps the shown score.
    detail["raw_quality_score"] = quality.get("quality_score")
    if tag and tag != quality.get("quality_tag"):
        from modules.image_preprocess.quality_label_postprocess import score_in_band

        detail["label_postprocess"] = (
            f"{quality.get('quality_tag')}→{tag} (handwritten)"
        )
        quality = {**quality, "quality_tag": tag, "quality_score": score_in_band(quality.get("quality_score"), tag)}
    return {**quality, "quality_detail": detail}

HW_COLS = [
    "chart_name",
    "page_name",
    "page_number",
    "handwritten_or_printed",
    "handwritten_label",
    "confidence",
    "method",
    "document_type",
    "handwritten_probability",
    "is_visible",
    "handwritten_area_pct",
    "visibility_confidence",
    "handwritten_area_confidence",
]

QUALITY_COLS = [
    "chart_name",
    "page_name",
    "page_number",
    "quality_tag",
    "quality_score",
    "input_dpi",
    "review_required",
]

# The rotation stage's columns and confidences, carried over when the quality stage rewrites a row.
ROTATION_FIELDS = ("orientation_angle", "tilt_angle", "mirrored", "rotation_applied")
ROTATION_CONFIDENCES = ("orientation", "mirrored", "tilt")


def _measure(args: tuple[dict[str, Any], str, dict[str, Any]]) -> dict[str, Any]:
    page, chart_name, prior = args
    try:
        # The page as the rotation stage left it (corrected-pages/ when it turned or straightened it).
        scored_path = page_image_path(chart_name, page["page_name"])
        prior_detail = prior.get("quality_detail") or {}
        if isinstance(prior_detail, str):
            prior_detail = json.loads(prior_detail)
        prior_confidences = prior_detail.get("confidences") or {}
        hw_label, hw_conf, hw_method, tags = _classify_hw(scored_path)
        visibility_conf = tags.pop("_visibility_confidence", None)
        area_conf = tags.pop("_area_confidence", None)
        quality = _apply_quality_postprocess(
            _measure_quality(scored_path), tags.get("document_type")
        )
        # The measured values' confidences (2026-10-26, user), in quality_detail: the turn and
        # flip (one decision) and the tilt (the rotation stage's, kept), visibility (the page-tag
        # model's probability) and the handwritten area (as sure as the page tag it comes with).
        quality["quality_detail"] = {
            **(quality.get("quality_detail") or {}),
            **({"rotation": prior_detail["rotation"]} if "rotation" in prior_detail else {}),
            "confidences": {
                k: v for k, v in {
                    **{key: prior_confidences.get(key) for key in ROTATION_CONFIDENCES},
                    "visibility": visibility_conf,
                    "handwritten_area": (area_conf if area_conf is not None else hw_conf)
                    if tags.get("handwritten_area_pct") is not None else None,
                }.items() if v is not None
            },
        }
        page_type = {
            **tags,
            "review_required": _review_required(quality.get("quality_tag"), tags),
        }
        return {
            "page_id": page["id"],
            "page_name": page["page_name"],
            "page_number": page.get("page_number"),
            "rot": {k: prior.get(k) for k in ROTATION_FIELDS},
            "hw_label": hw_label,
            "hw_conf": hw_conf,
            "hw_method": hw_method,
            "quality": quality,
            "page_type": page_type,
            "error": "",
        }
    except Exception as exc:
        logger.exception("Quality failed for %s", page["page_name"])
        return {
            "page_id": page["id"],
            "page_name": page["page_name"],
            "page_number": page.get("page_number"),
            "error": str(exc),
        }


def _rewrite_csvs(conn: Any, chart_id: int, chart_name: str) -> tuple[Path, Path]:
    """Rebuild CSVs from stored rows, so a resumed run stays consistent (the rotation CSV is the
    rotation stage's)."""
    from common.db import list_quality_for_csv

    rows = list_quality_for_csv(conn, chart_id)

    hw_rows: list[dict[str, Any]] = []
    quality_rows: list[dict[str, Any]] = []
    for row in rows:
        label = row["printed_or_handwritten"] or "printed"
        confs = row.get("confidences") or {}
        if isinstance(confs, str):
            confs = json.loads(confs)
        if label == "handwritten":
            hw_display = "Handwritten"
        elif label == "uncertain":
            hw_display = "Uncertain"
        elif label == "mixed":
            hw_display = "Mixed"
        else:
            hw_display = "Printed"
        hw_rows.append(
            {
                "chart_name": chart_name,
                "page_name": row["page_name"],
                "page_number": row["page_number"],
                "handwritten_or_printed": label,
                "handwritten_label": hw_display,
                "confidence": row["hw_confidence"],
                "method": row["hw_method"] or "",
                "document_type": row.get("document_type") or "",
                "handwritten_probability": row.get("handwritten_probability"),
                "is_visible": row.get("is_visible"),
                "handwritten_area_pct": row.get("handwritten_area_pct"),
                "visibility_confidence": confs.get("visibility"),
                "handwritten_area_confidence": confs.get("handwritten_area"),
            }
        )
        quality_rows.append(
            {
                "chart_name": chart_name,
                "page_name": row["page_name"],
                "page_number": row["page_number"],
                "quality_tag": row["quality_tag"] or "",
                "quality_score": row["quality_score"],
                "input_dpi": row["input_dpi"],
                "review_required": row.get("review_required"),
            }
        )

    return (
        write_csv(imaging_csv(chart_name, "hw_printed"), HW_COLS, hw_rows),
        write_csv(imaging_csv(chart_name, "quality"), QUALITY_COLS, quality_rows),
    )


def run(chart_id: int, *, force: bool = False) -> dict[str, Any]:
    with stage_run(chart_id, STAGE, force=force) as ctx:
        todo = ctx.pages_todo
        with connect() as conn:
            prior = get_quality_map(conn, chart_id)
            for page in todo:
                mark_processing(conn, ctx, page["id"])
        # mark_processing leaves the last page in the log context. The pool
        # below is the whole chart, not page 29.
        from common.logging_setup import set_current_page

        set_current_page("")

        measured: list[dict[str, Any]] = []
        if todo:
            workers = max(1, min(STAGE_WORKERS, len(todo)))
            _warm_up()
            logger.info("Quality/HW workers=%d", workers)
            # Progress about every 10% of the chart, so a long run shows it is alive.
            step = max(1, len(todo) // 10)
            results: dict[int, dict[str, Any]] = {}
            with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="page") as pool:
                futures = {
                    pool.submit(_measure, (p, ctx.chart_name, prior.get(p["id"]) or {})): i
                    for i, p in enumerate(todo)
                }
                for done, future in enumerate(as_completed(futures), start=1):
                    results[futures[future]] = future.result()
                    if done % step == 0 or done == len(todo):
                        logger.info("Quality/HW %d/%d pages done", done, len(todo))
            measured = [results[i] for i in range(len(todo))]

        with connect() as conn:
            for item in measured:
                if item.get("error"):
                    mark_failed(
                        conn, ctx, item["page_id"], item["error"], item["page_name"]
                    )
                    continue
                rot = item["rot"]
                q = item.get("quality") or {}
                upsert_quality(
                    conn,
                    chart_id=chart_id,
                    page_id=item["page_id"],
                    printed_or_handwritten=item["hw_label"],
                    # The rotation stage's values, unchanged.
                    orientation_angle=rot["orientation_angle"],
                    tilt_angle=rot["tilt_angle"],
                    mirrored=rot["mirrored"],
                    rotation_applied=bool(rot["rotation_applied"]),
                    hw_method=item["hw_method"],
                    hw_confidence=item["hw_conf"],
                    quality_tag=q.get("quality_tag"),
                    quality_score=q.get("quality_score"),
                    quality_detail=q.get("quality_detail"),
                    input_dpi=q.get("input_dpi"),
                    **item["page_type"],
                )
                mark_completed(conn, ctx, item["page_id"])

            hw_path, quality_path = _rewrite_csvs(conn, chart_id, ctx.chart_name)

        return {
            "chart_id": chart_id,
            "hw_csv": str(hw_path),
            "quality_csv": str(quality_path),
            "pages_done": ctx.done,
            "errors": ctx.errors,
        }
