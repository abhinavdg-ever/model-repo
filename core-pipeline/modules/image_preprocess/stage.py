"""Stage: rotation + page quality + handwritten/printed → ocr_quality_results.

Uses:
  * Tesseract OSD + geometric tilt (``modules.image_preprocess.rotation`` / ``osd``)
  * ConvNeXt HW classifier (``hw_printed``), with RF pickle fallback.
    Empty sheets are uncertain (``blank_page``) and never reach the model.
    Faint marks are uncertain. Spread ink can upgrade printed to handwritten.
  * Engineering quality analyzer (``quality_analyzer``) — real scores, not a placeholder
  * Label post-process: Handwritten + High → Medium (score unchanged)
"""
from __future__ import annotations

import json
import logging
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any, Optional

from common.config import (
    MAX_TILT_TO_APPLY,
    ROTATION_CORRECTION_ENABLED,
    STAGE_WORKERS,
    corrected_page_filename,
    corrected_pages_dir,
    page_image_source,
    pages_dir,
)
from common.db import connect, set_page_image_source, upsert_quality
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
    if tag and tag != quality.get("quality_tag"):
        detail = dict(quality.get("quality_detail") or {})
        detail["label_postprocess"] = (
            f"{quality.get('quality_tag')}→{tag} (handwritten)"
        )
        quality = {**quality, "quality_tag": tag, "quality_detail": detail}
    return quality


def text_orientation(correction: float) -> float:
    """How far the text sits rotated counter-clockwise from upright, as scanned.

    That is the clockwise turn that straightens the page, which is how client
    ground truth records it. Text running bottom-to-top needs a 90 turn and is
    stored as 90.
    """
    return float(int(round(float(correction or 0))) % 360)


