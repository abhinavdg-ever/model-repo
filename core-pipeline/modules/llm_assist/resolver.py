"""One resolver (2026-12-19, user; Desktop/f.md "One resolver"): answers from every scenario meet per field.

1. No answer: the layer's own value (Final's).
2. One answer: its scenario's merge (the caller's ``merge``).
3. Two scenarios on one field: the higher-priority trigger (lower check order) wins; a disagreement is flagged for
   review, never averaged.
4. A failed call (timeout, bad JSON) is kept apart: it never counts as the LLM agreeing, and the value stays.

Value layers (2026-12-19, user's flow): rotation, readability, blank / junk, member, DOS and signature answers go
to Final (LLM) only; page type's answer goes to Final too (continuity reads it); every field no LLM asked keeps
Extracted = Final = Final (LLM).
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Optional

from modules.llm_assist import scenarios as sc


@dataclass
class Resolved:
    value: Any
    scenario: Optional[str]
    answer: Optional[dict[str, Any]]
    conflict: bool = False
    failed: tuple[str, ...] = ()

    @property
    def answered(self) -> bool:
        return self.scenario is not None


def resolve(current: Any, answers: dict[str, dict[str, Any]], value_of: Callable[[str, dict[str, Any]], Any]) -> Resolved:
    """``answers``: scenario id -> its stored answer for one page; ``value_of(sid, json)``: the field's value that
    answer gives (None: the answer keeps the current value). Highest priority wins; others that disagree flag a
    conflict."""
    usable, failed = [], []
    for sid, answer in answers.items():
        if isinstance(answer.get("json"), dict) and "error" not in answer:
            usable.append(sid)
        else:
            failed.append(sid)
    if not usable:
        return Resolved(current, None, None, failed=tuple(failed))
    usable.sort(key=lambda s: int(sc.scenario(s).get("order") or 0))
    first = usable[0]
    value = value_of(first, answers[first]["json"])
    chosen = current if value is None else value
    others = {value_of(s, answers[s]["json"]) for s in usable[1:]}
    others.discard(None)
    conflict = bool(others - {chosen})
    return Resolved(chosen, first, answers[first], conflict=conflict, failed=tuple(failed))


def raised_confidence(stage: Optional[float], llm: Optional[float], *, raise_max: float = 0.25,
                      ceiling: float = 0.95) -> Optional[float]:
    """min(stage + raise, LLM, ceiling) -- the design's confidence after an LLM answer."""
    if llm is None:
        return stage
    base = float(stage) + raise_max if stage is not None else float(llm)
    return round(min(base, float(llm), ceiling), 4)


def detail(resolved: Resolved) -> Optional[dict[str, Any]]:
    """What ``llm_detail`` keeps for the field: scenario, model, prompt version, confidence, reason (no page text)."""
    if not resolved.answered:
        return {"failed": list(resolved.failed)} if resolved.failed else None
    found = resolved.answer.get("json") or {}
    out = {"scenario": resolved.scenario, "model": resolved.answer.get("model"),
           "prompt_version": resolved.answer.get("version"), "confidence": found.get("confidence"),
           "reason": str(found.get("reason") or "")[:200] or None}
    if resolved.conflict:
        out["conflict"] = True
    if resolved.failed:
        out["failed"] = list(resolved.failed)
    return out
