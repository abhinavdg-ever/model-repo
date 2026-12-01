"""Card shape (2026-12-01, user, card step 3): does the page hold a card-shaped thing? Two measures,
numbers only, recorded in the card profile (they decide nothing yet):

  a) image -- 4-sided regions with a card's proportions (aspect 1.45-1.75 either way round), 5-60% of
     the page, standing out from the page (their fill differs from the ring round them, or most of
     their border is an edge), and not a table (few long straight lines inside); a card's front and
     back = 2;
  b) OCR word boxes -- the text sits in 1-2 compact blocks with that aspect and area.

Settings: canon card_words_canon.json -> card_shape.
"""
from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Optional

logger = logging.getLogger(__name__)

DEFAULTS = {"aspect_min": 1.45, "aspect_max": 1.75, "area_min": 0.05, "area_max": 0.60,
            "min_contrast": 12.0, "min_edge_cover": 0.6, "max_inner_lines": 3, "max_side": 1200,
            "block_gap": 0.02, "block_min_area": 0.01, "max_blocks": 2}


def settings() -> dict[str, Any]:
    try:
        from card_rules import _card_canon  # noqa: PLC0415 - the blank / junk lib is on sys.path

        raw = _card_canon().get("shape") or {}
    except Exception:  # noqa: BLE001 - canon unreadable: the defaults
        raw = {}
    return {**DEFAULTS, **{k: v for k, v in raw.items() if k in DEFAULTS}}


def _card_aspect(w: float, h: float, cfg: dict[str, Any]) -> Optional[float]:
    if w <= 0 or h <= 0:
        return None
    aspect = max(w, h) / min(w, h)
    return aspect if cfg["aspect_min"] <= aspect <= cfg["aspect_max"] else None


def shapes_in_gray(gray: Any, cfg: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    """Card-shaped regions in a grayscale page (numpy uint8): {"shapes": n, "items": [{aspect, area_pct,
    contrast, edge_cover, inner_lines}]}, the largest first, at most two (front and back)."""
    import numpy as np

    from modules.image_preprocess._cv2 import cv2

    cfg = cfg or settings()
    h0, w0 = gray.shape[:2]
    scale = min(1.0, float(cfg["max_side"]) / max(h0, w0))
    if scale < 1.0:
        gray = cv2.resize(gray, (int(w0 * scale), int(h0 * scale)), interpolation=cv2.INTER_AREA)
    h, w = gray.shape[:2]
    page = float(h * w)
    edges = cv2.Canny(cv2.GaussianBlur(gray, (5, 5), 0), 40, 120)
    edges = cv2.dilate(edges, np.ones((3, 3), np.uint8), iterations=1)
    contours, _ = cv2.findContours(edges, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)
    found: list[tuple[float, dict[str, Any], tuple[int, int, int, int]]] = []
    for contour in contours:
        x, y, cw, ch = cv2.boundingRect(contour)
        area = cw * ch / page
        if not cfg["area_min"] <= area <= cfg["area_max"]:
            continue
        aspect = _card_aspect(cw, ch, cfg)
        if aspect is None:
            continue
        peri = cv2.arcLength(contour, True)
        approx = cv2.approxPolyDP(contour, 0.03 * peri, True)
        if len(approx) != 4 or not cv2.isContourConvex(approx):
            continue
        if cv2.contourArea(approx) < 0.8 * cw * ch:  # not a rectangle (a skewed blob)
            continue
        # Stands out: its fill against the ring round it, or the share of its border that is an edge.
        ring = max(4, int(0.03 * min(w, h)))
        inside = gray[y + ring:y + ch - ring, x + ring:x + cw - ring]
        outer = gray[max(0, y - ring):min(h, y + ch + ring), max(0, x - ring):min(w, x + cw + ring)]
        if inside.size == 0 or outer.size == 0:
            continue
        ring_mean = (float(outer.sum()) - float(gray[y:y + ch, x:x + cw].sum())) / max(1, outer.size - cw * ch)
        contrast = abs(float(inside.mean()) - ring_mean)
        border = np.concatenate([edges[y, x:x + cw], edges[min(h - 1, y + ch - 1), x:x + cw],
                                 edges[y:y + ch, x], edges[y:y + ch, min(w - 1, x + cw - 1)]])
        edge_cover = float((border > 0).mean()) if border.size else 0.0
        if contrast < cfg["min_contrast"] and edge_cover < cfg["min_edge_cover"]:
            continue
        # Not a table: long straight lines across the inside (a grid), counted on both axes.
        binary = cv2.threshold(inside, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)[1]
        lines = 0
        for kernel in ((max(10, int(0.6 * inside.shape[1])), 1), (1, max(10, int(0.6 * inside.shape[0])))):
            opened = cv2.morphologyEx(binary, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, kernel))
            lines += max(0, cv2.connectedComponents(opened)[0] - 1)
        if lines > cfg["max_inner_lines"]:
            continue
        item = {"aspect": round(aspect, 2), "area_pct": round(100 * area, 1), "contrast": round(contrast, 1),
                "edge_cover": round(edge_cover, 2), "inner_lines": int(lines)}
        found.append((area, item, (x, y, cw, ch)))
    # Keep regions that do not overlap a larger one (a card's border and its inner frame are one card).
    kept: list[tuple[float, dict[str, Any], tuple[int, int, int, int]]] = []
    for area, item, box in sorted(found, key=lambda f: -f[0]):
        if all(_overlap(box, other) < 0.5 for _, _, other in kept):
            kept.append((area, item, box))
    items = [item for _, item, _ in kept[:2]]
    return {"shapes": len(items), "items": items}


