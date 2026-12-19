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

2026-12-19 (user; LLM design stage 4): asked as scenario ``rot.turn`` (resources/canon/llm_scenarios.json, call group
1, packs CORE + UPRIGHT; ``modules/llm_assist/batch.py``: prompt version, strict answer, answer cache). Value layers
(user's choice): the LLM's turn still turns the image OCR reads, but Extracted and Final keep the algorithm's turn;
Final (LLM) takes the LLM's (``final_stage.stage_answers``).
"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Optional

from modules.llm_assist import caller

CODE = "R1"
SCENARIO = "rot.turn"
GROUP = 1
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
    """{rotation, confidence, reason} from the JSON (``degrees``; ``rotation`` read too), or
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
            "reason": str(found.get("reason") or "")[:200]}


def facts(candidates: dict[str, Any]) -> dict[str, Any]:
    """The rot.turn template's FACTS from the stage's candidates."""
    return {"t_deg": candidates.get("tesseract_deg", "no answer"), "t_conf": candidates.get("tesseract_conf", "none"),
            "o_deg": candidates.get("opencv_deg", "no answer"), "o_conf": candidates.get("opencv_conf", "none")}


def ask(path: Path, candidates: dict[str, Any], *, chart_id: Optional[int] = None,
        page_id: Optional[int] = None, chart_name: Optional[str] = None) -> dict[str, Any]:
    """One page: {rotation, confidence, reason, right, model, prompt_version, scenario} or {error}.
    ``candidates``: tesseract_deg / _conf, opencv_deg / _conf."""
    from modules.llm_assist import batch

    if path is None or not Path(path).is_file():
        return {"error": "page image not read"}
    item = batch.Item(page_id=int(page_id or 0), asked=[SCENARIO], facts={SCENARIO: facts(candidates)},
                      images={"this": Path(path)})
    got = (batch.ask_items(GROUP, [item], chart_id=chart_id, chart_name=chart_name).get(item.page_id) or {}).get(SCENARIO) or {}
    if "error" in got or not isinstance(got.get("json"), dict):
        return {"error": str(got.get("error") or "no answer"), "model": got.get("model"),
                "prompt_version": got.get("version")}
    checked = answer(got["json"])
    if checked is None:
        return {"error": "the answer was not a quarter turn"}
    right = got["json"].get("right")
    return {**checked, **({"right": right} if right else {}), "model": got.get("model"),
            "prompt_version": got.get("version"), "scenario": SCENARIO, **({"cached": True} if got.get("cached") else {})}