def _detect_rotation(image_path: Path) -> dict[str, Any]:
    try:
        from modules.image_preprocess._cv2 import cv2

        image = cv2.imread(str(image_path))
        if image is None:
            raise RuntimeError(f"Could not read image: {image_path}")
        # Coarse rotation comes from Tesseract OSD, not from the geometric
        # detector. The detector recovered 0 of 6 sideways pages and reported
        # confidence 1.000 on the wrong answers; OSD was exact on all four
        # orientations.
        from modules.image_preprocess.osd import detect_rotation as osd_rotation
        from modules.image_preprocess.rotation import (
            page_for_reading,
            orientation_that_reads,
            read_page,
            STRONG_READ_ENGLISH,
            tilt_on_upright,
            tilt_that_reads,
        )

        # 2026-11-07 (user): on a visual page the turn is measured with VISUAL_CROP trimmed off
        # every side, so a thin upright header / footer round a sideways card does not decide
        # it. The correction is still applied to the whole page.
        _hw_label, _hw_conf, _hw_method, tags = _classify_hw(image_path)
        seen = _trim(image, VISUAL_CROP) if tags.get("document_type") == "visual" else image
        osd = osd_rotation(seen)
        if osd is not None:
            proposed = int(osd["rotation"])
            method = "osd"
            osd_confidence = float(osd["confidence"])
        else:
            # No OSD answer — a sparse page, or Tesseract without the osd
            # traineddata. Do NOT fall back to the detector's coarse rotation:
            # it is wrong more often than it is right, and a confidently wrong
            # rotation is worse than none. Start from the page as it arrived.
            proposed = 0
            method = "osd_undecided"
            osd_confidence = 0.0

        # Every correction is kept only if Tesseract reads the page better
        # with it. Turn and mirror first: OSD's turn stands when the page
        # reads at it; otherwise the turn (and, failing that, the flip) that
        # reads best is kept, and a page nothing reads keeps OSD's turn. An
        # empty sheet has nothing to read and keeps OSD's answer.
        orientation, mirrored = float(proposed), False
        # 2026-11-03 (user): a second opinion from the page's letter shapes (rotation_cv).
        # OSD and it agreeing decide the turn, 0 included (no reading search); when they
        # disagree the reading rule decides as before. Both 0 on a page that does not read
        # well: only the mirror is tried, at 0, and kept when the flipped page reads and
        # reads more English (a face-down scan; 2026-11-03, user).
        cv_turn, cv_detail = _cv_result(seen)
        agreed = osd is not None and cv_turn is not None and cv_turn == proposed
        small = None
        # 2026-11-06 (user): on a visual page CV's quarter-turn (90 / 270) is final, whatever OSD
        # says -- no reading search (a picture has too little text to read either way).
        cv_final = tags.get("document_type") == "visual" and cv_turn in (90, 270)
        if tags.get("document_type") != "blank":
            small = page_for_reading(seen)
            if cv_final:
                orientation, mirrored = float(cv_turn), False
                chosen_read = read_page(small, cv_turn)
                method = "osd_cv_agree" if agreed else "cv_final"
            elif agreed:
                chosen_read = read_page(small, proposed)
                method = "osd_cv_agree"
                if proposed == 0 and not (chosen_read.reads and chosen_read.english >= STRONG_READ_ENGLISH):
                    flipped = read_page(small, 0, mirrored=True)
                    if flipped.reads and flipped.english > chosen_read.english:
                        mirrored, chosen_read, method = True, flipped, "readability"
                elif proposed == 180:
                    # 2026-11-07 (user): both can agree on a wrong 180 (an upright form read
                    # upside down by both). An agreed 180 stands only when the page as it
                    # arrived does not read better. Agreed 90 / 270 stand as before.
                    as_is = read_page(small, 0)
                    if as_is.reads and as_is.english > chosen_read.english:
                        orientation, chosen_read, method = 0.0, as_is, "readability"
            else:
                turn, mirrored, chosen_read = orientation_that_reads(small, proposed)
                orientation = float(turn)
                if turn != proposed or mirrored:
                    method = "readability"
        elif agreed:
            method = "osd_cv_agree"

        # Tilt is measured on the page as it will be saved: after the turn and
        # after the flip, which reverses the direction of any lean. The
        # geometric detector's tilt is measured after its own coarse guess
        # (often 270° on an upright page) and applying that number here
        # rotates a level scan. Like the turn, it is kept only when the
        # straightened page reads at least as well as the unstraightened one.
        tilt = tilt_on_upright(image, int(orientation), mirrored=mirrored)
        if small is not None:
            tilt = tilt_that_reads(
                small,
                int(orientation),
                mirrored,
                tilt,
                chosen_read,
                max_tilt=MAX_TILT_TO_APPLY,
            )

        orientation_conf, tilt_conf = _rotation_confidences(
            method, osd_confidence, chosen_read if small is not None else None, tilt
        )
        # 2026-11-04 (user): both detectors' own answers, for staging/rotation.json.
        debug = {
            "osd": (
                {"rotation": int(osd["rotation"]), "confidence": round(float(osd["confidence"]), 3),
                 "script": osd.get("script")}
                if osd is not None else {"rotation": None, "note": "no OSD answer"}
            ),
            "opencv": cv_detail,
            "agree": bool(agreed),
            "read": (
                {"english_words": chosen_read.english, "tokens": chosen_read.tokens,
                 "english_share": round(chosen_read.share, 3), "reads": bool(chosen_read.reads)}
                if small is not None else {"note": "blank page: not read"}
            ),
            "decision": {
                "turn": int(orientation) % 360, "mirrored": bool(mirrored), "tilt": round(float(tilt), 2),
                "method": method, "confidence": orientation_conf,
            },
        }
        return {
            "orientation_angle": orientation,
            "tilt_angle": tilt,
            "mirrored": mirrored,
            "orientation_confidence": orientation_conf,
            "tilt_confidence": tilt_conf,
            # A tilt over the limit is recorded but not applied, so on its
            # own it does not make the page need a corrected copy.
            "needs_correction": bool(
                orientation != 0
                or mirrored
                or 0 < abs(tilt) <= MAX_TILT_TO_APPLY
            ),
            "rotation_applied": False,
            "method": method,
            "osd_confidence": osd_confidence,
            "cv_rotation": cv_turn,
            "debug": debug,
            # Kept so the correction can be applied at full resolution without
            # re-reading the file. Not persisted.
            "_image": image,
        }
    except Exception as exc:
        logger.warning("Rotation detect fallback for %s: %s", image_path, exc)
        return {
            "orientation_angle": 0.0,
            "tilt_angle": 0.0,
            "mirrored": False,
            "needs_correction": False,
            "rotation_applied": False,
            "method": "fallback",
            # Nothing judged the page: a stand-in (0.5 x degraded).
            "orientation_confidence": _stand_in(),
            "tilt_confidence": _stand_in(),
        }


# Share of each side trimmed off a visual page before its turn is measured (2026-11-07, user: 5%).
VISUAL_CROP = 0.05


