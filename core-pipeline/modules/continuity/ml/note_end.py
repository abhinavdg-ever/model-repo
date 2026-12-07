"""Main / Additional by the main sign: the note-end model (2026-12-07, user: "I also need the model for
deciding Main and Additional basis the main sign. Both rule based and ML").

``pn_sections`` finds a Progress Note's note-end page (the page the provider signs the note on) by
rules; every page after it is Additional. This module adds a LightGBM model that scores each page of
the document: P(this page is the note end). The document's note end is then decided the hybrid way
(``decide``), the same shape as continuity's: the rules give their pick and its tier, the model its
scores, and the trained ``settings.json`` says which wins (``policy``):

* ``rules_tier1_else_model`` -- the rules' pick when it is a tier-1 reason (a provider signature at
  the end of the text with Assessment / Plan seen), otherwise the model's best page;
* ``model``                  -- the model's best page;
* ``rules``                  -- the rules alone (a policy, or no model on disk).

The features come from the page text and page type only (``features``), so training
(``note_end_data``) and the pipeline read a page the same way. Never logs page text.

Trained files (``NOTE_END_MODEL_DIR``, default ``models/continuity/note_end_model``): model.txt,
settings.json (features, policy, scores), run_card.json. Written by
training/continuity/note-end-model/train.py.
"""
from __future__ import annotations

import json
import logging
import math
import re
import threading
from importlib.util import find_spec
from pathlib import Path
from typing import Any, Optional, Sequence

logger = logging.getLogger(__name__)

FILES = ("model.txt", "settings.json")
TIER1 = ("signature_after_plan", "signature_before_section_after_plan")

# Page types that are attachments when printed inside a note (results, lists, orders, letters ...).
ATTACH_L1 = {"Lab Report", "Medication Record", "Order and Requisition", "Problem List", "Immunization",
             "Patient Communication", "Provider Letter", "Consent and Authorization", "Administrative",
             "Clinical Summary", "Demographics", "Forms and Questionnaires"}
ATTACH_L2 = {"Visit Diagnosis", "Medication List", "Problem List", "Lab and Imaging Results", "Procedure List",
             "Patient Instructions", "Questionnaire", "Discharge Medication", "Discharge Instruction"}
_ADDL = re.compile(
    r"^\s*(?:additional\s+(?:documentation|orders)|visit\s+diagnos[ie]s|orders?\s+(?:placed|performed)|"
    r"medication\s+changes|care\s+timeline|completed\s+action\s+list|administered\s+medications|"
    r"immunizations?\s+given|linked\s+episodes|encounter\s+info|office\s+visit\s+on\b|"
    r"(?:ed\s+to\s+hosp|admission)[\w\s-]*\(discharged\)|attribution\s+key|anesthesia\s+event\s+on\b)",
    re.IGNORECASE)
_PAGE_OF = re.compile(r"\bpage\s*(\d{1,3})\s*(?:of|/)\s*(\d{1,3})\b", re.IGNORECASE)

FEATURES = (
    "pos", "n_pages", "rel_pos", "is_first", "is_last",
    "sig_end_tail", "sig_last_in_tail", "sig_before_section", "sig_embedded", "sig_header", "n_sig_lines",
    "last_sig_frac", "plan_here", "plan_seen", "other_signer_only", "n_of_n", "printed_has",
    "addl_after_sig", "addl_any", "next_exists", "next_opens_section", "next_opens_addendum", "next_sig_header",
    "next_is_attach", "next_plan", "prev_sig_end_tail", "signed_before", "is_attach", "words_log",
    "tail_words_after_sig", "rule_tier", "rule_pick",
)


def _kinds(text: str) -> dict[str, Any]:
    from modules.continuity.ml.clues import signature_kinds

    try:
        return signature_kinds(text or "")
    except Exception:  # noqa: BLE001 - a missing canon must not stop continuity
        return {}


def _sig_lines(text: str) -> list[int]:
    from modules.continuity.ml import clues

    try:
        ls = clues.lines(text or "")
        return [i for i, line in enumerate(ls) if clues._is_signature(line)]  # noqa: SLF001 - same family
    except Exception:  # noqa: BLE001
        return []


def _lines(text: str) -> list[str]:
    return [line for line in (text or "").splitlines() if line.strip()]


def _attach(l1: str, l2: str) -> int:
    return int((l1 or "") in ATTACH_L1 or (l2 or "") in ATTACH_L2)


def _tier(reasons: Sequence[str]) -> int:
    if any(r in TIER1 for r in reasons):
        return 3
    if any(r in ("signature", "signature_before_section") for r in reasons):
        return 2
    return 1 if reasons else 0


