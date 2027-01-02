"""One confidence scale for every decided value (2026-10-25, user).

Every stage's confidence reads the same way, so a reviewer can trust the number
without knowing which module produced it:

    >= 0.80   good       take it
    0.50-0.80 passable   check when time allows
    <  0.50   review     flagged for manual review

A confidence is never a fixed constant. It is built in three steps:

1. **Base**: the model's probability for the value it decided (a probability over
   all its classes, so already normalised). Where no model exists, the rule's own
   strength times the ``no_model`` penalty.
2. **Backing keywords**: keywords / rules that point to the same value lift it
   (:func:`backed`); keywords that point elsewhere multiply it by
   ``keywords_disagree``.
3. **Penalties**: each reason for doubt multiplies it (:func:`score`) -- a fallback
   decided it, other pages conflict, a later pass overturned it, the page is
   handwritten or nearly empty, a dependency was missing.

Then an optional per-module calibration (fitted from labelled pages) and a clip to
[0, 1]. The numbers live in ``resources/canon/confidence_canon.json``.

**Final values (2026-11-14, user; docs/specials/CONFIDENCE_LOGIC.md section 12).** Every
Final metric now reads "how sure we are the value is correct", without keyword lift or
penalty multipliers:

- :func:`chosen` -- the deciding model's own probability for the value it chose;
- :func:`backup` -- a backup technique decided (rules / keywords only, NER, a neighbour's
  value, a default): ``backup_low`` (0.40);
- :func:`flipped` -- a rule or veto went against the model's top answer: ``flipped_low``
  (0.30);
- :func:`carried` -- a value carried from the document's anchor page: anchor x
  ``carried_factor`` (0.90);
- :func:`measured` -- a measured fact (no ink, no OCR text): 1.0;
- :func:`pass1_rule` -- a blank / junk pass-1 text-pattern rule: ``pass1_rule`` (0.95);
- :func:`duplicate_match` / :func:`duplicate_no` -- the duplicate Yes / Partial and No curves.

:func:`score`, :func:`backed` and the penalties stay for the values section 12.3 leaves as
they are (rotation, continuity, sequencing).
"""
from __future__ import annotations

import bisect
from typing import Any, Iterable, Optional

from modules.canon_store import CANON_DIR, CanonFile

GOOD, PASSABLE, REVIEW = "good", "passable", "review"

DEFAULTS: dict[str, Any] = {
    "bands": {"good": 0.8, "review": 0.5},
    "agree_lift": 0.5,
    "penalties": {
        "keywords_disagree": 0.7, "no_model": 0.85, "fallback": 0.6, "conflict": 0.8,
        "overturned": 0.7, "handwritten": 0.9, "thin_text": 0.85, "degraded": 0.6,
    },
    "thin_text_chars": 150,
    "calibration": {},
    # Section 12 (2026-11-14, user): the fixed values of the one rule.
    "backup_low": 0.4,
    "flipped_low": 0.3,
    "carried_factor": 0.9,
    "pass1_rule": 0.95,
    "measured": 1.0,
    # 2026-11-19 (user): a value the rules found and scored with no LightGBM score: a member
    # value found by searching the whole page (rules, GLiNER), or a key / value row only the
    # rules scored.
    "rules_find": 0.6,
    # 2026-11-22 (user): a value post-processing dropped (a clinic read as the provider, a DOB far
    # from the manifest's): 0.60, its own score if lower (was flipped_low, 0.30).
    "dropped_value": 0.6,
    # 2026-11-19 (user): no confidence anywhere, any field, is shown below this.
    "floor": 0.2,
    "duplicate": {
        "match_slope": 10.0, "floor": 0.3,
        "clear_below": 0.8, "good_until": 0.9, "good_slope": 2.0, "near_slope": 5.0,
    },
}

_CANON: CanonFile[dict[str, Any]] = CanonFile(CANON_DIR / "confidence_canon.json")


def settings() -> dict[str, Any]:
    """The canon's settings over the defaults."""
    try:
        found = _CANON.get()
    except FileNotFoundError:
        found = {}
    return {
        **DEFAULTS,
        **{k: v for k, v in found.items() if k in DEFAULTS},
        "bands": {**DEFAULTS["bands"], **(found.get("bands") or {})},
        "penalties": {**DEFAULTS["penalties"], **(found.get("penalties") or {})},
        "duplicate": {**DEFAULTS["duplicate"], **(found.get("duplicate") or {})},
    }