def _overlap(a: tuple[int, int, int, int], b: tuple[int, int, int, int]) -> float:
    """Intersection over the smaller box."""
    ax, ay, aw, ah = a
    bx, by, bw, bh = b
    ix = max(0, min(ax + aw, bx + bw) - max(ax, bx))
    iy = max(0, min(ay + ah, by + bh) - max(ay, by))
    return ix * iy / max(1, min(aw * ah, bw * bh))


def image_shapes(path: Path | str) -> Optional[dict[str, Any]]:
    """shapes_in_gray on a page image file; None when it cannot be read."""
    try:
        import numpy as np
        from PIL import Image, ImageOps

        with Image.open(path) as image:
            gray = np.asarray(ImageOps.autocontrast(image.convert("L")))
        return shapes_in_gray(gray)
    except Exception as exc:  # noqa: BLE001 - an unreadable image measures nothing
        logger.debug("card shape not measured for %s (%s)", Path(str(path)).name, type(exc).__name__)
        return None


def text_blocks(words: list[dict[str, Any]], width: Any, height: Any,
                cfg: Optional[dict[str, Any]] = None) -> Optional[dict[str, Any]]:
    """b) The OCR words grouped into blocks (word boxes within block_gap of the page of each other):
    {"blocks": blocks of at least block_min_area, "card_blocks": those with a card's aspect and area,
    "card_like": 1-2 blocks and every one card-shaped}; None without word boxes."""
    cfg = cfg or settings()
    try:
        W, H = float(width or 0), float(height or 0)
    except (TypeError, ValueError):
        return None
    if W <= 0 or H <= 0:
        return None
    boxes = []
    for word in words or []:
        polygon = word.get("polygon") or []
        if len(polygon) < 8 or not str(word.get("content") or "").strip():
            continue
        xs, ys = [float(v) for v in polygon[0::2]], [float(v) for v in polygon[1::2]]
        boxes.append([min(xs) / W, min(ys) / H, max(xs) / W, max(ys) / H])
    if not boxes:
        return None
    gap = float(cfg["block_gap"])
    parent = list(range(len(boxes)))

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    order = sorted(range(len(boxes)), key=lambda i: boxes[i][1])
    for k, i in enumerate(order):
        a = boxes[i]
        for j in order[k + 1:]:
            b = boxes[j]
            if b[1] > a[3] + gap:
                break
            if b[0] <= a[2] + gap and a[0] <= b[2] + gap:
                parent[find(i)] = find(j)
    groups: dict[int, list[float]] = {}
    for i, box in enumerate(boxes):
        g = groups.setdefault(find(i), [1.0, 1.0, 0.0, 0.0])
        g[0], g[1], g[2], g[3] = min(g[0], box[0]), min(g[1], box[1]), max(g[2], box[2]), max(g[3], box[3])
    blocks = [b for b in groups.values() if (b[2] - b[0]) * (b[3] - b[1]) >= cfg["block_min_area"]]
    card_blocks = [b for b in blocks
                   if cfg["area_min"] <= (b[2] - b[0]) * (b[3] - b[1]) <= cfg["area_max"]
                   and _card_aspect((b[2] - b[0]) * W, (b[3] - b[1]) * H, cfg) is not None]
    return {"blocks": len(blocks), "card_blocks": len(card_blocks),
            "card_like": 1 <= len(blocks) <= int(cfg["max_blocks"]) and len(card_blocks) == len(blocks)}
