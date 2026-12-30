"""Text cut at the page edge (2026-12-05, user): a scan that cut off the left or right side of the
page. It runs beside the readability rules R1-R6; when the cut is strong it makes the page Not
readable (rule E1), when it is weak it only sends the page to review.

Why the rules miss it: every OCR engine reads the same cut words ("were lo", "with1", "the 1e"),
so the engines agree and most words are still real words. The check therefore reads the layout:

1. The OCR lines with their boxes: Azure's lines when Azure read the page, else Final OCR 1's
   word boxes grouped into rows. Lines of fewer than ``min_line_words`` words are left out.
2. A line **touches** a side when its box ends within ``band_frac`` of the page width of that side.
3. A touching line ends in a **broken word** when its edge word (the last for the right side, the
   first for the left) has no closing punctuation and is not a real word (dictionary or canon
   vocabulary; letters glued to digits like "with1" are not real) or is a one- or two-letter stub
   that is not a common short word ("lo", not "of").
4. The image confirms it (when readable): ink in the outer strip of that side on the rows of the
   touching lines.

2026-12-19 overhaul (user; LLM design "read.edge_cut": "2 or more lines run into that edge with a word broken
there"): a **cut line** is a touching line whose edge word is broken; a word ending in a hyphen on the right is
hyphenation, never a cut. Any cut (weak or strong) sends the page to the readability LLM (case Q2) and records the
cut lines' heights (``cut_rows``) and where they sit (``zone``: top / middle / bottom / spread). The image now
confirms a weak cut too: without ink at the edge on ``image_confirm_share`` of the cut lines it is no cut.

Strong (E1, Not readable): ``min_body_lines`` or more lines on the page and, on one side,
``strong.min_lines`` touching lines, ``strong.min_share`` of the lines touching, and
``strong.min_broken`` broken edge words that are ``strong.min_broken_share`` of the touching lines,
and, when the image was measured, ``image_confirm_share`` of the touching lines confirmed by ink.
Weak (review, and the LLM): ``weak.min_broken`` (2) cut lines on one side.
Thresholds in resources/canon/readability_canon.json "edge_cut". No page text is stored.
"""
from __future__ import annotations

import json
import re
from typing import Any, Optional

DEFAULTS: dict[str, Any] = {
    "enabled": True,
    "band_frac": 0.012,
    "min_line_words": 3,
    "min_body_lines": 4,
    "strong": {"min_lines": 4, "min_share": 0.15, "min_broken": 2, "min_broken_share": 0.30},
    "weak": {"min_lines": 2, "min_broken": 2},
    "image_confirm_share": 0.50,
    "image_strip_frac": 0.006,
    "image_height_px": 1600,
}
SIDES = ("right", "left")
_CLOSING = tuple(".,;:!?)]}\"'")
_NUMBERISH = re.compile(r"[\d/\-.:#$%,+()]+")
# One- and two-letter words that end a line in ordinary text; any other 1-2 letter edge word is
# taken as the stub of a cut word ("lo" of "located").
COMMON_SHORT = frozenset("a i an am as at be by do go he if in is it me my no of on or so to up us we "
                         "dr mr ms md do pa np rn ok ii iv vi".split())


def settings() -> dict[str, Any]:
    from modules.ocr.readability import _canon

    found = _canon().get("edge_cut") or {}
    out = {**DEFAULTS, **{k: v for k, v in found.items() if k not in ("strong", "weak")}}
    out["strong"] = {**DEFAULTS["strong"], **(found.get("strong") or {})}
    out["weak"] = {**DEFAULTS["weak"], **(found.get("weak") or {})}
    return out


# --------------------------------------------------------------------------- OCR lines

def _box(polygon: Any) -> Optional[tuple[float, float, float, float]]:
    try:
        values = [float(v) for v in polygon or []]
    except (TypeError, ValueError):
        return None
    if len(values) < 4:
        return None
    xs, ys = values[0::2], values[1::2]
    return min(xs), min(ys), max(xs), max(ys)


