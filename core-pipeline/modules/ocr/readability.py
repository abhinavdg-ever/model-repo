"""Readability (2026-11-28, user; was Visibility): ``is_readable`` Yes / No per page, by the
readability bands on the page's profile (``profile`` / ``decide_v2``; 2026-12-06, user, Overview
stage 5: Sure No / Q1 for the LLM / Yes, replacing R1-R6; thresholds in
resources/canon/readability_canon.json ``bands``). The gibberish rate that decides is
modules/ocr/gibberish.py's on the best engine; ``gibberish`` below is Tesseract's older measure,
kept for the routing record and the reason text only.

Gibberish (2026-11-28, user: both tests combined). Tesseract's tokens, numbers / dates /
punctuation left out, are scored twice:

* ``dictionary_share``: tokens in the English word list (pyspellchecker, offline) or in our
  own canon vocabulary (every word in ``resources/canon/*.json``: page keywords, section
  headers, credentials, lab and medication terms ...);
* ``shape_share``: tokens shaped like a word (letters only, a vowel, normal casing).

The page is gibberish when the average of the two is under GIBBERISH_BELOW (50%). Under
MIN_TOKENS tokens nothing is judged (None). Without pyspellchecker the canon words alone are
the dictionary.
"""
from __future__ import annotations

import json
import re
from functools import lru_cache
from typing import Any, Optional

GIBBERISH_BELOW = 0.5
MIN_TOKENS = 20
_TOKEN = re.compile(r"[A-Za-z][A-Za-z'\-]*")


def _tokens(text: str) -> list[str]:
    out = []
    for raw in (text or "").split():
        token = raw.strip(".,;:!?()[]{}'\"|_*#")
        if not token or re.fullmatch(r"[\d/\-.:#$%,+]+", token):
            continue
        out.append(token)
    return out


def _shaped(token: str) -> bool:
    # 2026-12-20 (user: Spanish page read Not readable): accented Latin letters (síntomas, próstata) are word letters.
    return bool(re.fullmatch(r"[A-Za-zÀ-ÖØ-öø-ÿ][a-zß-öø-ÿ]+|[A-ZÀ-ÖØ-Þ]{2,}", token)
                and re.search(r"[aeiouyAEIOUYáéíóúÁÉÍÓÚ]", token))


