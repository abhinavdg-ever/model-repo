"""Stage: rotation (2026-12-06, user; Imaging Pipeline Overview stage 2) -> ocr_quality_results
(orientation_angle, tilt_angle, mirrored, rotation_applied, quality_detail.confidences /
.rotation) and ``corrected-pages/``.

Runs first, before the quality stage (``stage.py``), so every later stage -- the page-kind model
and its handwritten share (which reads tall, vertically spread ink) included -- sees an upright page.

* Tesseract OSD and the OpenCV letter-shape check (``osd`` / ``rotation_cv``); agreeing, they turn
  the page; disagreeing, the reading check (``rotation.orientation_that_reads``) decides.
* The rotation LLM (2026-12-12, user; overhaul doc stage 1): when OSD or OpenCV, either one, suggests a
  turn, or the rules' final turn is not 0 (2026-12-14, user), the LLM decides from the page image
  (``modules/llm_assist/rotation.py``, LLM_ROTATION, no budget); its degrees win. Confidence =
  min(the algorithm's + 0.25, the LLM's, 0.90). A page left at 0 by both detectors and the rules is
  never sent.
* Tilt: measured on the turned page; over MAX_TILT_TO_APPLY (5 degrees) the page is straightened by
  5 only (capped, not skipped); a straightening that reads more than 10% worse is not applied.
"""
from __future__ import annotations

import json
import logging
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any, Callable, Optional

from common.config import (
    MAX_TILT_TO_APPLY,
    ROTATION_CORRECTION_ENABLED,
    STAGE_WORKERS,
    corrected_page_filename,
    corrected_pages_dir,
    page_image_source,
    pages_dir,
)
from common.db import connect, set_page_image_source, set_rotation
from common.db.paths import imaging_csv, write_csv
from apps.worker.stages._support import mark_completed, mark_failed, mark_processing, stage_run
from modules.image_preprocess.rotation import capped_tilt
from modules.image_preprocess.stage import _classify_hw, _warm_up

logger = logging.getLogger(__name__)

STAGE = "rotation"


def text_orientation(correction: float) -> float:
    """How far the text sits rotated counter-clockwise from upright, as scanned.

    That is the clockwise turn that straightens the page, which is how client
    ground truth records it. Text running bottom-to-top needs a 90 turn and is
    stored as 90.
    """
    return float(int(round(float(correction or 0))) % 360)


