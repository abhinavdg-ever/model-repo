"""Encounter type, one per document, decided in continuity (2026-12-06, user; Overview stage 10).

The page-type stage stores each page's encounter-model answer (``axes.encounter_model``: its top class,
probability and every class's probability). Continuity gives each document one setting from them,
stamped on every page of the document:

1. Only Progress Note and Discharge Summary documents get a setting (canon ``families``); every other
   document is Not Applicable. (Not Available -- a Progress Note / Discharge Summary with no setting and
   no family default -- cannot happen while both families have a default.) Blank / junk pages belong
   to no document; a duplicate takes its original's value in Final.
2. A discharge-related page (its page type, sub-type or family names discharge / depart) makes the
   document Inpatient.
3. Otherwise the first page's model answer, when it is a setting at probability 0.60+.
4. Otherwise the pages vote with their model probabilities (a page counts when its top class is a
   setting at 0.50+), the first page counting double; in a Progress Note only the Note pages vote.
   Confidence: the winner's share of the counted weight x the mean probability of the pages behind it.
5. No confident answer: the family default (Progress Note: Outpatient F2F) at 0.40.

Thresholds: ``resources/canon/encounter_canon.json``. Pure functions; no database, no model.
"""
from __future__ import annotations

from typing import Any, Optional, Sequence

from modules.canon_store import CANON_DIR, CanonFile

_CANON: CanonFile[dict[str, Any]] = CanonFile(CANON_DIR / "encounter_canon.json")

NOT_APPLICABLE = "not_applicable"
DEFAULTS: dict[str, Any] = {
    "families": ["Progress Note", "Discharge Summary"],
    "family_defaults": {"Progress Note": "outpatient_f2f", "Discharge Summary": "inpatient"},
    "classes": {"Inpatient": "inpatient", "Outpatient (F2F)": "outpatient_f2f",
                "Outpatient (Evisit)": "outpatient_tele", "Outpatient (Home Visit)": "home"},
    "discharge_words": ["discharge", "depart"],
    "first_page_min": 0.60,
    "page_min": 0.50,
    "first_page_weight": 2,
    "default_confidence": 0.40,
    "discharge_confidence": 0.40,
    "not_applicable_confidence": 0.90,
}


def canon() -> dict[str, Any]:
    try:
        found = _CANON.get() or {}
    except FileNotFoundError:
        found = {}
    return {**DEFAULTS, **{k: v for k, v in found.items() if k in DEFAULTS}}


def model_answer(axes: dict[str, Any]) -> Optional[dict[str, Any]]:
    """The page's stored encounter-model answer {class, p, probs}, else None."""
    found = (axes or {}).get("encounter_model")
    return found if isinstance(found, dict) and found.get("class") else None


def setting_of(answer: Optional[dict[str, Any]], cfg: dict[str, Any]) -> tuple[Optional[str], float]:
    """(the setting the model's top class names, its probability); (None, p) for Not Available /
    No evidence on page."""
    if not answer:
        return None, 0.0
    return cfg["classes"].get(str(answer.get("class"))), float(answer.get("p") or 0.0)


def _discharge(names: Sequence[str], cfg: dict[str, Any]) -> bool:
    words = [w.casefold() for w in cfg["discharge_words"]]
    return any(w in str(n).casefold() for n in names or () for w in words)


def decide(pages: list[dict[str, Any]], family: Optional[str], cfg: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    """One document's encounter. ``pages`` in page order, each {page_id, names, model (the stored
    answer), votes (False for a Progress Note's Additional page)}. Returns {encounter_type,
    confidence, decided_by, reason, contenders}."""
    cfg = cfg or canon()
    if not pages:
        return {"encounter_type": NOT_APPLICABLE, "confidence": cfg["not_applicable_confidence"],
                "decided_by": "not_applicable", "reason": "no pages", "contenders": []}
    if family not in cfg["families"]:
        return {"encounter_type": NOT_APPLICABLE, "confidence": cfg["not_applicable_confidence"],
                "decided_by": "not_applicable", "reason": f"document family {family or 'unknown'}", "contenders": []}
    discharge = next((p for p in pages if _discharge(p.get("names") or (), cfg)), None)
    if discharge is not None:
        return {"encounter_type": "inpatient", "confidence": cfg["discharge_confidence"], "decided_by": "discharge_page",
                "reason": f"discharge-related page {discharge.get('page_number') or discharge['page_id']}", "contenders": []}
    first_setting, first_p = setting_of(pages[0].get("model"), cfg)
    if first_setting and first_p >= float(cfg["first_page_min"]):
        return {"encounter_type": first_setting, "confidence": round(first_p, 4), "decided_by": "first_page",
                "reason": f"first page model {first_p:.2f}", "contenders": []}
    weight: dict[str, float] = {}
    behind: dict[str, list[float]] = {}
    counted = 0.0
    for i, page in enumerate(pages):
        if page.get("votes") is False:
            continue
        setting, p = setting_of(page.get("model"), cfg)
        if not setting or p < float(cfg["page_min"]):
            continue
        w = float(cfg["first_page_weight"]) if i == 0 else 1.0
        weight[setting] = weight.get(setting, 0.0) + w * p
        behind.setdefault(setting, []).append(p)
        counted += w * p
    if weight:
        winner = max(weight, key=lambda s: (weight[s], s == first_setting))
        mean_p = sum(behind[winner]) / len(behind[winner])
        confidence = round((weight[winner] / counted) * mean_p, 4)
        contenders = sorted(weight, key=lambda s: -weight[s])
        return {"encounter_type": winner, "confidence": confidence, "decided_by": "vote",
                "reason": f"{len(behind[winner])} page(s) voted", "contenders": contenders}
    default = cfg["family_defaults"].get(family or "")
    if default:
        return {"encounter_type": default, "confidence": cfg["default_confidence"], "decided_by": "default",
                "reason": f"no confident model answer; {family} default", "contenders": []}
    # Not Available: no setting and no default (unreachable while both families have one).
    return {"encounter_type": NOT_APPLICABLE, "confidence": cfg["not_applicable_confidence"],
            "decided_by": "not_available", "reason": "no setting and no family default", "contenders": []}