def settings_for(module: str, defaults: dict[str, Any]) -> dict[str, Any]:
    """A module's own block of the canon (``modules.<module>``) over ``defaults``."""
    try:
        found = (_CANON.get().get("modules") or {}).get(module) or {}
    except FileNotFoundError:
        found = {}
    return {**defaults, **found}


def penalty(name: str) -> float:
    """The multiplier for one reason for doubt (unknown names: 1.0)."""
    return float(settings()["penalties"].get(name, 1.0))


def backed(p: float, support: float) -> float:
    """``p`` lifted by keywords / rules backing the same value: support 1.0 (a strong
    title term, a firing rule) closes ``agree_lift`` of the gap to 1."""
    p, support = _clip(p), _clip(support)
    return p + (1.0 - p) * float(settings()["agree_lift"]) * support


def score(base: Optional[float], *reasons: str, module: str = "") -> Optional[float]:
    """``base`` times the penalty of every reason given (repeats count once), calibrated
    for ``module``, clipped to [0, 1] and rounded. None stays None."""
    if base is None:
        return None
    value = _clip(base)
    for reason in dict.fromkeys(r for r in reasons if r):
        value *= penalty(reason)
    return _out(calibrate(module, value))


def calibrate(module: str, value: float) -> float:
    """Piecewise-linear map from the canon's ``calibration[module]`` knots; identity
    when the module has none."""
    knots = sorted((float(a), float(b)) for a, b in (settings()["calibration"].get(module) or []))
    if len(knots) < 2:
        return value
    xs = [a for a, _ in knots]
    if value <= xs[0]:
        return knots[0][1]
    if value >= xs[-1]:
        return knots[-1][1]
    i = bisect.bisect_right(xs, value)
    (x0, y0), (x1, y1) = knots[i - 1], knots[i]
    return y0 + (y1 - y0) * (value - x0) / (x1 - x0) if x1 > x0 else y0


def under_bar(p: float, bar: float, *, module: str = "") -> Optional[float]:
    """A value the module decided although the model's probability ``p`` is under the
    module's own bar for being sure (a junk verdict for review below ``junk_at``):
    normalised so the bar itself reads just under the review line -- every such value is
    flagged, and a lower ``p`` reads lower."""
    line = float(settings()["bands"]["review"]) - 0.01
    return score(_clip(p) / max(1e-9, float(bar)) * line, module=module)


def absent(candidate_scores: Iterable[Optional[float]], *reasons: str, module: str = "") -> Optional[float]:
    """How sure "not found" is (2026-11-14, user, section 12.3): something was found and
    turned down: 1 - the best rejected candidate's model probability (a near miss at 0.7
    reads 0.3, flagged). No model scored anything: :func:`backup`. ``reasons`` are
    accepted for older callers and ignored (no penalties on Final values)."""
    scores = [_clip(s) for s in candidate_scores if s is not None]
    if scores:
        return chosen(1.0 - max(scores), module=module)
    return backup()


def page_reasons(text: Optional[str] = None, printed_or_handwritten: Optional[str] = None) -> tuple[str, ...]:
    """Doubt that comes from the page itself: handwritten, or nearly no text."""
    out = []
    if str(printed_or_handwritten or "").lower() in ("handwritten", "mixed"):
        out.append("handwritten")
    if text is not None and len(text.strip()) < int(settings()["thin_text_chars"]):
        out.append("thin_text")
    return tuple(out)


def chosen(p: Optional[float], *, module: str = "") -> Optional[float]:
    """The deciding model's own probability for the value it chose, as it is: no keyword
    lift, no penalties. Calibrated for ``module`` (identity until fitted), clipped and
    rounded. None stays None."""
    if p is None:
        return None
    try:
        value = float(p)
    except (TypeError, ValueError):
        return None
    return _out(calibrate(module, _clip(value)))


def backup() -> float:
    """A backup technique decided the value (rules only, keywords only, NER, a
    neighbour's value, a default): the fixed ``backup_low`` (0.40), always flagged."""
    return round(float(settings()["backup_low"]), 4)


def rules_find() -> float:
    """A value the rules found with no LightGBM score (2026-11-19, user): a key / value row only
    the rules scored, or a member value found by searching the whole page (rules, GLiNER):
    the fixed ``rules_find`` (0.60)."""
    return round(float(settings()["rules_find"]), 4)


