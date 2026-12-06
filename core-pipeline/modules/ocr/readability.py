"""Readability (2026-11-28, user; was Visibility): ``is_readable`` Yes / No per page, by the
rules R0-R6 on the page's readability profile (``profile`` / ``decide_v2``; docs/specials/
READABILITY_V2_LOGIC.md, thresholds in resources/canon/readability_canon.json). Since 2026-11-29
(user) these are the only rules: the first version (visibility + Low quality + OCR mismatch +
Tesseract gibberish) and the READABILITY_LOGIC switch are gone.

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
    return bool(re.fullmatch(r"[A-Za-z][a-z]+|[A-Z]{2,}", token) and re.search(r"[aeiouyAEIOUY]", token))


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


def _known(token: str) -> bool:
    word = token.lower().strip("'-")
    if not word:
        return False
    if word in _canon_words():
        return True
    english = _english()
    if english is not None and word in english:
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
            edge_cut: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    """The readability profile (section 3 of the design): numbers and shares only, no text.
    ``edge_cut``: modules/ocr/edge_cut.measure_page (text cut at the page edge), checked beside R1-R6."""
    cfg = _canon()
    order = cfg.get("best_engine_order") or ["azuredocintel", "docling", "tesseract"]
    best = next((e for e in order if (texts.get(e) or "").strip()), None)
    best_text = texts.get(best) or "" if best else ""
    g = gibberish(best_text)
    tess = gibberish(texts.get("tesseract"))
    tokens = int(g["tokens"])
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
        "best_engine": best, "tokens": tokens, "dictionary_share": g["dictionary_share"], "shape_share": g["shape_share"],
        "azure_word_conf": azure_conf, "word_score": word_score, "ocr_agreement": agreement, "agreement_pair": pair,
        "text_score": text_score, "match_rate": None if match_rate is None else round(float(match_rate), 4),
        "visible": is_visible, "p_not_visible": p_not_visible, "final_quality": final_quality,
        "handwritten_pct": handwritten_pct,
        "tesseract_word_score": tess.get("score"),
        "tesseract_gibberish": tess.get("gibberish"),
        "tesseract_tokens": tess.get("tokens"),
        "ink_pct": None, "sharpness": None, "contrast": None,
        "edge_cut": edge_cut,
    }
    image = cfg.get("image") or {}
    if tokens < int(cfg.get("min_tokens", 20)) and image.get("enabled", True) and image_path is not None:
        out.update(image_measures(image_path, int(image.get("height_px", 1600))))
    return out


def _band(floor: float, span: float, margin: float) -> float:
    return round(floor + span * max(0.0, min(1.0, margin)), 4)


def decide_v2(p: dict[str, Any], *, blank: bool = False, blank_confidence: Optional[float] = None) -> dict[str, Any]:
    """R0-R6 on a profile, then the edge-cut check E1 beside them (``apply_edge_cut``)."""
    return apply_edge_cut(_decide_rules(p, blank=blank, blank_confidence=blank_confidence), p)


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
            c = (_canon().get("confidence") or {}).get("edge_cut") or {}
            touching = max(1, int(ec.get("touching") or 1))
            margin = (min(1.0, float(ec.get("share") or 0) / 0.5) + min(1.0, int(ec.get("broken") or 0) / touching)) / 2
            rules["E1"] = "fired"
            return {**out, "is_readable": False, "rule": "E1",
                    "confidence": _band(float(c.get("floor", 0.70)), float(c.get("span", 0.25)), margin),
                    "review": True, "reason": f"E1: {what} (the rules said {out.get('rule')} Yes)", "rules": rules}
        rules["E1"] = "fired (already No)"
        return {**out, "review": True, "reason": f"{out.get('reason')}; also {what}"}
    if strength == "weak":
        rules["E1"] = "weak (review)"
        return {**out, "review": True, "reason": f"{out.get('reason')}; possible {what}"}
    rules["E1"] = "no"
    return out


def _decide_rules(p: dict[str, Any], *, blank: bool = False, blank_confidence: Optional[float] = None) -> dict[str, Any]:
    """R0-R6 on a profile (2026-11-29 numbering; R1 new): {"is_readable": True / False / None (Not Applicable), "rule",
    "score", "confidence", "review", "reason", "rules": {id: no / fired / not measured}}."""
    cfg = _canon()
    c = cfg.get("confidence") or {}
    tr, ir, fb = c.get("text_rules") or {}, c.get("image_rule") or {}, c.get("fallback") or {}
    t_floor, t_span = float(tr.get("floor", 0.70)), float(tr.get("span", 0.29))
    min_tokens = int(cfg.get("min_tokens", 20))
    good, poor = float(cfg.get("good_text_score", 0.60)), float(cfg.get("poor_text_score", 0.30))
    nv_text, nv_at = float(cfg.get("not_visible_text_score", 0.35)), float(cfg.get("not_visible_at", 0.90))
    agr = cfg.get("agreement") or {}
    disagree_below, low_below = float(agr.get("disagree_below", 0.30)), float(agr.get("low_below", 0.30))
    img = cfg.get("image") or {}
    sharp_below, contrast_below = float(img.get("sharpness_below", 30)), float(img.get("contrast_below", 30))
    full_at = float(img.get("score_full_at", 120))
    ts, tokens, agreement = p.get("text_score"), int(p.get("tokens") or 0), p.get("ocr_agreement")
    sharp, contrast, ink = p.get("sharpness"), p.get("contrast"), p.get("ink_pct")
    rules: dict[str, str] = {}
    enough = tokens >= min_tokens and ts is not None
    score = ts if enough else (None if sharp is None or contrast is None else
                               round(min(1.0, sharp / full_at, contrast / full_at), 4))

    def result(value: Optional[bool], rule: str, confidence: float, reason: str, review: bool) -> dict[str, Any]:
        rules[rule] = "fired"
        if value is False:
            # 2026-11-29 (user): the OCR evidence is a factor of a Not readable answer's confidence --
            # the mean of the rule's own confidence, 1 - the match across all engines (when measured;
            # inversely proportional to it) and, when Tesseract reads gibberish, 1.0.
            factors = [float(confidence)]
            if agreement is not None:
                factors.append(1.0 - float(agreement))
            if p.get("tesseract_gibberish"):
                factors.append(1.0)
            confidence = min(0.99, max(0.01, sum(factors) / len(factors)))
        review = review or value is False or confidence < float(c.get("review_below", 0.70))
        return {"is_readable": value, "rule": rule, "score": score, "confidence": round(confidence, 4),
                "review": bool(review), "reason": f"{rule}: {reason}", "rules": rules}

    if blank:
        return result(None, "R0", float(blank_confidence if blank_confidence is not None else 1.0),
                      "blank page: Not Applicable", False)
    rules["R0"] = "no"
    engines_disagree = agreement is not None and agreement < disagree_below
    model_disagrees = p.get("visible") is False
    words = f"words {p.get('word_score')}" + (f", Azure {p.get('azure_word_conf')}" if p.get("azure_word_conf") is not None else "")
    agree_txt = "" if agreement is None else f", agreement {agreement:.0%}"
    # R1 (2026-11-29, user: "if the match across the 3 engines is < 50%, no way it is readable"):
    # the match rate across every engine that read the page under match_below -> No. Tesseract's
    # gibberish is named in the reason when it holds.
    match_below = float(cfg.get("match_below", 0.50))
    tess_score = p.get("tesseract_word_score")
    if agreement is None:
        rules["R1"] = "not measured"
    elif agreement < match_below:
        gib = p.get("tesseract_gibberish")
        return result(False, "R1", _band(t_floor, t_span, (match_below - agreement) / match_below),
                      f"OCR engines agree {agreement:.0%} across {p.get('agreement_pair') or 'the engines'} (< {match_below:.0%})"
                      + (f"; Tesseract reads gibberish ({float(tess_score or 0.0):.0%} real words)" if gib else ""), True)
    else:
        rules["R1"] = "no"

    # Every answer's confidence reads the OCR evidence too (2026-11-29, user). A Yes is never surer
    # than the match across all engines allows (its margin above match_below: 0 at 50%, 1 at 100%;
    # 0.5 when not measured), and at most gibberish_cap when Tesseract reads gibberish. A No averages
    # its rule's band with 1 - the match and Tesseract's gibberish (result(), above).
    match_margin = 0.5 if agreement is None else max(0.0, min(1.0, (agreement - match_below) / (1 - match_below)))
    tess_gib = bool(p.get("tesseract_gibberish"))
    gib_cap = float(c.get("tesseract_gibberish_cap", 0.70))

    def yes_conf(value: float) -> float:
        value = min(value, _band(t_floor, t_span, match_margin))
        return min(value, gib_cap) if tess_gib else value

    ocr_txt = "" if agreement is None else f"; all engines agree {agreement:.0%}"
    ocr_txt += "; Tesseract gibberish" if tess_gib else ""
    if not enough:
        rules["R2"] = "not measured"
    elif ts >= good:
        conf_ = yes_conf(_band(t_floor, t_span, (ts - good) / float(tr.get("margin_range", 0.30))))
        if model_disagrees or engines_disagree:
            conf_ = min(conf_, float(c.get("disagree_cap", 0.70)))
        notes = "; model said not visible" if model_disagrees else ""
        notes += "; engines disagree" if engines_disagree else ""
        notes += "; Tesseract gibberish" if tess_gib else ""
        return result(True, "R2", conf_, f"text score {ts:.2f} ({words}{agree_txt}){notes}",
                      model_disagrees or engines_disagree)
    else:
        rules["R2"] = "no"
    pnv = p.get("p_not_visible")
    if pnv is None:
        rules["R3"] = "not measured"
    elif pnv >= nv_at and (tokens < min_tokens or (ts is not None and ts < nv_text)):
        text_margin = 1.0 if tokens < min_tokens or ts is None else min(1.0, (nv_text - ts) / nv_text)
        margin = (min(1.0, (pnv - nv_at) / max(1e-6, 1 - nv_at)) + text_margin) / 2
        return result(False, "R3", _band(t_floor, t_span, margin),
                      f"visibility model not visible ({pnv:.0%}) and the text is poor{ocr_txt}", True)
    else:
        rules["R3"] = "no"
    low = (p.get("final_quality") or "").strip().lower() == "low"
    if not enough:
        rules["R4"] = "not measured"
    elif ts < poor and (low or (agreement is not None and agreement < low_below)):
        return result(False, "R4", _band(t_floor, t_span, (poor - ts) / poor),
                      f"text score {ts:.2f} ({words}{agree_txt}){ocr_txt}", True)
    else:
        rules["R4"] = "no"
    # R5 (blurred / faint short page -> No) is off since 2026-11-29 (user: a short page is not judged
    # on its image quality): a short page goes on to R6.
    rules["R5"] = "off"
    # R6: Yes, the review band.
    f_floor, f_span = float(fb.get("floor", 0.50)), float(fb.get("span", 0.20))
    if enough:
        conf_ = _band(f_floor, f_span, (ts - poor) / poor)
    elif sharp is not None and contrast is not None:
        conf_ = _band(f_floor, f_span, (min(sharp, contrast) - sharp_below) / 60)
    else:
        conf_ = float(fb.get("nothing_measured", 0.50))
    conf_ = yes_conf(conf_)
    mr = p.get("match_rate")
    review = (enough and poor <= ts < good) or engines_disagree or (
        low and mr is not None and mr < float(cfg.get("match_below", 0.50)))
    why = f"text score {ts:.2f}" if enough else f"{tokens} tokens" + (
        f", sharpness {sharp:.0f}" if sharp is not None else "")
    if engines_disagree:
        why += f", engines disagree (agreement {agreement:.0%})"
    why += ocr_txt.replace(";", ",")
    return result(True, "R6", conf_, why, review or tess_gib)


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


def llm_flag(p: dict[str, Any], decided: dict[str, Any]) -> Optional[dict[str, Any]]:
    """Q1 (2026-12-06, user; llm_canon.json flags.Q1): a very bad, unsure page for the LLM stage --
    the match rate across the engines 25-50% AND the best engine's gibberish 30-60% (both bad,
    neither sure), or a weak edge cut with gibberish over 30%. Gibberish = 1 - word score (the
    share of real words). None when the page is not flagged; no page text."""
    from common.llm_flags import flag, threshold

    match, word = p.get("ocr_agreement"), p.get("word_score")
    if word is None or not int(p.get("tokens") or 0):
        return None
    gibberish = 1.0 - float(word)
    numbers = {"match": None if match is None else float(match), "gibberish": gibberish,
               "tokens": int(p.get("tokens") or 0), "rule": decided.get("rule")}
    lo, hi = float(threshold("Q1", "match_min", 0.25)), float(threshold("Q1", "match_max", 0.50))
    g_lo, g_hi = float(threshold("Q1", "gibberish_min", 0.30)), float(threshold("Q1", "gibberish_max", 0.60))
    if match is not None and lo <= float(match) < hi and g_lo <= gibberish <= g_hi:
        return flag("Q1", decided.get("confidence"), **numbers)
    edge = p.get("edge_cut") or {}
    if edge.get("strength") == "weak" and gibberish > float(threshold("Q1", "weak_edge_gibberish_above", 0.30)):
        return flag("Q1", decided.get("confidence"), **numbers, edge_cut="weak")
    return None