def _load(raw: Any) -> Optional[dict[str, Any]]:
    if not raw:
        return None
    if isinstance(raw, dict):
        return raw
    try:
        parsed = json.loads(raw)
    except (TypeError, ValueError):
        return None
    return parsed if isinstance(parsed, dict) else None


def azure_lines(raw: Any) -> Optional[dict[str, Any]]:
    """{"lines": [(text, left, top, right, bottom)], "width", "height", "source"} from a stored Final
    OCR 2 row (pagesMeta[0].lines, in the page's own units); None without layout."""
    doc = _load(raw)
    metas = [m for m in (doc or {}).get("pagesMeta") or [] if isinstance(m, dict)]
    if not metas:
        return None
    meta = metas[0]
    try:
        width, height = float(meta.get("width") or 0), float(meta.get("height") or 0)
    except (TypeError, ValueError):
        return None
    lines = []
    for line in meta.get("lines") or []:
        box = _box((line or {}).get("polygon")) if isinstance(line, dict) else None
        text = str((line or {}).get("content") or (line or {}).get("text") or "") if isinstance(line, dict) else ""
        if box and text.strip():
            lines.append((text, *box))
    if width <= 0 or height <= 0 or not lines:
        return None
    return {"lines": lines, "width": width, "height": height, "source": "azuredocintel"}


def word_rows(words: list[dict[str, Any]]) -> list[tuple[str, float, float, float, float]]:
    """Word boxes grouped into rows: a word joins the row whose vertical middle is within half its
    height. Columns side by side make one row (the row's outer edges are what count here)."""
    boxes = []
    for word in words or []:
        if not isinstance(word, dict):
            continue
        box = _box(word.get("polygon"))
        text = str(word.get("content") or word.get("text") or "").strip()
        if box and text:
            boxes.append((text, *box))
    boxes.sort(key=lambda b: ((b[2] + b[4]) / 2, b[1]))
    rows: list[list[tuple[str, float, float, float, float]]] = []
    for item in boxes:
        middle, height = (item[2] + item[4]) / 2, max(1.0, item[4] - item[2])
        if rows:
            last = rows[-1]
            row_mid = sum((w[2] + w[4]) / 2 for w in last) / len(last)
            if abs(middle - row_mid) <= height / 2:
                last.append(item)
                continue
        rows.append([item])
    out = []
    for row in rows:
        row.sort(key=lambda w: w[1])
        out.append((" ".join(w[0] for w in row), min(w[1] for w in row), min(w[2] for w in row),
                    max(w[3] for w in row), max(w[4] for w in row)))
    return out


def docling_lines(raw: Any) -> Optional[dict[str, Any]]:
    """The same from a stored Final OCR 1 row (words + width / height, top-left pixels)."""
    doc = _load(raw)
    if not doc:
        return None
    try:
        width, height = float(doc.get("width") or 0), float(doc.get("height") or 0)
    except (TypeError, ValueError):
        return None
    lines = word_rows(doc.get("words") or [])
    if width <= 0 or height <= 0 or not lines:
        return None
    return {"lines": lines, "width": width, "height": height, "source": "docling"}


# --------------------------------------------------------------------------- the check

def _edge_word(text: str, side: str) -> str:
    tokens = text.split()
    return (tokens[-1] if side == "right" else tokens[0]) if tokens else ""


def broken_word(token: str, side: str) -> bool:
    """An edge word cut by the scan: no closing punctuation (right side), not a number or date, and
    not a real word or only one or two letters."""
    from modules.ocr.readability import _known

    if not token:
        return False
    if side == "right" and token.endswith(_CLOSING):
        return False
    if side == "right" and token.endswith("-") and len(token) > 2:
        return False  # hyphenation: the word goes on on the next line
    core = token.strip(".,;:!?()[]{}'\"|_*#")
    if not core or _NUMBERISH.fullmatch(core):
        return False
    if re.fullmatch(r"[A-Za-z][A-Za-z'\-]*", core):
        return (len(core) <= 2 and core.lower() not in COMMON_SHORT) or not _known(core)
    return True  # letters glued to digits or symbols ("with1", "1e")