def member_search(page_text: Optional[str], value: Any) -> float:
    """2026-12-30 (user): a member value found only by searching the page text: member_search_edge (0.50) on a line in
    the top or bottom 20% of the page's lines, member_search_middle (0.35) in between; rules_find when the page text or
    the value's line is unknown."""
    import re as _re

    lines = [ln for ln in str(page_text or "").splitlines() if ln.strip()]
    words = _re.findall(r"[a-z0-9]+", str(value or "").casefold())
    if not lines or not words:
        return whole_page()
    pattern = _re.compile(r"\W+".join(_re.escape(w) for w in words))
    at = next((i for i, ln in enumerate(lines) if pattern.search(_re.sub(r"[^a-z0-9]+", " ", ln.casefold()))), None)
    if at is None:
        return whole_page()
    share = at / max(1, len(lines) - 1)
    key = "member_search_edge" if share <= 0.20 or share >= 0.80 else "member_search_middle"
    return round(float(settings().get(key, 0.5 if key.endswith("edge") else 0.35)), 4)


def whole_page() -> float:
    """A member value found by searching the whole page: the same fixed value as any rules find."""
    return rules_find()


def kv_row(score: Optional[float], model: Optional[float]) -> Optional[float]:
    """A key / value row (2026-11-19, user): its rule score x the LightGBM model_score, both
    0-1, clipped. Model only, or a rule score of 0: the model's p; rule score only: ``rules_find``
    (0.60); neither: None."""
    if model is None:
        return None if score is None else rules_find()
    if score is None or float(score) <= 0:
        # 2026-11-19 (user): a rule score of 0 (DOS and the other KV fields) is no score: the
        # model's own p.
        return chosen(model, module="extraction")
    return _out(float(score) * float(model))


def member_not_found() -> float:
    """A member Name / DOB / ID not found on the page (2026-11-23, user): ``member_not_found``
    (0.90 since 2026-12-01, user; was 0.80), until the member calibration measures how often "not
    found" is right."""
    return round(float(settings().get("member_not_found", 0.9)), 4)


def not_found() -> float:
    """A value not found on the page -- DOS, encounter type (2026-12-01, user): ``not_found`` (0.90).
    Not the duplicate check nor the Provider Signature."""
    return round(float(settings().get("not_found", 0.9)), 4)


def dropped(value: Optional[float] = None) -> float:
    """A value post-processing dropped as wrong (a clinic read as the provider, a DOB far from
    the manifest's): ``dropped_value`` (0.60; 2026-11-22, user -- was flipped_low, 0.30), or the
    value's own score when that is lower."""
    cap = round(float(settings().get("dropped_value", 0.6)), 4)
    return cap if value is None else round(min(float(value), cap), 4)


def flipped() -> float:
    """The value goes against the model's top answer (a rule or a veto turned it round):
    the fixed ``flipped_low`` (0.30), under a backup value so it sorts first in review."""
    return round(float(settings()["flipped_low"]), 4)


FINAL_PAGE_TYPE = {"same_family_factor": 0.90, "replaced_cap": 0.85, "others_own_cap": 0.50, "floor": 0.30,
                   "missing_join": 0.90}


def final_page_type(*, own: Optional[float], anchor: Optional[float], placement: str,
                    join: Optional[float] = None) -> Optional[float]:
    """The Final page type's confidence (2026-12-06, user; canon ``modules.final_page_type``).
    ``placement``: 'anchor' (the page whose type the document took: its own), 'same_family'
    (min(anchor x 0.90, own)), 'mapped' (re-placed with a named sub-type: join x own, at most 0.85)
    or 'others' (re-placed into Others: join x min(own, 0.50)); re-placed pages at least 0.30."""
    cfg = settings_for("final_page_type", FINAL_PAGE_TYPE)
    if placement == "anchor":
        return None if own is None else round(float(own), 4)
    if placement == "same_family":
        carried_anchor = None if anchor is None else float(anchor) * float(cfg["same_family_factor"])
        found = [v for v in (carried_anchor, own) if v is not None]
        return round(min(found), 4) if found else None
    j = float(cfg["missing_join"]) if join is None else _clip(float(join))
    mine = float(anchor if own is None else own) if (own is not None or anchor is not None) else float(cfg["others_own_cap"])
    if placement == "others":
        value = j * min(mine, float(cfg["others_own_cap"]))
    else:
        value = min(float(cfg["replaced_cap"]), j * mine)
    return round(max(float(cfg["floor"]), value), 4)


def carried(anchor: Optional[float]) -> Optional[float]:
    """A value a page took from its document's anchor page (continuity): the anchor's
    confidence x ``carried_factor`` (0.90). None when the anchor has none."""
    if anchor is None:
        return None
    return _out(float(anchor) * float(settings()["carried_factor"]))