def _trim(image: Any, share: float) -> Any:
    """``image`` with ``share`` of its height / width cut off every side."""
    height, width = image.shape[:2]
    dy, dx = int(height * share), int(width * share)
    if dy * 2 >= height or dx * 2 >= width:
        return image
    return image[dy:height - dy, dx:width - dx]


def _stand_in() -> float:
    from modules import confidence as conf

    return conf.score(0.5, "degraded", module="image_preprocess")


def _cv_result(image: Any) -> tuple[Optional[int], dict[str, Any]]:
    """(rotation_cv's turn or None, its full answer for staging/rotation.json)."""
    try:
        from modules.image_preprocess.rotation_cv import detect_rotation

        result = detect_rotation(image)
    except Exception as exc:  # noqa: BLE001 - the reading rule still decides
        logger.debug("rotation_cv failed: %s", exc)
        return None, {"rotation": None, "note": f"failed: {exc}"}
    detail = {
        "rotation": int(result.rotation) % 360,
        "sideways_score": float(result.sideways_score),
        "flip_score": float(result.flip_score),
        "letters": int(result.letters),
        "lines": int(result.lines),
        **({"note": result.note} if result.note else {}),
        "details": result.details,
    }
    if result.note:
        return None, {**detail, "rotation": None}
    return int(result.rotation) % 360, detail


def _rotation_confidences(
    method: str, osd_confidence: float, read: Any, tilt: float
) -> tuple[Optional[float], Optional[float]]:
    """How sure the turn (and flip) and the tilt are (modules/confidence.py,
    2026-10-26, user). Turn: Tesseract OSD's own confidence, open-ended, mapped to
    0-1 as 1 - exp(-c / osd_scale), backed by how well the page reads as English at the
    chosen turn (the share of English words; the reading test confirms it); when the
    reading test overruled OSD: that share x overturned; no OSD answer: that share x
    fallback. A page with nothing to read (blank): OSD's alone. Tilt: how well the page
    reads at the kept tilt; a tilt over the limit (recorded, not applied) x conflict."""
    import math

    from modules import confidence as conf

    scale = float(conf.settings_for("image_preprocess", {"osd_scale": 3.0})["osd_scale"])
    osd_p = 1.0 - math.exp(-max(0.0, osd_confidence) / scale) if osd_confidence else None
    share = float(read.share) if read is not None and read.tokens else None
    if method == "osd_cv_agree":
        # Two independent readers agree: OSD's own confidence, fully backed.
        turn = conf.score(conf.backed(osd_p or 0.0, 1.0), module="image_preprocess")
    elif method == "osd":
        turn = conf.backed(osd_p or 0.0, share or 0.0) if share is not None else osd_p
        turn = conf.score(turn, module="image_preprocess")
    elif method in ("readability", "cv_final"):
        # cv_final: a visual page turned by rotation_cv's quarter-turn, against OSD.
        turn = conf.score(share if share is not None else 0.5, "overturned", module="image_preprocess")
    else:  # osd_undecided
        turn = conf.score(share if share is not None else 0.5, "fallback", module="image_preprocess")
    if share is None:
        tilt_conf = conf.score(0.5, "fallback", module="image_preprocess")
    else:
        tilt_conf = conf.score(share, "conflict" if abs(tilt) > MAX_TILT_TO_APPLY else "", module="image_preprocess")
    return turn, tilt_conf


ROTATION_COLS = [
    "chart_name",
    "page_name",
    "page_number",
    "orientation",
    "rotation_deg",
    "tilt_angle",
    "mirrored",
    "rotation_applied",
    "orientation_confidence",
    "tilt_confidence",
]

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


def _clear_corrected(chart_name: str, page_name: str) -> None:
    """Remove this page's corrected image from an earlier run.

    Every later stage reads a corrected image whenever one exists
    (``config.page_image_path``), so a file left over from a run whose turn,
    flip or tilt has since been undone would keep being OCR'd.
    """
    cdir = corrected_pages_dir(chart_name)
    for name in {corrected_page_filename(page_name), page_name}:
        (cdir / name).unlink(missing_ok=True)


