"""The rotation LLM, asked inside the rotation stage (2026-12-12, user; overhaul doc, stage 1).

Tesseract OSD and OpenCV each suggest a turn for every page. When EITHER suggests 90, 180 or 270
degrees, the page image and both suggestions go to the LLM (task ``rotation`` in llm_prompts.json),
outside any budget. A page both leave at 0 is never sent. The LLM judges where most of the text, or
the main picture, reads; its degrees win when they differ from the algorithm's, and the image is
turned once, before OCR.

Confidence = min(the algorithm's confidence + raise_max, the LLM's, high_ceiling)
(``modules.confidence.rotation_after_llm``). OpenCV gives a vote strength, not a probability, so the
algorithm's confidence is the rotation stage's own turn confidence (OSD's, backed by the reading check).

Switch: LLM_ROTATION (under LLM_ENABLED). The call's tokens go to run_usage / page_usage.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Optional

from modules.llm_assist import caller

CODE = "R1"
MODULE = "rotation"
TASK = "rotation"
TURNS = (0, 90, 180, 270)


def is_turned(turn: Optional[int]) -> bool:
    return turn is not None and int(turn) % 360 != 0


def needs_llm(osd_turn: Optional[int], cv_turn: Optional[int]) -> bool:
    """Either algorithm suggests a turn (not 0 degrees)."""
    return is_turned(osd_turn) or is_turned(cv_turn)


def ready() -> dict[str, Any]:
    """{enabled, ready, reason} for LLM_ROTATION."""
    from modules.llm_assist.stage import status

    return status(MODULE)


def answer(found: Optional[dict[str, Any]]) -> Optional[dict[str, Any]]:
    """{rotation, confidence, majority, reason} from the JSON (``degrees``; ``rotation`` read too), or
    None when the turn is not a quarter turn. The confidence is the LLM's own (missing: 0.50)."""
    if not isinstance(found, dict):
        return None
    raw = found.get("degrees", found.get("rotation"))
    try:
        turn = int(raw)
    except (TypeError, ValueError):
        return None
    if turn not in TURNS:
        return None
    from modules import confidence as conf

    return {"rotation": turn, "confidence": conf.llm_stated(found.get("confidence")),
            "majority": str(found.get("majority") or "")[:10] or None,
            "reason": str(found.get("reason") or "")[:200]}


def ask(path: Path, candidates: dict[str, Any], *, chart_id: Optional[int] = None,
        page_id: Optional[int] = None) -> dict[str, Any]:
    """One page: {rotation, confidence, majority, reason, model, prompt_version} or {error}.
    ``candidates``: tesseract_deg / _conf, opencv_deg / _conf."""
    image = caller.image_of(path)
    if image is None:
        return {"error": "page image not read"}
    got = caller.ask(TASK, candidates, module=MODULE, images=[("this page", image)], chart_id=chart_id,
                     page_id=page_id, codes=(CODE,))
    if "error" in got and not isinstance(got.get("json"), dict):
        return {"error": got["error"]}
    checked = answer(got.get("json"))
    if checked is None:
        return {"error": "the answer was not a quarter turn"}
    return {**checked, "model": got.get("model"), "prompt_version": got.get("prompt_version")}