def _detect_rotation(image_path: Path, ask: Optional[Callable[[Path, dict[str, Any]], dict[str, Any]]] = None) -> dict[str, Any]:
    """The turn, flip and tilt of one page. ``ask``: the rotation LLM for a page either algorithm
    would turn (modules/llm_assist/rotation.py), or None when it is off."""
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
            capped_tilt,
            tilt_that_reads,
        )

        # 2026-11-07 (user): on a visual page the turn is measured with VISUAL_CROP trimmed off
        # every side, so a thin upright header / footer round a sideways card does not decide
        # it. The correction is still applied to the whole page.
        _hw_label, _hw_conf, _hw_method, tags = _classify_hw(image_path)
        seen = _trim(image, VISUAL_CROP) if tags.get("document_type") == "visual" else image
        osd_weak: dict[str, Any] = {}
        try:
            osd = osd_rotation(seen, weak=osd_weak)
        except TypeError:  # a stand-in detector without ``weak`` (tests)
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

        # 2026-12-12 (user; overhaul doc stage 1): when Tesseract OSD or OpenCV, either one, suggests
        # a turn (90, 180 or 270), the rotation LLM gets the page as it arrived and both suggestions,
        # outside any budget. Its degrees win when they differ from the algorithm's (no reading
        # check against it). A page both leave at 0 is never sent and keeps the algorithm's confidence.
        r1: Optional[dict[str, Any]] = None
        llm_answer: Optional[dict[str, Any]] = None
        algo_method, algo_read = method, chosen_read if small is not None else None
        # 2026-12-19 (user): Extracted keeps the algorithm's turn; the LLM's turns the image and goes to Final (LLM).
        algo_turn, algo_mirrored = int(orientation) % 360, bool(mirrored)
        from modules.llm_assist import rotation as rotation_llm

        # 2026-12-14 (user: "any page predicted non zero by the algorithm has to go into llm ... Final non zero
        # prediction goes for check"): also a page the agreement / reading rules turn (or flip) when neither
        # detector suggested a turn.
        # The detectors' unsure guesses (Tesseract under its confidence floor, OpenCV with a note) count too.
        # 2026-12-23 (user: "Blank image as 90 degrees"; "blank images shouldn't go to llm"): a page that is not a
        # picture and on which Tesseract reads almost nothing, at the chosen turn or as it arrived, has nothing to
        # turn: 0 degrees, no flip, and it is not sent to the rotation LLM.
        if (small is not None and tags.get("document_type") != "visual" and osd is None
                and int(getattr(chosen_read, "tokens", EMPTY_PAGE_TOKENS) or 0) < EMPTY_PAGE_TOKENS
                and int(getattr(read_page(small, 0), "tokens", EMPTY_PAGE_TOKENS) or 0) < EMPTY_PAGE_TOKENS):
            orientation, mirrored, method = 0.0, False, "empty_page"
            algo_method, algo_turn, algo_mirrored = method, 0, False
        empty_page = method == "empty_page"
        osd_guess = proposed if osd is not None else osd_weak.get("rotation")
        cv_guess = cv_turn if cv_turn is not None else cv_detail.get("raw_rotation")
        if not empty_page and (rotation_llm.needs_llm(osd_guess, cv_guess)
                                or int(orientation) % 360 != 0 or mirrored):
            import math as _math

            from modules import confidence as _conf

            osd_scale = float(_conf.settings_for("image_preprocess", {"osd_scale": 3.0})["osd_scale"])
            candidates = {
                "tesseract_deg": proposed if osd is not None else (osd_guess if osd_guess is not None else "no answer"),
                "tesseract_conf": (round(1.0 - _math.exp(-max(0.0, osd_confidence) / osd_scale), 2) if osd is not None
                                   else round(1.0 - _math.exp(-max(0.0, float(osd_weak["confidence"])) / osd_scale), 2)
                                   if osd_weak else "none"),
                "opencv_deg": cv_turn if cv_turn is not None else (f"{cv_guess} (unsure)" if cv_guess is not None else "no answer"),
                "opencv_conf": cv_detail.get("sideways_score" if cv_turn in (90, 270) else "flip_score", "none"),
                # 2026-12-22: the turn the page is sent to the LLM with (llm_assist/rotation.pre_turn).
                "stage_turn": int(orientation) % 360,
            }
            r1 = {"code": rotation_llm.CODE, "candidates": candidates, "asked": ask is not None,
                  "stage_turn": int(orientation) % 360}
            if ask is not None:
                got = ask(image_path, candidates)
                r1["answer"] = got
                sure_algo = _rotation_confidences(algo_method, osd_confidence, algo_read, 0.0)[0]
                if ("rotation" in got and int(got["rotation"]) % 360 != algo_turn
                        and sure_algo is not None and float(sure_algo) >= LLM_OVERTURN_BELOW):
                    # 2026-12-23 (user; 56201346_48816027 page 8: an upside-down form the algorithm turned 180 at
                    # 99.5%, the LLM put back to 0): the LLM does not overturn a turn the algorithm is this sure of.
                    r1["kept"] = "algorithm"
                    r1["rejected"] = (f"the algorithm's {algo_turn} at {float(sure_algo):.1%} >= "
                                      f"{LLM_OVERTURN_BELOW:.0%}: the LLM's {int(got['rotation']) % 360} not used")
                elif ("rotation" in got and small is not None and algo_read is not None
                      and int(got["rotation"]) % 360 != algo_turn
                      and (llm_read := read_page(small, int(got["rotation"]) % 360)).english
                      < getattr(algo_read, "english", 0) and getattr(algo_read, "reads", False)):
                    # 2027-01-01 (user; an upside-down faded lab form the algorithm turned 180, the LLM called the
                    # upright copy upside down and put it back to 0): the LLM overturns the algorithm only when the
                    # page reads at least as well (Tesseract English words) at the LLM's turn.
                    r1["kept"] = "algorithm"
                    r1["rejected"] = (f"reading check: {llm_read.english} English words at the LLM's "
                                      f"{int(got['rotation']) % 360}, {algo_read.english} at the algorithm's {algo_turn}")
                elif "rotation" in got:
                    llm_answer = got
                    r1["kept"] = "llm"
                    if int(got["rotation"]) % 360 != int(orientation) % 360 or mirrored:
                        orientation, mirrored, method = float(got["rotation"]), False, "llm"
                        if small is not None:
                            chosen_read = read_page(small, int(got["rotation"]))
                    else:
                        method = "llm_agrees"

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
            algo_method, osd_confidence, algo_read, tilt
        )
        algo_conf = orientation_conf
        if llm_answer is not None:
            from modules import confidence as _conf

            # min(the algorithm's + raise_max, the LLM's, high_ceiling) -- 2026-12-12, user. Final (LLM)'s.
            orientation_conf = _conf.rotation_after_llm(orientation_conf, None, llm_answer["confidence"])
            if r1 is not None:
                r1["llm_turn"] = int(llm_answer["rotation"]) % 360
                r1["llm_confidence"] = orientation_conf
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
                "tilt_applied": round(capped_tilt(float(tilt), MAX_TILT_TO_APPLY), 2),
                "method": method, "confidence": orientation_conf,
            },
            **({"r1": r1} if r1 else {}),
        }
        return {
            "orientation_angle": orientation,
            # 2026-12-19 (user): what Extracted stores -- the algorithm's turn, flip and confidence.
            "algo_orientation_angle": float(algo_turn),
            "algo_mirrored": algo_mirrored,
            "algo_orientation_confidence": algo_conf,
            "tilt_angle": tilt,
            "mirrored": mirrored,
            "orientation_confidence": orientation_conf,
            "tilt_confidence": tilt_conf,
            # 2026-12-06 (user): a tilt over the limit is straightened by the limit, so any
            # tilt makes a corrected copy (was: over the limit, recorded only).
            "needs_correction": bool(orientation != 0 or mirrored or abs(tilt) > 0),
            "rotation_applied": False,
            "method": method,
            "osd_confidence": osd_confidence,
            "cv_rotation": cv_turn,
            "r1": r1,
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
        # 2026-12-14 (user): the unsure turn is kept as raw_rotation -- it sends the page to the rotation LLM only.
        return None, {**detail, "rotation": None, "raw_rotation": int(result.rotation) % 360}
    return int(result.rotation) % 360, detail


# 2026-12-23 (user): a page (not a picture, no OSD answer) Tesseract reads fewer tokens than this on is not turned.
EMPTY_PAGE_TOKENS = 5
# 2026-12-23 (user): the rotation LLM's turn is used only when the algorithm's own turn confidence is under this.
LLM_OVERTURN_BELOW = 0.95


def _rotation_confidences(
    method: str, osd_confidence: float, read: Any, tilt: float
) -> tuple[Optional[float], Optional[float]]:
    """How sure the turn (and flip) and the tilt are (modules/confidence.py,
    2026-10-26, user). Turn: Tesseract OSD's own confidence, open-ended, mapped to
    0-1 as 1 - exp(-c / osd_scale), backed by how well the page reads as English at the
    chosen turn (the share of English words; the reading test confirms it); when the
    reading test overruled OSD: that share x overturned; no OSD answer: that share x
    fallback. A page with nothing to read (blank): OSD's alone. Tilt: how well the page
    reads at the kept tilt; a tilt over the limit (straightened by the limit only) x conflict."""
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
        # Over the limit the page is straightened by the limit only, so some lean is left: x conflict.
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
    "what": "Was each page turned, flipped or tilted, and was it straightened? The rotation stage asks two "
            "detectors (Tesseract OSD and an OpenCV letter-shape check) and confirms the turn by reading the "
            "page; when either suggests a turn the rotation LLM decides (2026-12-12).",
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
    from common.ist import now_ist
    from common.logging_setup import resolve_log_dir

    stamp = now_ist().isoformat(timespec="seconds")  # IST, like every log (2026-12-07)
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


def _measure(args: tuple[dict[str, Any], Path, str, Optional[Callable[..., dict[str, Any]]]]) -> dict[str, Any]:
    page, image_path, chart_name, ask = args
    try:
        rot = _detect_rotation(image_path, ask=ask)
        corrected = _write_corrected(chart_name, page["page_name"], rot)
        rot["rotation_applied"] = corrected is not None
        rot.pop("needs_correction", None)
        use_corrected, image_relpath = page_image_source(chart_name, page["page_name"])
        return {
            "page_id": page["id"], "page_name": page["page_name"], "page_number": page.get("page_number"),
            "rot": {k: v for k, v in rot.items() if not k.startswith("_")},
            "use_corrected": use_corrected, "image_path": image_relpath, "error": "",
        }
    except Exception as exc:
        logger.exception("Rotation failed for %s", page["page_name"])
        return {"page_id": page["id"], "page_name": page["page_name"],
                "page_number": page.get("page_number"), "error": str(exc)}


def _record_llm_checks(chart_name: str, pages: list[dict[str, Any]], measured: list[dict[str, Any]]) -> None:
    """2026-12-12 (user: all the LLM staging files): the R1 pages' rotation LLM in
    staging/llm_checks.csv (and so llm_assist.csv). Never raises."""
    from common import llm_checks

    try:
        by_id = {p["id"]: p for p in pages}
        rows = []
        for item in measured:
            r1 = (item.get("rot") or {}).get("r1")
            page = by_id.get(item.get("page_id"))
            if not isinstance(r1, dict) or page is None:
                continue
            got = r1.get("answer") if isinstance(r1.get("answer"), dict) else None
            usable = bool(got and "rotation" in got)
            stage_turn = r1.get("stage_turn")
            rows.append(llm_checks.row(
                "rotation", page, "rotation", case=str(r1.get("code") or "R1"), sent=bool(r1.get("asked")),
                not_sent_why="" if r1.get("asked") else "LLM_ROTATION off or not configured",
                extracted={"turn": stage_turn, **(r1.get("candidates") or {})},
                answer=None if got is None else {
                    "json": {k: v for k, v in got.items() if k not in ("model", "prompt_version", "error", "tokens")},
                    "model": got.get("model"), "prompt_version": got.get("prompt_version"), "error": got.get("error"),
                    "tokens": got.get("tokens")},
                kept={"turn": got["rotation"]} if usable and r1.get("kept") == "llm" else {"turn": stage_turn},
                method="llm" if usable and r1.get("kept") == "llm" else ("rejected" if got else None),
                confidence=(got or {}).get("confidence") if usable else None,
                agrees=(int(got["rotation"]) % 360 == int(stage_turn or 0) % 360) if usable else None))
        llm_checks.record(chart_name, "rotation", rows)
        # 2026-12-20 (user: "llm_usage also doesn't seem correct"): the rotation calls' tokens too.
        from common import llm_usage

        llm_usage.record(chart_name, "rotation", "rotation", llm_checks.usage_rows(rows, "rotation", "rotation"))
    except Exception as exc:  # noqa: BLE001 - the file is for people, not the run
        logger.warning("rotation llm_checks rows not written for %s: %s", chart_name, exc)


def _asker(chart_id: int, page_id: int, chart_name: Optional[str] = None) -> Optional[Callable[[Path, dict[str, Any]], dict[str, Any]]]:
    """The rotation LLM for one page, or None when LLM_ROTATION is off or not configured."""
    from modules.llm_assist import rotation as rotation_llm

    if not rotation_llm.ready()["ready"]:
        return None
    return lambda path, candidates: rotation_llm.ask(path, candidates, chart_id=chart_id, page_id=page_id,
                                                     chart_name=chart_name)


def _rewrite_csv(conn: Any, chart_id: int, chart_name: str) -> Path:
    """<chart>_rotation.csv, rebuilt from the stored rows."""
    from common.db import list_quality_for_csv

    rows = []
    for row in list_quality_for_csv(conn, chart_id):
        orientation = float(row["orientation_angle"] or 0)
        confs = row.get("confidences") or {}
        if isinstance(confs, str):
            confs = json.loads(confs)
        rows.append({
            "chart_name": chart_name, "page_name": row["page_name"], "page_number": row["page_number"],
            "orientation": str(int(orientation)), "rotation_deg": orientation,
            "tilt_angle": float(row["tilt_angle"] or 0), "mirrored": bool(row["mirrored"]),
            "rotation_applied": bool(row["rotation_applied"]),
            "orientation_confidence": confs.get("orientation"), "tilt_confidence": confs.get("tilt"),
        })
    return write_csv(imaging_csv(chart_name, "rotation"), ROTATION_COLS, rows)


def run(chart_id: int, *, force: bool = False) -> dict[str, Any]:
    with stage_run(chart_id, STAGE, force=force) as ctx:
        todo = ctx.pages_todo
        root = pages_dir(ctx.chart_name)
        with connect() as conn:
            for page in todo:
                mark_processing(conn, ctx, page["id"])
        from common.logging_setup import set_current_page

        set_current_page("")
        measured: list[dict[str, Any]] = []
        if todo:
            workers = max(1, min(STAGE_WORKERS, len(todo)))
            _warm_up()
            logger.info("Rotation workers=%d", workers)
            step = max(1, len(todo) // 10)
            results: dict[int, dict[str, Any]] = {}
            with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="page") as pool:
                futures = {
                    pool.submit(_measure, (p, root / p["page_name"], ctx.chart_name, _asker(chart_id, p["id"], ctx.chart_name))): i
                    for i, p in enumerate(todo)
                }
                for done, future in enumerate(as_completed(futures), start=1):
                    results[futures[future]] = future.result()
                    if done % step == 0 or done == len(todo):
                        logger.info("Rotation %d/%d pages done", done, len(todo))
            measured = [results[i] for i in range(len(todo))]

        asked = 0
        with connect() as conn:
            for item in measured:
                if item.get("error"):
                    mark_failed(conn, ctx, item["page_id"], item["error"], item["page_name"])
                    continue
                rot = item["rot"]
                # 2026-12-19 (user): Extracted = the algorithm's turn and confidence (the image follows the LLM's).
                algo_conf = rot.get("algo_orientation_confidence", rot.get("orientation_confidence"))
                confidences = {k: v for k, v in {
                    "orientation": algo_conf,
                    "mirrored": algo_conf,
                    "tilt": rot.get("tilt_confidence"),
                }.items() if v is not None}
                r1 = rot.get("r1")
                asked += 1 if r1 and "answer" in r1 else 0
                set_rotation(
                    conn, chart_id=chart_id, page_id=item["page_id"],
                    # Stored as the text's orientation, not the correction.
                    orientation_angle=text_orientation(rot.get("algo_orientation_angle", rot["orientation_angle"])),
                    tilt_angle=rot["tilt_angle"], mirrored=rot.get("algo_mirrored", rot["mirrored"]),
                    rotation_applied=rot["rotation_applied"], confidences=confidences,
                    detail={k: v for k, v in {
                        "method": rot.get("method"), "osd_confidence": rot.get("osd_confidence"),
                        "cv_rotation": rot.get("cv_rotation"),
                        "tilt_applied": capped_tilt(float(rot.get("tilt_angle") or 0), MAX_TILT_TO_APPLY),
                        "r1": r1,
                    }.items() if v is not None},
                )
                set_page_image_source(conn, item["page_id"], use_corrected=bool(item.get("use_corrected")),
                                      image_path=item.get("image_path") or f"pages/{item['page_name']}")
                mark_completed(conn, ctx, item["page_id"])
            rot_path = _rewrite_csv(conn, chart_id, ctx.chart_name)
        rotation_json = _write_rotation_json(ctx.chart_name, measured)
        _record_llm_checks(ctx.chart_name, todo, measured)
        _append_rotation_log(ctx.chart_name, measured)
        if asked:
            logger.info("rotation: %d page(s) asked the rotation LLM (a turn suggested)", asked)
        return {
            "chart_id": chart_id,
            "rotation_csv": str(rot_path),
            "rotation_json": str(rotation_json) if rotation_json else None,
            "rotation_llm_pages": asked,
            "pages_done": ctx.done,
            "errors": ctx.errors,
        }