def _write_corrected(
    chart_name: str, page_name: str, rot: dict[str, Any]
) -> Path | None:
    """Write the corrected page under corrected-pages/, or None when untouched.

    Called only after the readability checks, so ``rot`` holds the turn, flip
    and tilt that survived them. A page is written only when correction is
    enabled and one of those changes it; otherwise corrected-pages/ holds
    nothing for it and later stages read pages/. A TIFF source that needs
    correcting is saved as ``{stem}.jpg``.
    """
    _clear_corrected(chart_name, page_name)
    if not (ROTATION_CORRECTION_ENABLED and rot.get("needs_correction")):
        return None

    image = rot.get("_image")
    if image is None:
        return None
    try:
        from modules.image_preprocess._cv2 import cv2

        from modules.image_preprocess.rotation import correct_image

        out_img = correct_image(
            image,
            {
                "rotation": int(rot["orientation_angle"]) % 360,
                "tilt": float(rot["tilt_angle"]),
                "mirror": bool(rot["mirrored"]),
            },
            max_tilt_abs=MAX_TILT_TO_APPLY,
        )
        dest = corrected_pages_dir(chart_name) / corrected_page_filename(page_name)
        dest.parent.mkdir(parents=True, exist_ok=True)
        if dest.suffix.lower() in {".jpg", ".jpeg"}:
            ok = cv2.imwrite(str(dest), out_img, [int(cv2.IMWRITE_JPEG_QUALITY), 92])
        else:
            ok = cv2.imwrite(str(dest), out_img)
        if not ok:
            raise RuntimeError(f"cv2.imwrite returned False for {dest}")
        return dest
    except Exception as exc:
        logger.warning("Rotation correction failed for %s: %s", page_name, exc)
        return None