def measured() -> float:
    """A measured fact no model guesses (no ink, no OCR text): 1.0."""
    return round(float(settings()["measured"]), 4)


def pass1_rule() -> float:
    """A blank / junk pass-1 text-pattern rule (R2, the word "blank", a cover mark, R1E,
    a tiny page): the fixed ``pass1_rule`` (0.95). DistilBERT does not run in pass 1."""
    return round(float(settings()["pass1_rule"]), 4)


def duplicate_match(similarity: Optional[float]) -> Optional[float]:
    """Confidence in a duplicate Yes / Partial from its match score s to the original:
    ``max(floor, 1 - match_slope x (1 - s))``: 1.0 -> 1.0, 0.98 -> 0.80, 0.95 -> 0.50,
    floor 0.30 (section 12.2.1)."""
    if similarity is None:
        return None
    d = settings()["duplicate"]
    s = _clip(float(similarity))
    return round(max(float(d["floor"]), 1.0 - float(d["match_slope"]) * (1.0 - s)), 4)


def duplicate_no(similarity: Optional[float]) -> float:
    """Confidence in duplicate No from the best match score s to any compared page
    (section 12.2.1): under ``clear_below`` (0.80) 1.0; up to ``good_until`` (0.90)
    1.0 - 2 x (s - 0.80); above, 0.80 - 5 x (s - 0.90), never under the floor (0.30).
    Nothing compared (None): 1.0."""
    if similarity is None:
        return 1.0
    d = settings()["duplicate"]
    s = _clip(float(similarity))
    clear, good = float(d["clear_below"]), float(d["good_until"])
    if s < clear:
        return 1.0
    top = 1.0 - float(d["good_slope"]) * (good - clear)
    if s <= good:
        return round(1.0 - float(d["good_slope"]) * (s - clear), 4)
    return round(max(float(d["floor"]), top - float(d["near_slope"]) * (s - good)), 4)


def band(value: Optional[float]) -> Optional[str]:
    """good / passable / review, or None for no value."""
    if value is None:
        return None
    b = settings()["bands"]
    return GOOD if value >= float(b["good"]) else PASSABLE if value >= float(b["review"]) else REVIEW


def needs_review(value: Optional[float]) -> bool:
    """True below the review band. A missing confidence is not a flag by itself."""
    return band(value) == REVIEW


def level(value: Optional[float]) -> Optional[str]:
    """The band as the stored ``confidence_level`` words: high / medium / low."""
    return {GOOD: "high", PASSABLE: "medium", REVIEW: "low"}.get(band(value) or "")


def mean(values: Iterable[Optional[float]]) -> Optional[float]:
    """The mean of the values given (None ignored), rounded; None when there are none."""
    found = [float(v) for v in values if v is not None]
    return round(sum(found) / len(found), 4) if found else None


def weakest(values: Iterable[Optional[float]]) -> Optional[float]:
    """The lowest of the values given (None ignored); None when there are none."""
    found = [float(v) for v in values if v is not None]
    return min(found) if found else None


def floor() -> float:
    """The lowest confidence any field shows (2026-11-19, user; 0.30 since 2026-12-04)."""
    return float(settings().get("floor", 0.3))


# 2026-12-13 (user: "drop by 30pp ... Same drop confidence for pages whose tags are removed"): what a
# Final rule that turns a value round (codability) or removes it (a provider signature) takes off the
# value's own confidence.
RULE_DROP = 0.30
# 2026-12-13 (user: "In case of multiple names extracted - Make it lower of them - 10pp.. same with dob"):
# a member name / DOB with another person's name / another DOB beside it reads the lowest of their
# confidences, less 10 points (member.stage.member_field_raw).
MULTIPLE_DROP = 0.10


def rule_drop(value: Optional[float], fallback: Optional[float] = None) -> Optional[float]:
    """``value`` less RULE_DROP (30 points), never under the floor; ``fallback`` when there is none."""
    if value is None:
        return fallback
    return at_least_floor(round(float(value) - RULE_DROP, 4))

def at_least_floor(value: Optional[float]) -> Optional[float]:
    """``value`` raised to ``floor()`` (None stays None), rounded."""
    return None if value is None else round(max(floor(), min(1.0, float(value))), 4)


# 2027-01-02 (user: "Handwritten pages - confidence can never be above 90% for any metric"; "penalize by 10pp"): every
# confidence of a handwritten page (over 25% handwriting: printed_or_handwritten "Handwritten") is 10 points lower.
HANDWRITTEN_PENALTY = 0.10