def features(pages: Sequence[Any]) -> list[dict[str, float]]:
    """One feature row per page of ONE note document, in order. A page needs ``text``; ``page_type``
    (L1) and ``page_subtype`` (L2) when known. Rule clues use pn_sections' own reading."""
    from modules.continuity import pn_sections

    n = len(pages)
    texts = [getattr(p, "text", "") or "" for p in pages]
    kinds = [_kinds(t) for t in texts]
    plans = [int(pn_sections.has_plan(p)) for p in pages]
    rule_k, _ = pn_sections.note_end(pages) if n else (None, "")
    rows: list[dict[str, float]] = []
    plan_seen = signed_before = 0
    for k, page in enumerate(pages):
        t, kd = texts[k], kinds[k]
        ls = _lines(t)
        sig = _sig_lines(t)
        last_sig = sig[-1] if sig else None
        after = ls[last_sig + 1:] if last_sig is not None else []
        printed = _PAGE_OF.findall(t)
        nxt = pages[k + 1] if k + 1 < n else None
        nk = kinds[k + 1] if nxt is not None else {}
        plan_seen = max(plan_seen, plans[k])
        reasons = pn_sections.page_signals(page, nxt, bool(plan_seen))
        l1, l2 = getattr(page, "page_type", "") or "", getattr(page, "page_subtype", "") or ""
        rows.append({
            "pos": k + 1, "n_pages": n, "rel_pos": (k + 1) / n, "is_first": int(k == 0), "is_last": int(k == n - 1),
            "sig_end_tail": int(bool(kd.get("sig_end_tail"))), "sig_last_in_tail": int(bool(kd.get("sig_last_in_tail"))),
            "sig_before_section": int(bool(kd.get("sig_before_section"))), "sig_embedded": float(kd.get("sig_embedded") or 0),
            "sig_header": int(bool(kd.get("sig_header"))), "n_sig_lines": len(sig),
            "last_sig_frac": (last_sig + 1) / max(1, len(ls)) if last_sig is not None else -1.0,
            "plan_here": plans[k], "plan_seen": plan_seen, "other_signer_only": int(pn_sections.other_signer_only(t)),
            "n_of_n": int(any(a == b for a, b in printed)), "printed_has": int(bool(printed)),
            "addl_after_sig": int(any(_ADDL.search(x) for x in after)), "addl_any": int(any(_ADDL.search(x) for x in ls)),
            "next_exists": int(nxt is not None),
            "next_opens_section": int(bool(nk.get("opens_section"))), "next_opens_addendum": int(bool(nk.get("opens_addendum"))),
            "next_sig_header": int(bool(nk.get("sig_header"))),
            "next_is_attach": _attach(getattr(nxt, "page_type", ""), getattr(nxt, "page_subtype", "")) if nxt is not None else -1,
            "next_plan": plans[k + 1] if nxt is not None else -1,
            "prev_sig_end_tail": int(bool(kinds[k - 1].get("sig_end_tail"))) if k else -1,
            "signed_before": signed_before, "is_attach": _attach(l1, l2),
            "words_log": math.log1p(len(t.split())), "tail_words_after_sig": float(sum(len(x.split()) for x in after)),
            "rule_tier": _tier(reasons), "rule_pick": int(k == rule_k),
        })
        signed_before = max(signed_before, int(bool(kd.get("sig_end_tail"))))
    return rows


# --- the trained model ----------------------------------------------------------------------------

_lock = threading.Lock()
_loaded: Optional[dict[str, Any]] = None
_failed: Optional[str] = None


def model_dir() -> Path:
    from common.config import NOTE_END_MODEL_DIR

    return Path(NOTE_END_MODEL_DIR)


def _load() -> Optional[dict[str, Any]]:
    global _loaded, _failed
    if _loaded is not None or _failed is not None:
        return _loaded
    with _lock:
        if _loaded is not None or _failed is not None:
            return _loaded
        folder = model_dir()
        missing = [f for f in FILES if not (folder / f).is_file()]
        if missing:
            _failed = f"no note-end model at {folder} (missing {', '.join(missing)})"
            return None
        if not find_spec("lightgbm"):
            _failed = "lightgbm not installed"
            return None
        import lightgbm as lgb

        try:
            booster = lgb.Booster(model_file=str(folder / "model.txt"))
            settings = json.loads((folder / "settings.json").read_text(encoding="utf-8"))
        except Exception as exc:  # noqa: BLE001 - a bad model must not sink the chart
            _failed = f"note-end model at {folder} failed to load: {str(exc).splitlines()[0][:200]}"
            logger.error("Note-end model: %s", _failed)
            return None
        _loaded = {"booster": booster, "settings": settings}
        return _loaded


def status() -> dict[str, Any]:
    loaded = _load()
    if loaded is None:
        return {"ready": False, "reason": _failed, "path": str(model_dir())}
    s = loaded["settings"]
    return {"ready": True, "path": str(model_dir()), "policy": s.get("policy"), "features": len(s["features"])}


def scores(pages: Sequence[Any]) -> Optional[list[float]]:
    """P(note end) per page, or None without a model."""
    loaded = _load()
    if loaded is None or not pages:
        return None
    feats = features(pages)
    names = loaded["settings"]["features"]
    matrix = [[float(row.get(f, math.nan)) for f in names] for row in feats]
    return [float(p) for p in loaded["booster"].predict(matrix)]


def decide(pages: Sequence[Any], rule_index: int, rule_reason: str) -> tuple[int, str, Optional[float]]:
    """(note-end index, how it was decided, the model's probability for that page). ``how``: the rules'
    reason when the rules decide or the model picks the same page (an unsigned note stays flagged),
    ``model`` when the model moves the note end."""
    probs = scores(pages)
    if probs is None:
        return rule_index, rule_reason, None
    policy = _loaded["settings"].get("policy", "rules_tier1_else_model") if _loaded else "rules"
    best = max(range(len(probs)), key=lambda i: probs[i])
    if policy == "rules" or (policy == "rules_tier1_else_model" and rule_reason in TIER1):
        return rule_index, rule_reason, probs[rule_index]
    if best == rule_index:
        return rule_index, rule_reason, probs[rule_index]
    return best, "model", probs[best]
