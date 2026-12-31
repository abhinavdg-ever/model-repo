"""Which pages a metric sends (2026-12-19, user; Desktop/f.md "Capping rules").

* One reason per page per metric: the first scenario in check order that opened on it; the page is not capped when any
  scenario that opened on it is always / uncapped (2026-12-31).
* Rotation, readability and blank / junk are not capped: every page that fires goes.
* Page type, member, signature (60%) and DOS (100%; 2026-12-20): at most ``budget_pct`` of the metric's eligible pages,
  rounded up (1 when any page qualifies). Always pages go first, whatever the budget, and count against it;
  Budget pages fill what is left, least sure first.
* A page more than ``spanish_share_full_budget`` (80%) Spanish: its metrics' budget is 100% -- it always goes.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Optional

from modules.llm_assist import scenarios as sc


@dataclass(frozen=True)
class Candidate:
    page_id: int
    scenario: str
    confidence: Optional[float] = None  # the value's confidence: least sure goes first

    @property
    def order(self) -> int:
        return int(sc.scenario(self.scenario).get("order") or 0)

    @property
    def cap(self) -> str:
        return str(sc.scenario(self.scenario).get("cap") or "budget")


def first_reasons(candidates: list[Candidate]) -> list[Candidate]:
    """Per page, the highest-priority scenario (lowest order) that opened on it."""
    best: dict[int, Candidate] = {}
    for c in candidates:
        if c.page_id not in best or c.order < best[c.page_id].order:
            best[c.page_id] = c
    return list(best.values())


def limit(eligible: int, pct: Optional[float]) -> Optional[int]:
    if pct is None:
        return None
    return max(1, math.ceil(eligible * float(pct) / 100)) if eligible else 0


def choose(metric: str, candidates: list[Candidate], eligible: int,
           spanish: Optional[dict[int, float]] = None) -> tuple[list[Candidate], list[tuple[Candidate, str]]]:
    """(sent, [(held, why)]) for one metric."""
    pct = sc.metric_settings(metric).get("budget_pct")
    full = float(sc.registry().get("spanish_share_full_budget") or 0.80)
    spanish = spanish or {}
    reasons = first_reasons(candidates)
    cap = limit(eligible, pct)
    if cap is None:
        return sorted(reasons, key=lambda c: c.page_id), []
    # 2026-12-31 (user: "mem edge cut should be above budget"): a page goes when ANY scenario that opened on it is
    # always / uncapped, even when a budget scenario of higher priority names it (mem.low_name before mem.edge_cut).
    always = {c.page_id for c in candidates if c.cap in ("always", "uncapped")}
    forced = [c for c in reasons if c.page_id in always or float(spanish.get(c.page_id) or 0) > full]
    rest = sorted((c for c in reasons if c not in forced),
                  key=lambda c: (c.confidence if c.confidence is not None else 0.5, c.order, c.page_id))
    room = max(0, cap - len(forced))
    sent = forced + rest[:room]
    held = [(c, f"budget: {pct:g}% of {eligible} eligible pages ({cap}) used") for c in rest[room:]]
    return sorted(sent, key=lambda c: c.page_id), held