@lru_cache(maxsize=1)
def _canon_words() -> frozenset[str]:
    from modules.canon_store import CANON_DIR

    words: set[str] = set()

    def walk(value: Any) -> None:
        if isinstance(value, str):
            words.update(w.lower() for w in _TOKEN.findall(value) if len(w) > 1)
        elif isinstance(value, dict):
            for key, item in value.items():
                walk(key)
                walk(item)
        elif isinstance(value, list):
            for item in value:
                walk(item)

    for path in sorted(CANON_DIR.glob("*.json")):
        try:
            walk(json.loads(path.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            continue
    return frozenset(words)


@lru_cache(maxsize=1)
def _english() -> Any:
    try:
        from spellchecker import SpellChecker

        return SpellChecker(language="en").word_frequency
    except Exception:  # noqa: BLE001 -- the canon words alone then
        return None


@lru_cache(maxsize=1)
def _spanish() -> Any:
    """2026-12-20 (user: "Why this readability = No"): a Spanish page (an IPSS questionnaire) read as gibberish
    against English alone -- R4 Sure No. A Spanish word counts as known too."""
    try:
        from spellchecker import SpellChecker

        return SpellChecker(language="es").word_frequency
    except Exception:  # noqa: BLE001
        return None


def _known(token: str) -> bool:
    word = token.lower().strip("'-")
    if not word:
        return False
    if word in _canon_words():
        return True
    english = _english()
    if english is not None and word in english:
        return True
    spanish = _spanish()
    if spanish is not None and word in spanish:
        return True
    # Hyphenated words: every part known.
    parts = [p for p in word.split("-") if p]
    return len(parts) > 1 and all(_known(p) for p in parts)


def gibberish(text: Optional[str]) -> dict[str, Any]:
    """{"tokens", "dictionary_share", "shape_share", "score", "gibberish"}; shares and the verdict
    are None under MIN_TOKENS tokens."""
    tokens = _tokens(text or "")
    out: dict[str, Any] = {"tokens": len(tokens), "dictionary_share": None, "shape_share": None,
                           "score": None, "gibberish": None}
    if len(tokens) < MIN_TOKENS:
        return out
    dictionary = sum(1 for t in tokens if _known(t)) / len(tokens)
    shape = sum(1 for t in tokens if _shaped(t)) / len(tokens)
    score = (dictionary + shape) / 2
    out.update(dictionary_share=round(dictionary, 4), shape_share=round(shape, 4), score=round(score, 4),
               gibberish=score < GIBBERISH_BELOW)
    return out


# --------------------------------------------------------------------------- rules R0-R6

def _canon() -> dict[str, Any]:
    from modules.canon_store import CANON_DIR, CanonFile

    global _CANON_FILE
    if _CANON_FILE is None:
        _CANON_FILE = CanonFile(CANON_DIR / "readability_canon.json")
    try:
        return _CANON_FILE.get() or {}
    except Exception:  # noqa: BLE001 - the defaults below then
        return {}


_CANON_FILE = None


def azure_word_confidence(raw: Any) -> Optional[float]:
    """Mean Azure word confidence from a stored Final OCR 2 row (pagesMeta[].words[].confidence)."""
    if not raw:
        return None
    try:
        doc = json.loads(raw) if isinstance(raw, str) else raw
    except (TypeError, ValueError):
        return None
    values = [float(w["confidence"]) for page in (doc or {}).get("pagesMeta") or [] if isinstance(page, dict)
              for w in page.get("words") or [] if isinstance(w, dict) and isinstance(w.get("confidence"), (int, float))]
    return round(sum(values) / len(values), 4) if values else None


def image_measures(path: Any, height_px: int = 1600) -> dict[str, Optional[float]]:
    """ink_pct, sharpness (variance of the Laplacian on the inked area) and contrast (95th - 5th
    percentile of grey on the inked area) of the page image scaled to height_px; None when unreadable."""
    try:
        import numpy as np
        from PIL import Image

        with Image.open(path) as image:
            gray = image.convert("L")
            if gray.height and gray.height != height_px:
                gray = gray.resize((max(1, round(gray.width * height_px / gray.height)), height_px))
            a = np.asarray(gray, dtype=np.float32)
    except Exception:  # noqa: BLE001 - an unreadable image fails no image test
        return {"ink_pct": None, "sharpness": None, "contrast": None}
    ink = a < 160
    ink_pct = float(ink.mean() * 100)
    if not ink.any():
        return {"ink_pct": 0.0, "sharpness": None, "contrast": None}
    lap = (a[1:-1, :-2] + a[1:-1, 2:] + a[:-2, 1:-1] + a[2:, 1:-1] - 4 * a[1:-1, 1:-1])
    mask = ink[1:-1, 1:-1]
    rows, cols = np.where(ink)
    box = a[rows.min():rows.max() + 1, cols.min():cols.max() + 1]
    sharp = float(lap[mask].var()) if mask.any() else None
    contrast = float(np.percentile(box, 95) - np.percentile(box, 5))
    return {"ink_pct": round(ink_pct, 3), "sharpness": None if sharp is None else round(sharp, 2),
            "contrast": round(contrast, 2)}


def profile(*, texts: dict[str, Optional[str]], azure_raw: Any, is_visible: Optional[bool],
            visibility_conf: Optional[float], final_quality: Optional[str], match_rate: Optional[float],
            handwritten_pct: Optional[float], image_path: Any = None,
            edge_cut: Optional[dict[str, Any]] = None, page_shape: Optional[dict[str, Any]] = None,
            page_kind: Optional[str] = None) -> dict[str, Any]:
    """The readability profile (section 3 of the design): numbers and shares only, no text.
    ``edge_cut``: modules/ocr/edge_cut.measure_page (text cut at the page edge), checked beside R1-R6."""
    cfg = _canon()
    order = cfg.get("best_engine_order") or ["azuredocintel", "docling", "tesseract"]
    best = next((e for e in order if (texts.get(e) or "").strip()), None)
    best_text = texts.get(best) or "" if best else ""
    g = gibberish(best_text)
    tess = gibberish(texts.get("tesseract"))
    # 2026-12-06 (user; Overview stage 5): the one gibberish rate (modules/ocr/gibberish.py) on the
    # best engine decides; its word tokens are the page's tokens. The word / text scores stay in
    # the profile for reading only.
    from modules.ocr import gibberish as gib

    rate = gib.rate(best_text)
    tokens = int(rate["tokens"])
    azure_conf = azure_word_confidence(azure_raw) if best == "azuredocintel" and cfg.get("use_azure_word_conf", True) else None
    word_score = None
    if g["dictionary_share"] is not None:
        parts = [g["dictionary_share"], g["shape_share"]] + ([azure_conf] if azure_conf is not None else [])
        word_score = round(sum(parts) / len(parts), 4)
    # OCR agreement (2026-11-29, user): the match rate across EVERY engine that read the page --
    # Tesseract, Docling and Doc Intel -- as the page's match rate is shown, not the closest pair.
    from modules.ocr.routing import three_way_overlap

    engines = [e for e in order if (texts.get(e) or "").strip()]
    agreement = three_way_overlap([texts.get(e) for e in engines])
    pair = f"all engines ({', '.join(engines)})" if agreement is not None else None
    weights = cfg.get("text_score_weights") or {"word_score": 2, "ocr_agreement": 1}
    if word_score is None:
        text_score = None
    elif agreement is None:
        text_score = word_score
    else:
        ww, wa = float(weights.get("word_score", 2)), float(weights.get("ocr_agreement", 1))
        text_score = round((ww * word_score + wa * agreement) / (ww + wa), 4)
    p_not_visible = None
    if is_visible is not None and visibility_conf is not None:
        p_not_visible = round(float(visibility_conf) if is_visible is False else 1.0 - float(visibility_conf), 4)
    out: dict[str, Any] = {
        "best_engine": best, "tokens": tokens, "gibberish_rate": rate["rate"],
        "gibberish_tokens": rate["gibberish_tokens"], "dictionary_share": g["dictionary_share"], "shape_share": g["shape_share"],
        "azure_word_conf": azure_conf, "word_score": word_score, "ocr_agreement": agreement, "agreement_pair": pair,
        "text_score": text_score, "match_rate": None if match_rate is None else round(float(match_rate), 4),
        "visible": is_visible, "p_not_visible": p_not_visible, "final_quality": final_quality,
        "handwritten_pct": handwritten_pct,
        "tesseract_word_score": tess.get("score"),
        "tesseract_gibberish": tess.get("gibberish"),
        "tesseract_tokens": tess.get("tokens"),
        "ink_pct": None, "sharpness": None, "contrast": None,
        "edge_cut": edge_cut,
        "page_shape": page_shape, "page_kind": (page_kind or None),
    }
    image = cfg.get("image") or {}
    if tokens < int(cfg.get("min_tokens", 20)) and image.get("enabled", True) and image_path is not None:
        out.update(image_measures(image_path, int(image.get("height_px", 1600))))
    return out


def _band(floor: float, span: float, margin: float) -> float:
    return round(floor + span * max(0.0, min(1.0, margin)), 4)


def decide_v2(p: dict[str, Any], *, blank: bool = False, blank_confidence: Optional[float] = None) -> dict[str, Any]:
    """R0-R6 on a profile, then the edge-cut check E1 beside them (``apply_edge_cut``)."""
    return apply_page_shape(apply_edge_cut(_decide_rules(p, blank=blank, blank_confidence=blank_confidence), p), p)


def apply_page_shape(out: dict[str, Any], p: dict[str, Any]) -> dict[str, Any]:
    """E2 (2026-12-30, user: "Non Visual/Printed pages with odd dimensions (very odd) or text running till bottom for
    semi odd aspect ratio - readability = No"): on a printed page (not visual, handwriting under 10%) a very odd
    shape (a strip: height / width under 0.5 or over 2.0), or a semi-odd one (outside the portrait 1.2-1.6) whose
    text runs to the bottom edge, is a cut scan: a Yes becomes No. Blank pages (R0) are not judged."""
    rules = out.setdefault("rules", {})
    shape = p.get("page_shape") if isinstance(p.get("page_shape"), dict) else None
    if out.get("rule") == "R0":
        rules["E2"] = "not applicable"
        return out
    if not shape or not shape.get("measured"):
        rules["E2"] = "not measured"
        return out
    kind = str(p.get("page_kind") or "").strip().lower()
    hw = p.get("handwritten_pct")
    if kind in ("visual", "handwritten", "mixed", "uncertain") or (hw is not None and float(hw) >= 10.0):
        rules["E2"] = "not applicable (not a printed page)"
        return out
    odd = shape.get("shape")
    fires = odd == "very_odd" or (odd == "semi_odd" and shape.get("text_to_bottom") is True)
    if not fires:
        rules["E2"] = "no"
        return out
    what = (f"page shape {shape.get('aspect')} (height / width): "
            + ("a strip, not a whole page" if odd == "very_odd" else "not a whole page and the text runs to the bottom edge"))
    if out.get("is_readable") is True:
        rules["E2"] = "fired"
        return {**out, "is_readable": False, "rule": "E2", "band": "sure_no",
                "confidence": _sure_no_confidence(1.0 if odd == "very_odd" else 0.6),
                "review": True, "reason": f"E2: {what} (the rules said {out.get('rule')} Yes)", "rules": rules}
    rules["E2"] = "fired (already No)"
    return {**out, "review": True, "reason": f"{out.get('reason')}; also {what}"}


def apply_edge_cut(out: dict[str, Any], p: dict[str, Any]) -> dict[str, Any]:
    """E1 (2026-12-05, user: "edge cut could be a parallel logic, if strong could make a page non
    readable"): text cut at the left / right page edge (modules/ocr/edge_cut.py). Strong -> a Yes
    becomes No (rule E1, review); a No stays as its rule decided, the cut named in the reason. Weak
    -> the answer stands, the page goes to review. Blank pages (R0) are not judged."""
    rules = out.setdefault("rules", {})
    ec = p.get("edge_cut") if isinstance(p.get("edge_cut"), dict) else None
    if out.get("rule") == "R0":
        rules["E1"] = "not applicable"
        return out
    if not ec or not ec.get("measured"):
        rules["E1"] = "not measured"
        return out
    strength = ec.get("strength")
    what = f"text cut at the page edge: {ec.get('reason')}"
    if strength == "strong":
        if out.get("is_readable") is True:
            touching = max(1, int(ec.get("touching") or 1))
            margin = (min(1.0, float(ec.get("share") or 0) / 0.5) + min(1.0, int(ec.get("broken") or 0) / touching)) / 2
            rules["E1"] = "fired"
            return {**out, "is_readable": False, "rule": "E1", "band": "sure_no",
                    "confidence": _sure_no_confidence(margin),
                    "review": True, "reason": f"E1: {what} (the rules said {out.get('rule')} Yes)", "rules": rules}
        rules["E1"] = "fired (already No)"
        return {**out, "review": True, "reason": f"{out.get('reason')}; also {what}"}
    if strength == "weak":
        rules["E1"] = "weak (review)"
        return {**out, "review": True, "reason": f"{out.get('reason')}; possible {what}"}
    rules["E1"] = "no"
    return out


def _bands() -> dict[str, Any]:
    cfg = _canon().get("bands") or {}
    return {
        "match_below": float((cfg.get("sure_no") or {}).get("match_below", 0.20)),
        "gibberish_above": float((cfg.get("sure_no") or {}).get("gibberish_above", 0.60)),
        "not_visible_at": float((cfg.get("sure_no") or {}).get("not_visible_at", 0.90)),
        "sharpness_below": float((cfg.get("sure_no") or {}).get("sharpness_below", 30)),
        "contrast_below": float((cfg.get("sure_no") or {}).get("contrast_below", 30)),
        "top_match_at": float((cfg.get("yes_top") or {}).get("match_at", 0.80)),
        "top_gibberish_max": float((cfg.get("yes_top") or {}).get("gibberish_max", 0.15)),
    }


def _confidences() -> dict[str, float]:
    c = (_canon().get("bands") or {}).get("confidence") or {}
    return {"sure_no_floor": float(c.get("sure_no_floor", 0.90)), "sure_no_cap": float(c.get("sure_no_cap", 0.99)),
            "top_floor": float(c.get("top_yes_floor", 0.90)), "top_span": float(c.get("top_yes_span", 0.09)),
            "yes_floor": float(c.get("yes_floor", 0.50)), "yes_span": float(c.get("yes_span", 0.40)),
            "review_below": float(c.get("review_below", 0.70))}


def _sure_no_confidence(margin: float) -> float:
    c = _confidences()
    return round(min(c["sure_no_cap"], c["sure_no_floor"] + (c["sure_no_cap"] - c["sure_no_floor"]) * max(0.0, min(1.0, margin))), 4)


def _decide_rules(p: dict[str, Any], *, blank: bool = False, blank_confidence: Optional[float] = None) -> dict[str, Any]:
    """The readability bands (2026-12-06, user; Overview stage 5; replace R1-R6 of 2026-11-29):
    {"is_readable": True / False / None (Not Applicable), "rule", "band", "score", "confidence",
    "review", "reason", "rules": {id: no / fired / not measured}}.

    Match = the match rate across every engine that read the page (``ocr_agreement``); gibberish =
    the best engine's gibberish rate (``gibberish_rate``, None under 20 word tokens). Tesseract's
    gibberish alone never decides. First that fits:

      R0  blank page (after blank / junk)                                    Not Applicable
      Sure No (red, review), 0.90 + by margin, at most 0.99:
      R1  match under 20% (25% before 2026-12-12)
      R4  gibberish over 60%
      R3  not visible at p 0.90+ with under 20 tokens
      R5  under 20 tokens, ink on the page, sharpness or contrast under 30
      E1  a strong text cut at the page edge (apply_edge_cut)
      Yes:
      R2  match 80%+ and gibberish 15% or less                               0.90 - 0.99 by margin
      R6  everything else                                                    0.50 - 0.90 by margin,
                                                                             under 0.70 human review
    The unsure pages (Q1: match 20-50%, any gibberish, or a broken edge; 2026-12-12) keep this answer and
    go to the readability LLM inside the OCR stage (``modules/ocr/readability_llm.py``), whose answer Final takes."""
    b, c = _bands(), _confidences()
    min_tokens = int(_canon().get("min_tokens", 20))
    tokens, match, gib = int(p.get("tokens") or 0), p.get("ocr_agreement"), p.get("gibberish_rate")
    sharp, contrast, ink = p.get("sharpness"), p.get("contrast"), p.get("ink_pct")
    rules: dict[str, str] = {}
    known = [x for x in (match, None if gib is None else 1.0 - gib) if x is not None]
    score = round(sum(known) / len(known), 4) if known else None
    measures = ", ".join(x for x in (
        None if match is None else f"match {match:.0%}", None if gib is None else f"gibberish {gib:.0%}",
        f"{tokens} tokens") if x)

    def result(value: Optional[bool], rule: str, band: str, confidence: float, reason: str) -> dict[str, Any]:
        rules[rule] = "fired"
        review = value is False or confidence < c["review_below"]
        return {"is_readable": value, "rule": rule, "band": band, "score": score,
                "confidence": round(confidence, 4), "review": bool(review), "reason": f"{rule}: {reason}",
                "rules": rules}

    if blank:
        return result(None, "R0", "not_applicable", float(blank_confidence if blank_confidence is not None else 1.0),
                      "blank page: Not Applicable")
    rules["R0"] = "no"
    if match is None:
        rules["R1"] = "not measured"
    elif match < b["match_below"]:
        return result(False, "R1", "sure_no", _sure_no_confidence((b["match_below"] - match) / b["match_below"]),
                      f"OCR engines agree {match:.0%} across {p.get('agreement_pair') or 'the engines'} "
                      f"(< {b['match_below']:.0%})")
    else:
        rules["R1"] = "no"
    if gib is None:
        rules["R4"] = "not measured"
    elif gib > b["gibberish_above"]:
        return result(False, "R4", "sure_no",
                      _sure_no_confidence((gib - b["gibberish_above"]) / max(1e-6, 1 - b["gibberish_above"])),
                      f"{p.get('best_engine') or 'the best engine'} reads {gib:.0%} gibberish (> {b['gibberish_above']:.0%})")
    else:
        rules["R4"] = "no"
    pnv = p.get("p_not_visible")
    if pnv is None:
        rules["R3"] = "not measured"
    elif pnv >= b["not_visible_at"] and tokens < min_tokens:
        return result(False, "R3", "sure_no",
                      _sure_no_confidence((pnv - b["not_visible_at"]) / max(1e-6, 1 - b["not_visible_at"])),
                      f"visibility model not visible ({pnv:.0%}) with {tokens} tokens")
    else:
        rules["R3"] = "no"
    if tokens >= min_tokens:
        rules["R5"] = "no"
    elif sharp is None or contrast is None or not ink:
        rules["R5"] = "not measured"
    elif sharp < b["sharpness_below"] or contrast < b["contrast_below"]:
        worst = min(sharp / b["sharpness_below"], contrast / b["contrast_below"])
        return result(False, "R5", "sure_no", _sure_no_confidence(1.0 - worst),
                      f"{tokens} tokens, sharpness {sharp:.0f}, contrast {contrast:.0f} "
                      f"(< {b['sharpness_below']:.0f} / {b['contrast_below']:.0f})")
    else:
        rules["R5"] = "no"
    if match is not None and gib is not None and match >= b["top_match_at"] and gib <= b["top_gibberish_max"]:
        margin = ((match - b["top_match_at"]) / max(1e-6, 1 - b["top_match_at"])
                  + (b["top_gibberish_max"] - gib) / max(1e-6, b["top_gibberish_max"])) / 2
        return result(True, "R2", "yes", c["top_floor"] + c["top_span"] * max(0.0, min(1.0, margin)), measures)
    rules["R2"] = "no"
    parts = []
    if match is not None:
        parts.append((match - b["match_below"]) / max(1e-6, b["top_match_at"] - b["match_below"]))
    if gib is not None:
        parts.append((b["gibberish_above"] - gib) / max(1e-6, b["gibberish_above"] - b["top_gibberish_max"]))
    margin = max(0.0, min(1.0, sum(parts) / len(parts))) if parts else 0.0
    return result(True, "R6", "yes", c["yes_floor"] + c["yes_span"] * margin, measures or "nothing measured")


# --------------------------------------------------------------------------- staging/readability.json

STAGING_FILE = "readability.json"
STAGING_VERSION = 1

READABILITY_ABOUT = {
    "what": "Can a person read each page? Written by Final OCR 2 (stage 5), by the rules R1-R6 "
            "(readability_canon.json). One plain-English row per page; blank pages become 'Not Applicable' "
            "(R0) later, in the final output.",
    "fields": {
        "is_readable": "Yes | No (what the database and the client file get)",
        "rule": "the rule that decided: R1 the OCR engines match under 50% (all engines), R2 good text, R3 visibility model says not visible and the text is poor, R4 poor text "
                "with Low quality or OCR engines disagreeing, R5 short page with a blurred / faint image, R6 none "
                "of these (Yes); E1 (checked beside them) text cut at the left / right page edge -> No",
        "probability": "how sure the answer is (the rule's confidence)",
        "review": "Yes when a person should look at the page (every No, and any answer under 70% sure)",
        "why": "the reason in words",
        "features": "the measurements the rules use",
    },
}


def _features(decision: dict[str, Any], quality: dict[str, Any], profile_: Optional[dict[str, Any]]) -> dict[str, Any]:
    from common.staging_files import drop_empty, pct, pct_of_100, yes_no

    p = profile_ or {}
    visible = quality.get("is_visible")
    vis_conf = ((quality.get("quality_detail") or {}).get("confidences") or {}).get("visibility")
    return drop_empty({
        "Best OCR text from": p.get("best_engine"),
        "Words read": p.get("tokens"),
        "Dictionary words": pct(p.get("dictionary_share")),
        "Well-formed words": pct(p.get("shape_share")),
        "Azure word confidence": pct(p.get("azure_word_conf")),
        "OCR engines agree (all engines)": pct(p.get("ocr_agreement")),
        "Tesseract real words": pct(p.get("tesseract_word_score")),
        "Tesseract looks like gibberish": yes_no(p.get("tesseract_gibberish")),
        "Text score": pct(p.get("text_score")),
        "Page quality (final)": (decision.get("final_quality") or "").capitalize() or None,
        "Visibility model": None if visible is None else (
            ("visible" if visible else "not visible") + (f" ({pct(vis_conf)})" if vis_conf is not None else "")),
        "Handwritten area": pct_of_100(quality.get("handwritten_area_pct"), 1),
        "Image sharpness": p.get("sharpness"),
        "Image contrast": p.get("contrast"),
        "Text cut at the page edge": _edge_words(p.get("edge_cut")),
        "Final OCR used": decision.get("final_ocr"),
    })


def _edge_words(ec: Any) -> Optional[str]:
    if not isinstance(ec, dict) or not ec.get("measured"):
        return None
    label = {"strong": "Yes", "weak": "Possibly"}.get(ec.get("strength"), "No")
    return label if label == "No" else f"{label} ({ec.get('reason')})"


def staging_rows(pages: list[dict[str, Any]], decisions: dict[int, dict[str, Any]],
                 quality: dict[int, dict[str, Any]]) -> list[dict[str, Any]]:
    """readability.json 'summary' (2026-11-29, user): one row per page."""
    from common.staging_files import drop_empty, pct, yes_no

    rows = []
    for page in pages:
        decision = decisions.get(page["id"])
        if decision is None:
            continue
        q = quality.get(page["id"]) or {}
        detail = q.get("quality_detail")
        if isinstance(detail, str):
            try:
                detail = json.loads(detail)
            except ValueError:
                detail = {}
        q = {**q, "quality_detail": detail if isinstance(detail, dict) else {}}
        r = decision.get("readability") if isinstance(decision.get("readability"), dict) else {}
        if "rule" not in r:
            rows.append(drop_empty({"page": page["page_name"], "page_number": page.get("page_number"),
                                    "is_readable": "Not measured", "why": r.get("error")}))
            continue
        rows.append(drop_empty({
            "page": page["page_name"],
            "page_number": page.get("page_number"),
            "is_readable": "Not Applicable" if r.get("is_readable") is None else yes_no(r.get("is_readable")),
            "rule": r.get("rule"),
            "probability": pct(r.get("confidence")),
            "review": yes_no(r.get("review")),
            "why": r.get("reason"),
            "features": _features(decision, q, r.get("profile")),
        }))
    return rows


def write_staging(chart_name: str, pages: list[dict[str, Any]], decisions: dict[int, dict[str, Any]],
                  quality: dict[int, dict[str, Any]]) -> Optional[str]:
    """``staging/readability.json`` (2026-11-29, user: one file per check, like blank_junk.json)."""
    from datetime import datetime, timezone

    from common.config import staging_dir
    from common.staging_files import with_summary, write_json

    rows = staging_rows(pages, decisions, quality)
    counts: dict[str, int] = {}
    for row in rows:
        counts[row.get("is_readable") or "Unknown"] = counts.get(row.get("is_readable") or "Unknown", 0) + 1
    body = with_summary({
        "version": STAGING_VERSION, "chart_name": chart_name,
        "updated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "counts": counts,
    }, READABILITY_ABOUT, rows)
    path = write_json(staging_dir(chart_name) / STAGING_FILE, body)
    return str(path) if path else None