def _measure(args: tuple[dict[str, Any], Path, str]) -> dict[str, Any]:
    page, image_path, chart_name = args
    try:
        rot = _detect_rotation(image_path)
        # Correct FIRST, then classify + score on the image later stages
        # will OCR.
        corrected = _write_corrected(chart_name, page["page_name"], rot)
        rot["rotation_applied"] = corrected is not None
        rot.pop("needs_correction", None)
        scored_path = corrected or image_path
        use_corrected, image_relpath = page_image_source(chart_name, page["page_name"])
        hw_label, hw_conf, hw_method, tags = _classify_hw(scored_path)
        visibility_conf = tags.pop("_visibility_confidence", None)
        area_conf = tags.pop("_area_confidence", None)
        quality = _apply_quality_postprocess(
            _measure_quality(scored_path), tags.get("document_type")
        )
        # The measured values' confidences (2026-10-26, user), in quality_detail: the turn and
        # flip (one decision), the tilt, visibility (the page-tag model's probability) and
        # the handwritten area (as sure as the page tag it comes with).
        quality["quality_detail"] = {
            **(quality.get("quality_detail") or {}),
            "confidences": {
                k: v for k, v in {
                    "orientation": rot.get("orientation_confidence"),
                    "mirrored": rot.get("orientation_confidence"),
                    "tilt": rot.get("tilt_confidence"),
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
            "rot": {k: v for k, v in rot.items() if not k.startswith("_")},
            "hw_label": hw_label,
            "hw_conf": hw_conf,
            "hw_method": hw_method,
            "quality": quality,
            "page_type": page_type,
            "use_corrected": use_corrected,
            "image_path": image_relpath,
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


def _rewrite_csvs(conn: Any, chart_id: int, chart_name: str) -> tuple[Path, Path, Path]:
    """Rebuild CSVs from stored rows, so a resumed run stays consistent."""
    from common.db import list_quality_for_csv

    rows = list_quality_for_csv(conn, chart_id)

    rotation_rows: list[dict[str, Any]] = []
    hw_rows: list[dict[str, Any]] = []
    quality_rows: list[dict[str, Any]] = []
    for row in rows:
        orientation = float(row["orientation_angle"] or 0)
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
        rotation_rows.append(
            {
                "chart_name": chart_name,
                "page_name": row["page_name"],
                "page_number": row["page_number"],
                "orientation": str(int(orientation)),
                "rotation_deg": orientation,
                "tilt_angle": float(row["tilt_angle"] or 0),
                "mirrored": bool(row["mirrored"]),
                "rotation_applied": bool(row["rotation_applied"]),
                "orientation_confidence": confs.get("orientation"),
                "tilt_confidence": confs.get("tilt"),
            }
        )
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
        write_csv(imaging_csv(chart_name, "rotation"), ROTATION_COLS, rotation_rows),
        write_csv(imaging_csv(chart_name, "hw_printed"), HW_COLS, hw_rows),
        write_csv(imaging_csv(chart_name, "quality"), QUALITY_COLS, quality_rows),
    )


def run(chart_id: int, *, force: bool = False) -> dict[str, Any]:
    with stage_run(chart_id, STAGE, force=force) as ctx:
        todo = ctx.pages_todo
        root = pages_dir(ctx.chart_name)

        with connect() as conn:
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
            logger.info("Quality/rotation/HW workers=%d", workers)
            # Progress about every 10% of the chart, so a long run shows it is alive.
            step = max(1, len(todo) // 10)
            results: dict[int, dict[str, Any]] = {}
            with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="page") as pool:
                futures = {
                    pool.submit(_measure, (p, root / p["page_name"], ctx.chart_name)): i
                    for i, p in enumerate(todo)
                }
                for done, future in enumerate(as_completed(futures), start=1):
                    results[futures[future]] = future.result()
                    if done % step == 0 or done == len(todo):
                        logger.info("Quality/rotation/HW %d/%d pages done", done, len(todo))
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
                    # Stored as the text's orientation, not the correction.
                    orientation_angle=text_orientation(rot["orientation_angle"]),
                    tilt_angle=rot["tilt_angle"],
                    mirrored=rot["mirrored"],
                    rotation_applied=rot["rotation_applied"],
                    hw_method=item["hw_method"],
                    hw_confidence=item["hw_conf"],
                    quality_tag=q.get("quality_tag"),
                    quality_score=q.get("quality_score"),
                    quality_detail=q.get("quality_detail"),
                    input_dpi=q.get("input_dpi"),
                    **item["page_type"],
                )
                set_page_image_source(
                    conn,
                    item["page_id"],
                    use_corrected=bool(item.get("use_corrected")),
                    image_path=item.get("image_path")
                    or f"pages/{item['page_name']}",
                )
                mark_completed(conn, ctx, item["page_id"])

            rot_path, hw_path, quality_path = _rewrite_csvs(
                conn, chart_id, ctx.chart_name
            )
        rotation_json = _write_rotation_json(ctx.chart_name, measured)
        _append_rotation_log(ctx.chart_name, measured)

        return {
            "chart_id": chart_id,
            "rotation_csv": str(rot_path),
            "hw_csv": str(hw_path),
            "quality_csv": str(quality_path),
            "rotation_json": str(rotation_json) if rotation_json else None,
            "pages_done": ctx.done,
            "errors": ctx.errors,
        }


def _write_rotation_json(chart_name: str, measured: list[dict[str, Any]]) -> Optional[Path]:
    """2026-11-04 (user): ``staging/rotation.json``: per page, Tesseract OSD's answer, the
    OpenCV letter-shape detector's answer (rotation_cv), whether they agree, how the chosen
    turn reads, and the decision. Pages of an earlier run that this run did not measure stay."""
    import json
    from datetime import datetime, timezone

    from common.config import staging_dir

    path = staging_dir(chart_name) / "rotation.json"
    try:
        old = json.loads(path.read_text(encoding="utf-8")).get("pages") or {} if path.is_file() else {}
    except (OSError, ValueError):
        old = {}
    pages = dict(old)
    for item in measured:
        if item.get("error"):
            pages[item["page_name"]] = {"page_number": item.get("page_number"), "error": item["error"]}
            continue
        rot = item.get("rot") or {}
        pages[item["page_name"]] = {
            "page_number": item.get("page_number"),
            **(rot.get("debug") or {"note": f"no detector output ({rot.get('method')})"}),
        }
    from common.staging_files import with_summary, write_json

    pages = dict(sorted(pages.items(), key=lambda kv: (kv[1].get("page_number") or 0, kv[0])))
    body = with_summary({
        "version": 2,
        "chart_name": chart_name,
        "updated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "pages": pages,
    }, ROTATION_ABOUT, [_rotation_row(name, page) for name, page in pages.items()])
    if write_json(path, body, indent=2) is None:
        logger.warning("staging/rotation.json not written for %s", chart_name)
        return None
    return path


ROTATION_ABOUT = {
    "what": "Was each page turned, flipped or tilted, and was it straightened? Stage 1 asks two detectors "
            "(Tesseract OSD and an OpenCV letter-shape check) and confirms the turn by reading the page.",
    "fields": {
        "status": "Upright | Turned N degrees | Mirrored | Tilted | Not measured",
        "decision": "the turn / flip / tilt kept for the page",
        "decided_by": "which method settled it",
        "probability": "how sure the turn is",
        "detectors_agree": "Yes when Tesseract OSD and OpenCV gave the same turn",
        "features": "each detector's answer and how well the page reads as English at the chosen turn",
    },
}


def _rotation_row(name: str, page: dict[str, Any]) -> dict[str, Any]:
    """rotation.json 'summary' (2026-11-29, user): one plain-English row per page."""
    from common.staging_files import drop_empty, pct, yes_no

    if page.get("error") or "decision" not in page:
        return drop_empty({"page": name, "page_number": page.get("page_number"), "status": "Not measured",
                           "why": page.get("error") or page.get("note")})
    d = page.get("decision") or {}
    turn, tilt = int(d.get("turn") or 0), float(d.get("tilt") or 0.0)
    parts = []
    if turn:
        parts.append(f"Turned {turn} degrees")
    if d.get("mirrored"):
        parts.append("Mirrored")
    if abs(tilt) >= 0.5:
        parts.append(f"Tilted {tilt:+.1f} degrees")
    osd, cv, read = page.get("osd") or {}, page.get("opencv") or {}, page.get("read") or {}
    return drop_empty({
        "page": name,
        "page_number": page.get("page_number"),
        "status": ", ".join(parts) or "Upright",
        "decided_by": d.get("method"),
        "probability": pct(d.get("confidence")),
        "detectors_agree": yes_no(page.get("agree")),
        "features": drop_empty({
            "Tesseract OSD says": None if osd.get("rotation") is None else f"{osd['rotation']} degrees",
            "Tesseract OSD confidence": osd.get("confidence"),
            "OpenCV says": None if cv.get("rotation") is None else f"{cv['rotation']} degrees",
            "OpenCV letters / lines seen": None if cv.get("letters") is None else f"{cv.get('letters')} / {cv.get('lines')}",
            "English words at the chosen turn": pct(read.get("english_share")),
            "Reads as English": yes_no(read.get("reads")),
            "Note": read.get("note") or cv.get("note") or osd.get("note"),
        }),
    })


_ROTATION_LOG_LOCK = __import__("threading").Lock()


def _rotation_log_line(chart_name: str, item: dict[str, Any], stamp: str) -> Optional[str]:
    """One line for a page where OSD or OpenCV turns it (not 0); None otherwise."""
    debug = (item.get("rot") or {}).get("debug") or {}
    osd, cv, decision = debug.get("osd") or {}, debug.get("opencv") or {}, debug.get("decision") or {}
    osd_turn, cv_turn = osd.get("rotation"), cv.get("rotation")
    if not ((osd_turn not in (None, 0)) or (cv_turn not in (None, 0))):
        return None
    osd_text = f"{osd_turn} (conf {osd.get('confidence')})" if osd_turn is not None else "none"
    cv_text = (f"{cv_turn} (sideways {cv.get('sideways_score')}, flip {cv.get('flip_score')})"
               if cv_turn is not None else f"none ({cv.get('note', '')})")
    return "\t".join([
        stamp, f"chart={chart_name}", f"page={item.get('page_name')}",
        f"osd={osd_text}", f"opencv={cv_text}", f"agree={'yes' if debug.get('agree') else 'no'}",
        f"decision={decision.get('turn')}", f"mirrored={'yes' if decision.get('mirrored') else 'no'}",
        f"method={decision.get('method')}", f"confidence={decision.get('confidence')}",
    ])


def _append_rotation_log(chart_name: str, measured: list[dict[str, Any]]) -> None:
    """2026-11-04 (user): ``<LOG_DIR>/rotation.log``, appended on every run: one line per page
    where Tesseract OSD or the OpenCV detector gives a turn other than 0, with both angles
    and the decision."""
    from datetime import datetime, timezone

    from common.logging_setup import resolve_log_dir

    stamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
    lines = [line for item in measured if not item.get("error")
             if (line := _rotation_log_line(chart_name, item, stamp))]
    if not lines:
        return
    try:
        path = resolve_log_dir() / "rotation.log"
        path.parent.mkdir(parents=True, exist_ok=True)
        with _ROTATION_LOG_LOCK, path.open("a", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")
    except OSError as exc:
        logger.warning("rotation.log not written for %s: %s", chart_name, exc)