def _ink_at_edge(image_path: Any, side: str, rows: list[tuple[float, float]], page_h: float,
                 cfg: dict[str, Any]) -> Optional[list[bool]]:
    """Per touching line: is there ink in the outer strip of that side on its rows? None when the
    image cannot be read."""
    try:
        import numpy as np
        from PIL import Image

        with Image.open(image_path) as image:
            gray = image.convert("L")
            target = int(cfg.get("image_height_px", 1600))
            if gray.height and gray.height != target:
                gray = gray.resize((max(1, round(gray.width * target / gray.height)), target))
            a = np.asarray(gray, dtype=np.float32)
    except Exception:  # noqa: BLE001 - no image, no confirmation
        return None
    h, w = a.shape
    strip = max(3, int(round(w * float(cfg.get("image_strip_frac", 0.006)))))
    band = a[:, w - strip:] if side == "right" else a[:, :strip]
    scale = h / page_h if page_h else 1.0
    out = []
    for top, bottom in rows:
        y0, y1 = max(0, int(top * scale)), min(h, int(bottom * scale) + 1)
        out.append(bool(y1 > y0 and (band[y0:y1] < 160).any()))
    return out


def measure(layout: Optional[dict[str, Any]], image_path: Any = None,
            cfg: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    """{"measured", "strength": "strong" | "weak" | "none", "side", "lines", "touching", "broken",
    "share", "image_confirmed", "source", "reason"}; numbers only, no text."""
    cfg = cfg or settings()
    if not cfg.get("enabled", True):
        return {"measured": False, "strength": "none", "reason": "off in the canon"}
    if not layout:
        return {"measured": False, "strength": "none", "reason": "no OCR line boxes"}
    width, height = float(layout["width"]), float(layout["height"])
    body = [ln for ln in layout["lines"] if len(ln[0].split()) >= int(cfg["min_line_words"])]
    if len(body) < int(cfg["min_body_lines"]):
        return {"measured": False, "strength": "none", "source": layout.get("source"), "lines": len(body),
                "reason": f"{len(body)} lines of {cfg['min_line_words']}+ words (< {cfg['min_body_lines']})"}
    band = float(cfg["band_frac"]) * width
    best: Optional[dict[str, Any]] = None
    for side in SIDES:
        touching = [ln for ln in body if (width - ln[3] <= band if side == "right" else ln[1] <= band)]
        cut = [ln for ln in touching if broken_word(_edge_word(ln[0], side), side)]
        found = {"side": side, "touching": len(touching), "broken": len(cut),
                 "share": round(len(touching) / len(body), 4), "_rows": [(ln[2], ln[4]) for ln in cut]}
        if best is None or (found["broken"], found["touching"]) > (best["broken"], best["touching"]):
            best = found
    assert best is not None
    rows = best.pop("_rows")
    strong, weak = cfg["strong"], cfg["weak"]
    strength = "none"
    if (best["touching"] >= int(strong["min_lines"]) and best["share"] >= float(strong["min_share"])
            and best["broken"] >= int(strong["min_broken"])
            and best["broken"] >= float(strong["min_broken_share"]) * best["touching"]):
        strength = "strong"
    elif best["touching"] >= int(weak["min_lines"]) and best["broken"] >= int(weak["min_broken"]):
        strength = "weak"
    confirmed = None
    if strength != "none" and image_path is not None and rows:
        inked = _ink_at_edge(image_path, best["side"], rows, height, cfg)
        if inked:
            confirmed = round(sum(inked) / len(inked), 4)
            if confirmed < float(cfg["image_confirm_share"]):
                # The OCR boxes say cut, the image shows a margin: a strong cut is only reviewed, a weak one is none.
                strength = "weak" if strength == "strong" else "none"
    cut_rows = sorted(round(((top + bottom) / 2) / height, 3) for top, bottom in rows) if height else []
    return {"measured": True, "strength": strength, "e1": strength != "none", "side": best["side"],
            "lines": len(body), "touching": best["touching"], "broken": best["broken"], "share": best["share"],
            "cut_rows": cut_rows, "zone": zone_of(cut_rows),
            "image_confirmed": confirmed, "source": layout.get("source"),
            "reason": (f"{best['touching']} of {len(body)} lines run into the {best['side']} edge, "
                       f"{best['broken']} end in a broken word"
                       + (f" ({zone_of(cut_rows)} of the page)" if cut_rows else "")
                       + ("" if confirmed is None else f", ink at the edge on {confirmed:.0%} of them"))}


VERTICAL_DEFAULTS: dict[str, Any] = {"enabled": True, "band_frac": 0.015, "min_words": 2, "min_garbled_share": 0.4,
                                     "no_image_garbled_share": 0.6}


def _garbled_share(text: str) -> tuple[int, float]:
    """(words, share of them misread): a word that is not a real word, or a 1-2 letter stub, or letters glued to
    digits ("Prlnted", "hu", "[QZXW9999"). Numbers and dates are left out of both counts."""
    words = [w for w in text.split() if not _NUMBERISH.fullmatch(w.strip(".,;:!?()[]{}'\"|_*#") or "0")]
    if not words:
        return 0, 0.0
    return len(words), sum(broken_word(w, "left") for w in words) / len(words)


def _ink_on_edge_row(image_path: Any, edge: str, span: tuple[float, float], page_w: float,
                     cfg: dict[str, Any]) -> Optional[bool]:
    """Ink in the outermost rows of the top / bottom edge under the line's width: letters cut by the edge."""
    try:
        import numpy as np
        from PIL import Image

        with Image.open(image_path) as image:
            gray = image.convert("L")
            target = int(cfg.get("image_height_px", 1600))
            if gray.height and gray.height != target:
                gray = gray.resize((max(1, round(gray.width * target / gray.height)), target))
            a = np.asarray(gray, dtype=np.float32)
    except Exception:  # noqa: BLE001 - no image, no confirmation
        return None
    h, w = a.shape
    strip = max(3, int(round(h * float(cfg.get("image_strip_frac", 0.006)))))
    scale = w / page_w if page_w else 1.0
    x0, x1 = max(0, int(span[0] * scale)), min(w, int(span[1] * scale) + 1)
    if x1 <= x0:
        return None
    band = a[:strip, x0:x1] if edge == "top" else a[h - strip:, x0:x1]
    dark = (band < 160).mean(axis=0) > 0  # columns with ink at the edge
    # Letters cut by the edge mark many separate columns; a scanner's border marks all or none.
    return 0.05 <= float(dark.mean()) <= 0.85


def line_cut_top_bottom(layout: Optional[dict[str, Any]], image_path: Any = None,
                        cfg: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    """2026-12-30 (user: "Side cuts should be non readable.. up down not"; a footer line half cut by the scan, its
    patient name misread): a text line cut by the top or bottom edge of the page. It never changes readability; it
    sends the page to the member LLM (mem.edge_cut), which reads the names off the image. A cut line: its box ends
    within ``band_frac`` of the page height of that edge, it has ``min_words``+ words of which ``min_garbled_share``
    are misread, and the image shows letters cut at the edge under it (when the image is read; else
    ``no_image_garbled_share`` of its words misread). {"cut", "edge", "words", "garbled", "image_confirmed",
    "reason"}; numbers only, no text."""
    cfg = {**DEFAULTS, **settings(), **VERTICAL_DEFAULTS, **(settings().get("top_bottom") or {}), **(cfg or {})}
    if not cfg.get("enabled", True) or not layout:
        return {"cut": False, "reason": "off or no OCR line boxes"}
    width, height = float(layout["width"]), float(layout["height"])
    band = float(cfg["band_frac"]) * height
    for edge in ("bottom", "top"):
        touching = [ln for ln in layout["lines"] if (height - ln[4] <= band if edge == "bottom" else ln[2] <= band)]
        for text, left, _top, right, _bottom in touching:
            words, garbled = _garbled_share(text)
            if words < int(cfg["min_words"]) or garbled < float(cfg["min_garbled_share"]):
                continue
            inked = _ink_on_edge_row(image_path, edge, (left, right), width, cfg) if image_path is not None else None
            if inked is False or (inked is None and garbled < float(cfg["no_image_garbled_share"])):
                continue
            return {"cut": True, "edge": edge, "words": words, "garbled": round(garbled, 2), "image_confirmed": inked,
                    "reason": f"a {words}-word line runs into the {edge} edge, {garbled:.0%} of its words misread"
                              + ("" if inked is None else ", letters cut at the edge in the image")}
    return {"cut": False, "reason": "no line cut at the top or bottom edge"}


def line_cut_top_bottom_page(*, azure_raw: Any, docling_raw: Any, image_path: Any = None) -> dict[str, Any]:
    """Azure's lines when Azure read the page, else Final OCR 1's word rows."""
    try:
        return line_cut_top_bottom(azure_lines(azure_raw) or docling_lines(docling_raw), image_path)
    except Exception as exc:  # noqa: BLE001 - the check never stops a stage
        return {"cut": False, "reason": f"{type(exc).__name__}: {str(exc)[:120]}"}


SHAPE_DEFAULTS: dict[str, Any] = {"enabled": True, "portrait": [1.2, 1.6], "very_odd_below": 0.5, "very_odd_above": 2.0,
                                  "to_bottom_frac": 0.03}


def page_shape(*, azure_raw: Any, docling_raw: Any, image_path: Any = None) -> dict[str, Any]:
    """2026-12-30 (user: "Non Visual/Printed pages with odd dimensions (very odd) or text running till bottom for
    semi odd aspect ratio - readability = No"): the page image's height / width and whether its text runs to the
    bottom edge. {"aspect", "shape": "normal" | "semi_odd" | "very_odd", "text_to_bottom"}; numbers only."""
    cfg = {**SHAPE_DEFAULTS, **(settings().get("page_shape") or {})}
    if not cfg.get("enabled", True):
        return {"measured": False, "reason": "off in the canon"}
    try:
        from PIL import Image

        with Image.open(image_path) as image:
            width, height = image.size
    except Exception:  # noqa: BLE001 - no image, no shape
        return {"measured": False, "reason": "no page image"}
    if not width or not height:
        return {"measured": False, "reason": "empty page image"}
    aspect = height / width
    low, high = (float(x) for x in cfg["portrait"])
    shape = ("very_odd" if aspect < float(cfg["very_odd_below"]) or aspect > float(cfg["very_odd_above"])
             else "normal" if low <= aspect <= high else "semi_odd")
    to_bottom = None
    try:
        layout = azure_lines(azure_raw) or docling_lines(docling_raw)
    except Exception:  # noqa: BLE001
        layout = None
    if layout and layout.get("lines") and layout.get("height"):
        last = max(ln[4] for ln in layout["lines"])
        to_bottom = float(layout["height"]) - last <= float(cfg["to_bottom_frac"]) * float(layout["height"])
    return {"measured": True, "aspect": round(aspect, 3), "shape": shape, "text_to_bottom": to_bottom}


def zone_of(cut_rows: list[float]) -> Optional[str]:
    """Where the cut lines sit: top / middle / bottom third of the page, or spread over more than one."""
    if not cut_rows:
        return None
    zones = {"top" if y < 1 / 3 else "middle" if y < 2 / 3 else "bottom" for y in cut_rows}
    return zones.pop() if len(zones) == 1 else "spread"


def measure_page(*, azure_raw: Any, docling_raw: Any, image_path: Any = None) -> dict[str, Any]:
    """Azure's lines when Azure read the page, else Final OCR 1's word rows."""
    try:
        cfg = settings()
        layout = azure_lines(azure_raw) or docling_lines(docling_raw)
        return measure(layout, image_path, cfg)
    except Exception as exc:  # noqa: BLE001 - the check never stops readability
        return {"measured": False, "strength": "none", "reason": f"{type(exc).__name__}: {str(exc)[:120]}"}
