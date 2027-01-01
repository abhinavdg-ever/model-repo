"""The rotation LLM, asked inside the rotation stage (2026-12-12, user; overhaul doc, stage 1).

Tesseract OSD and OpenCV each suggest a turn for every page. When EITHER suggests 90, 180 or 270
degrees, the page image and both suggestions go to the LLM (scenario ``rot.turn``, call group 1),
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
TURNS = (0, 90, 180, 270)
# The clockwise turn that brings the text's top to the top edge (the stored convention: text running bottom-to-top,
# its tops facing left, is 90).
TEXT_TOP = {"top": 0, "left": 90, "bottom": 180, "right": 270}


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
    """{rotation, confidence, reason} from the JSON (``text_top``; ``degrees`` / ``rotation`` read too), or
    None when the turn is not a quarter turn. The confidence is the LLM's own (missing: 0.50)."""
    if not isinstance(found, dict):
        return None
    # 2026-12-20 (user: "page looks 180 degrees and not 90"): the LLM names the edge the text's top faces (it read
    # degrees poorly, anchored on the checks' 270); the clockwise turn that brings that edge up is worked out here.
    top = str(found.get("text_top") or "").strip().lower()
    raw = TEXT_TOP.get(top) if top else found.get("degrees", found.get("rotation"))
    if isinstance(raw, str):
        raw = raw.strip().rstrip("°").split()[0] if raw.strip() else raw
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


def pre_turn(candidates: dict[str, Any]) -> int:
    """The turn the page is sent with: the stage's own turn, else the first quarter turn a detector suggested."""
    for key in ("stage_turn", "tesseract_deg", "opencv_deg"):
        try:
            turn = int(str(candidates.get(key)).split()[0]) % 360
        except (TypeError, ValueError, IndexError):
            continue
        if turn in (90, 180, 270):
            return turn
    return 0


def turned_copy(path: Path, turn: int, folder: Path) -> Path:
    """A copy of the page turned ``turn`` degrees clockwise (PNG)."""
    from PIL import Image, ImageOps

    with Image.open(path) as image:
        out = folder / f"{path.stem}_turned_{turn}.png"
        # The page as OpenCV reads it (EXIF orientation applied), so the turn is the algorithm's turn (2026-12-23).
        (ImageOps.exif_transpose(image) or image).rotate(-turn, expand=True).save(out)
    return out


def ask(path: Path, candidates: dict[str, Any], *, chart_id: Optional[int] = None,
        page_id: Optional[int] = None, chart_name: Optional[str] = None) -> dict[str, Any]:
    """One page: {rotation, confidence, reason, right, model, prompt_version, scenario} or {error}.
    ``candidates``: tesseract_deg / _conf, opencv_deg / _conf."""
    from modules.llm_assist import batch

    if path is None or not Path(path).is_file():
        return {"error": "page image not read"}
    # 2026-12-22 (user: "llm screwing up"): the LLM tells upright from upside down well but mixes up left and right
    # on sideways text. So the page is sent already turned by the algorithm's suggestion (pre_turn): "top" confirms
    # it, "bottom" means the opposite turn, left / right add their quarter turn.
    # 2027-01-01 (user: "send the image simple and ask for the amount of degree of turn"): the scan goes as it
    # arrived and the LLM gives the clockwise degrees; no pre-turned copy. The stage's reading check backs it.
    pre = 0
    import tempfile

    with tempfile.TemporaryDirectory(prefix="rot_llm_") as tmp:
        sent = Path(path)
        if pre:
            try:
                sent = turned_copy(Path(path), pre, Path(tmp))
            except Exception:  # noqa: BLE001 - an image PIL cannot turn goes as scanned
                pre = 0
        item = batch.Item(page_id=int(page_id or 0), asked=[SCENARIO], facts={SCENARIO: facts(candidates)},
                          images={"this": sent})
        got = (batch.ask_items(GROUP, [item], chart_id=chart_id, chart_name=chart_name).get(item.page_id) or {}).get(SCENARIO) or {}
    if "error" in got or not isinstance(got.get("json"), dict):
        return {"error": str(got.get("error") or "no answer"), "model": got.get("model"),
                "prompt_version": got.get("version"), **({"tokens": got["tokens"]} if got.get("tokens") else {})}
    checked = answer(got["json"])
    if checked is None:
        return {"error": "the answer was not a quarter turn"}
    final_turn = (int(checked["rotation"]) + pre) % 360
    # 2027-01-01 (user: "errors galore - rotation"): the reason describes the copy sent turned by the check, so an
    # "upside-down" reason sat beside a 0 degree answer. It now says which copy it read and the page's own turn.
    reason = checked.get("reason") or ""
    if pre:
        reason = f"Read on a copy turned {pre} deg by the check; the scan needs {final_turn} deg. {reason}".strip()
    checked = {**checked, "rotation": final_turn, "pre_turn": pre, "seen_turn": int(checked["rotation"]),
               "reason": reason}
    right = got["json"].get("right")
    return {**checked, **({"right": right} if right else {}), "model": got.get("model"),
            "prompt_version": got.get("version"), "scenario": SCENARIO,
            **({"tokens": got["tokens"]} if got.get("tokens") else {})}
