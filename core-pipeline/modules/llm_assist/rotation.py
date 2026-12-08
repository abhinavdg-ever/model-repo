"""The rotation LLM (2026-12-06, user; Imaging Pipeline Overview stage 2, case R1).

Asked inside the rotation stage, on its own call, because the turn is the input to OCR and cannot
wait for the LLM stage. Only an R1 page goes: Tesseract OSD and OpenCV disagree on the turn AND the
reading check is weak too (under ``english_words_below`` English words or under
``english_share_below`` English; ``flags.R1`` in llm_canon.json). The page image as it arrived (high
detail) and the two candidate turns are sent; the answer (0 / 90 / 180 / 270) is kept when the page reads at least as well at it (2026-12-08) -- no
cap, no review -- at its stated confidence (missing: ``confidence.missing_confidence``, 0.50).

Switch: LLM_ROTATION (under LLM_ENABLED). Not part of the LLM stage's LLM_BUDGET_PCT. The call's
tokens go to run_usage / page_usage (``llm_rotation_used``) and staging/llm_usage.csv.
"""
from __future__ import annotations

import base64
import io
import logging
from pathlib import Path
from typing import Any, Optional

from common import llm_flags

logger = logging.getLogger(__name__)

CODE = "R1"
MODULE = "rotation"
TURNS = (0, 90, 180, 270)


def is_r1(osd_turn: Optional[int], cv_turn: Optional[int], english_words: int, english_share: float) -> bool:
    """Both readers answered, they disagree, and the reading check is weak too."""
    if osd_turn is None or cv_turn is None or int(osd_turn) % 360 == int(cv_turn) % 360:
        return False
    words_below = int(llm_flags.threshold(CODE, "english_words_below", 20))
    share_below = float(llm_flags.threshold(CODE, "english_share_below", 0.40))
    return english_words < words_below or english_share < share_below


def ready() -> dict[str, Any]:
    """{enabled, ready, reason} for LLM_ROTATION."""
    from modules.llm_assist.stage import status

    return status(MODULE)


def image_part(path: Path) -> Optional[dict[str, Any]]:
    """The page as it arrived, at most ``image_side`` pixels a side, high detail."""
    side = int(llm_flags.canon().get("image_side") or 2048)
    try:
        from PIL import Image

        with Image.open(path) as img:
            img = img.convert("RGB")
            img.thumbnail((side, side))
            buffer = io.BytesIO()
            img.save(buffer, format="JPEG", quality=80)
    except Exception as exc:  # noqa: BLE001 - no image, no question
        logger.warning("rotation LLM: page image not read (%s)", type(exc).__name__)
        return None
    data = base64.b64encode(buffer.getvalue()).decode("ascii")
    return {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{data}", "detail": "high"}}


def messages(image: dict[str, Any], candidates: dict[str, Any]) -> list[dict[str, Any]]:
    from modules.llm_assist import prompts

    prompt = prompts.rotation()
    user = prompts.fill(prompt.get("user") or "", candidates)
    return [{"role": "system", "content": prompt.get("system") or ""},
            {"role": "user", "content": [{"type": "text", "text": user}, image]}]


def answer(found: Optional[dict[str, Any]]) -> Optional[dict[str, Any]]:
    """{rotation, confidence, reason} from the JSON, or None when the turn is not a quarter turn."""
    if not isinstance(found, dict):
        return None
    try:
        turn = int(found.get("rotation"))
    except (TypeError, ValueError):
        return None
    if turn not in TURNS:
        return None
    missing = float((llm_flags.canon().get("confidence") or {}).get("missing_confidence") or 0.5)
    try:
        stated = float(found.get("confidence"))
    except (TypeError, ValueError):
        stated = missing
    stated = missing if not 0.0 <= stated <= 1.0 else stated
    return {"rotation": turn, "confidence": round(stated, 4), "reason": str(found.get("reason") or "")[:200]}


def ask(path: Path, candidates: dict[str, Any], *, chart_id: Optional[int] = None,
        page_id: Optional[int] = None) -> dict[str, Any]:
    """One R1 page: {rotation, confidence, reason} or {error}. ``candidates``: the prompt's
    placeholders (tesseract_deg / _score, opencv_deg / _score, best_deg, english_words, english_pct)."""
    from modules.blank_junk.llm_judge import record_usage
    from modules.llm_assist.stage import call

    image = image_part(path)
    if image is None:
        return {"error": "page image not read"}
    got = call(messages(image, candidates), chart_id)
    if got.get("tokens") is not None:
        record_usage(chart_id, str(got.get("model") or ""), {}, page_id=page_id, modules=(MODULE,),
                     cases=(CODE,), tokens=got["tokens"])
    if "error" in got and not got.get("json"):
        return {"error": got["error"]}
    checked = answer(got.get("json"))
    return checked if checked is not None else {"error": "the answer was not a quarter turn"}