def is_handwritten_page(row: Any) -> bool:
    kind = str((row or {}).get("printed_or_handwritten") or "").strip().lower()
    return kind == "handwritten"


def handwritten_penalised(value: Any) -> Any:
    """``value`` less HANDWRITTEN_PENALTY, never under the floor (a non-number is returned as is)."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return value
    return at_least_floor(float(value) - HANDWRITTEN_PENALTY)


def penalise_handwritten(row: dict[str, Any], keys: Optional[Iterable[str]] = None) -> None:
    """A handwritten page's Final row: every ``confidences`` value (or only ``keys``) and its provider / readability
    confidences, less HANDWRITTEN_PENALTY, in place."""
    if not is_handwritten_page(row):
        return
    found = row.get("confidences")
    if isinstance(found, dict):
        row["confidences"] = {k: handwritten_penalised(v) if keys is None or k in keys else v for k, v in found.items()}
    if keys is None:
        for column in ("provider_confidence", "readability_confidence"):
            if row.get(column) is not None:
                row[column] = handwritten_penalised(float(row[column]))


def _out(value: float) -> float:
    """A confidence as given out: within [floor, 1], rounded."""
    return round(max(floor(), _clip(value)), 4)


def _clip(value: float) -> float:
    return max(0.0, min(1.0, float(value)))


# --- after an LLM check (2026-12-12, user; overhaul doc "Confidence and LLM rules") ------------------
# Every LLM-checked value takes the lower of its original confidence + raise_max (0.25 since 2026-12-14) and the LLM's.
# Rotation, readability and blank / junk use a high_ceiling (0.90) cut instead. The numbers are
# llm_canon.json confidence.raise_max / high_ceiling / missing_confidence.


def _llm_number(name: str, default: float) -> float:
    try:
        from common import llm_flags

        value = (llm_flags.canon().get("confidence") or {}).get(name)
        return default if value is None else float(value)
    except Exception:  # noqa: BLE001 - a missing canon reads the defaults
        return default


def llm_stated(value: Any) -> float:
    """The LLM's own confidence in [0, 1]; missing or unreadable -> missing_confidence (0.50)."""
    try:
        n = float(value) if value not in (None, "") and not isinstance(value, bool) else None
    except (TypeError, ValueError):
        n = None
    return _llm_number("missing_confidence", 0.5) if n is None else _clip(n)


def after_llm(original: Optional[float], llm: Any) -> float:
    """min(original + raise_max (0.25), LLM, high_ceiling (0.90)); no original counts as 0."""
    stated = llm_stated(llm)
    # 2026-12-14 (user: "the final confidence I thought was extracted + 25 at max"): no original (Extracted Not
    # Found) reads as 0, so the LLM's value is at most raise_max.
    # 2026-12-14 (user: "Extracted + 25; LLM and 90% - min"): never over high_ceiling.
    base = 0.0 if original is None else _clip(float(original))
    return _out(min(base + _llm_number("raise_max", 0.25), stated, _llm_number("high_ceiling", 0.90)))


def after_llm_capped(llm: Any) -> float:
    """Readability and blank / junk: the LLM's, at most high_ceiling (0.90)."""
    return round(min(llm_stated(llm), _llm_number("high_ceiling", 0.90)), 4)


def rotation_after_llm(tesseract: Optional[float], opencv: Optional[float], llm: Any) -> float:
    """min(lower of the two algorithms + raise_max, LLM, high_ceiling)."""
    algo = weakest([tesseract, opencv])
    values = [llm_stated(llm), _llm_number("high_ceiling", 0.90)]
    if algo is not None:
        values.append(_clip(algo) + _llm_number("raise_max", 0.20))
    return round(min(values), 4)


def highest_less(values: list[Optional[float]], drop: float = MULTIPLE_DROP) -> Optional[float]:
    """The highest of ``values`` (None skipped) less ``drop``, never under the floor; None when none (2026-12-25,
    user: a second name makes the name's confidence the highest of theirs less 10 points)."""
    known = [float(v) for v in values if v is not None]
    return at_least_floor(round(max(known) - drop, 4)) if known else None


def lowest_less(values: list[Optional[float]], drop: float = MULTIPLE_DROP) -> Optional[float]:
    """The lowest of ``values`` (None skipped) less ``drop``, never under the floor; None when none."""
    known = [float(v) for v in values if v is not None]
    return at_least_floor(round(min(known) - drop, 4)) if known else None
