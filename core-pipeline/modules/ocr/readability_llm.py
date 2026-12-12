"""The readability LLM, asked inside the OCR stage (2026-12-12, user; overhaul doc stage 2).

After Doc Intel, readability is decided on the match across every engine (``readability.decide_v2``).

* Under 20% match: Sure No (R1), no LLM.
* 20-50% match (``flags.Q1.match_min`` / ``match_max`` in llm_canon.json): the LLM, at any gibberish rate.
* A broken edge -- the first or last line missing (the edge check, ``modules/ocr/edge_check.py``) or a
  weak cut at the page's side (``modules/ocr/edge_cut.py``) -- goes too, at any match rate.
* 50% and over, no broken edge: the rules only.

The page image is sent (no OCR text) with the match rate per engine, the gibberish rate and which edge is
missing. The answer's confidence is the LLM's, at most 0.90 (``confidence.after_llm_capped``). It is kept
as ``quality_detail.readability_llm`` (method llm); Final reads it in place of the rules' answer.
Switch: LLM_READABILITY (under LLM_ENABLED); no budget.
"""
from __future__ import annotations

from typing import Any, Optional

CODE = "Q1"
MODULE = "readability"
TASK = "readability"
PARTS = ("none", "top", "bottom", "left", "right", "most", "all")


def edge_note(profile: dict[str, Any], edges: Optional[dict[str, Any]]) -> Optional[str]:
    """Which edge is broken, in words, or None: the first / last line missing in one engine. A weak side
    cut no longer counts (2026-12-12, user: never a rule that sends every page)."""
    notes = [f"the {word} line is missing in one engine"
             for side, word in (("top", "first"), ("bottom", "last")) if (edges or {}).get(side) == "missing"]
    return "; ".join(notes) or None


def needs_llm(profile: dict[str, Any], decided: dict[str, Any], edges: Optional[dict[str, Any]] = None) -> Optional[dict[str, Any]]:
    """The page's case for the readability LLM, or None. Never a blank page (R0) or a page under the
    Sure No match line; no page text."""
    from common.llm_flags import flag, threshold

    if not decided or decided.get("rule") in (None, "R0"):
        return None
    match = profile.get("ocr_agreement")
    gibberish = profile.get("gibberish_rate")
    numbers = {"match": None if match is None else float(match),
               "gibberish": None if gibberish is None else float(gibberish),
               "tokens": int(profile.get("tokens") or 0), "rule": decided.get("rule")}
    lo, hi = float(threshold(CODE, "match_min", 0.20)), float(threshold(CODE, "match_max", 0.50))
    if match is not None and float(match) < lo:
        return None  # Sure No (R1): sure, never asked
    if match is not None and lo <= float(match) < hi:
        return flag(CODE, decided.get("confidence"), **numbers)
    # 2026-12-12 (user: "I dont want something that sends every page to LLM"): a broken edge sends the
    # page only when it also reads poorly -- match under edge_match_below (0.70); a well-read page with
    # one engine missing a header or footer line is not asked.
    note = edge_note(profile, edges)
    edge_below = float(threshold(CODE, "edge_match_below", 0.70))
    if note and decided.get("rule") != "E1" and match is not None and float(match) < edge_below:
        return flag(CODE, decided.get("confidence"), **numbers, edge=note)
    return None


def values(profile: dict[str, Any], edges: Optional[dict[str, Any]]) -> dict[str, Any]:
    """The prompt's FACTS: match rate (overall and per engine), gibberish rate, the edge note."""
    match = profile.get("ocr_agreement")
    rate = "unknown" if match is None else f"{round(float(match) * 100)}"
    pair = profile.get("agreement_pair")
    if pair:
        rate += f" (closest engines: {' / '.join(pair) if isinstance(pair, (list, tuple)) else pair})"
    if profile.get("best_engine"):
        rate += f"; best engine {profile['best_engine']}"
    gib = profile.get("gibberish_rate")
    return {"match_rate": rate, "gibberish_rate": "unknown" if gib is None else round(float(gib) * 100),
            "edge_note": edge_note(profile, edges) or "no missing line"}


def checked(found: Optional[dict[str, Any]]) -> Optional[dict[str, Any]]:
    """The stored answer {is_readable, cause, cut_at_edge, cut_matters, confidence, method, reason, review},
    or None when ``readable`` is not true / false."""
    from modules import confidence as conf

    if not isinstance(found, dict) or not isinstance(found.get("readable"), bool):
        return None
    part = str(found.get("unreadable_part") or "").strip().lower()
    part = part if part in PARTS else None
    cut, matters = found.get("cut_at_edge"), found.get("cut_matters")
    readable = found["readable"]
    cause = None if readable else (part if part not in (None, "none") else ("cut" if cut is True else None))
    return {"is_readable": readable, "cause": cause, "unreadable_part": part,
            "cut_at_edge": cut if isinstance(cut, bool) else None,
            "cut_matters": matters if isinstance(matters, bool) else None,
            "confidence": conf.after_llm_capped(found.get("confidence")), "method": "llm",
            "reason": str(found.get("reason") or "")[:200] or None,
            "review": (not readable) or matters is True}


def ask(chart_id: int, chart_name: str, page: dict[str, Any], profile: dict[str, Any],
        edges: Optional[dict[str, Any]]) -> dict[str, Any]:
    """One page's call (caller.ask's answer)."""
    from modules.llm_assist import caller

    image = caller.page_image(chart_name, page.get("page_name"))
    if image is None:
        return {"error": "page image not read"}
    return caller.ask(TASK, values(profile, edges), module=MODULE, images=[("this page", image)],
                      chart_id=chart_id, page_id=page["id"], codes=(CODE,))


def ready() -> bool:
    from modules.llm_assist.stage import status

    return bool(status(MODULE)["ready"])
