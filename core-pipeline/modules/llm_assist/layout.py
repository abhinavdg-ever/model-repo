"""The page as FULL LAYOUT TEXT for the LLM (2026-12-06, user; Overview stage 9): the whole page,
nothing cut, never flat text. One helper for every LLM question asked on text, the blank / junk
neighbours included.

Built from the engine's stored JSON in reading order, each line with its position on the page
(``y=0.00`` top to ``1.00`` bottom) and a layout label:

* Doc Intel (Final OCR 2, prebuilt-read): its lines with their boxes; a line the section-header
  matcher kept is ``[section_header]``, the rest ``[text]``. prebuilt-read gives no tables, roles or
  checkboxes (the layout model would, at a higher price).
* Docling (Final OCR 1): its markdown, which keeps the layout model's headings (``[section_header]``)
  and tables (markdown rows and columns, kept as a table), each line placed at the ``y`` of the
  word row it matches.
* Tesseract: its lines, without positions (it stores none).

Engine order: Doc Intel, else Docling, else Tesseract (the best text). Pages compared with each
other (blank / junk's previous and next page) are all on one engine: the first all of them have
(the same-engine rule).
"""
from __future__ import annotations

import json
import re
from typing import Any, Optional

ENGINES = ("azuredocintel", "docling", "tesseract")
NAMES = {"azuredocintel": "Doc Intel", "docling": "Docling", "tesseract": "Tesseract"}


def _load(raw: Any) -> Optional[dict[str, Any]]:
    if isinstance(raw, dict):
        return raw
    text = str(raw or "").strip()
    if not text.startswith("{"):
        return None
    try:
        found = json.loads(text)
    except ValueError:
        return None
    return found if isinstance(found, dict) else None


def has_text(engine: str, raw: Any) -> bool:
    if not raw:
        return False
    doc = _load(raw)
    if doc is None:
        return engine == "tesseract" and bool(str(raw).strip())
    return bool(str(doc.get("content") or doc.get("markdown") or "").strip()) or bool(
        any((m or {}).get("lines") for m in doc.get("pagesMeta") or [] if isinstance(m, dict)))


def best_engine(raws: dict[str, Any]) -> Optional[str]:
    """The first engine in ENGINES that read this page."""
    return next((e for e in ENGINES if has_text(e, raws.get(e))), None)


def shared_engine(pages: list[dict[str, Any]]) -> Optional[str]:
    """The same-engine rule: the first engine every page in ``pages`` (each {engine: raw}) has."""
    present = [p for p in pages if p]
    return next((e for e in ENGINES if present and all(has_text(e, p.get(e)) for p in present)), None)


def _header_texts(doc: dict[str, Any]) -> set[str]:
    out = set()
    for item in doc.get("section_headers") or []:
        text = item if isinstance(item, str) else (item or {}).get("text") or (item or {}).get("header") or (item or {}).get("line")
        if text:
            out.add(_norm(str(text)))
    return out


def _norm(text: str) -> str:
    return " ".join(re.findall(r"[a-z0-9]+", text.casefold()))


def _azure(doc: dict[str, Any]) -> Optional[str]:
    from modules.ocr.edge_cut import azure_lines

    layout = azure_lines(doc)
    if not layout:
        return None
    headers = _header_texts(doc)
    height = layout["height"]
    rows = sorted(layout["lines"], key=lambda ln: (round(ln[2] / height, 2), ln[1]))
    out = []
    for text, _left, top, _right, _bottom in rows:
        label = "section_header" if _norm(text) in headers else "text"
        out.append(f"y={top / height:.2f} [{label}] {text}")
    return "\n".join(out)


def _docling(doc: dict[str, Any]) -> Optional[str]:
    from modules.ocr.edge_cut import word_rows

    markdown = str(doc.get("markdown") or doc.get("content") or "")
    if not markdown.strip():
        return None
    height = float(doc.get("height") or 0)
    rows = word_rows(doc.get("words") or []) if height > 0 else []
    keys = [(_norm(r[0]), r[2] / height) for r in rows]
    cursor = 0

    def y_of(line: str) -> Optional[float]:
        nonlocal cursor
        words = _norm(re.sub(r"[|#*_`]", " ", line)).split()[:4]
        if not words or not keys:
            return None
        probe = " ".join(words)
        for i in range(cursor, len(keys)):
            if probe in keys[i][0] or keys[i][0].startswith(probe):
                cursor = i
                return keys[i][1]
        return None

    out = []
    in_table = False
    for line in markdown.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("<!--"):
            in_table = False
            continue
        if stripped.startswith("|"):
            if not in_table:
                y = y_of(stripped)
                out.append(f"y={y:.2f} [table]" if y is not None else "[table]")
                in_table = True
            out.append(stripped)
            continue
        in_table = False
        label = "text"
        if stripped.startswith("#"):
            label, stripped = "section_header", stripped.lstrip("#").strip()
        y = y_of(stripped)
        out.append((f"y={y:.2f} " if y is not None else "") + f"[{label}] {stripped}")
    return "\n".join(out)


def _tesseract(raw: Any) -> Optional[str]:
    lines = [ln.strip() for ln in str(raw or "").splitlines() if ln.strip()]
    return "\n".join(f"[text] {ln}" for ln in lines) or None


def layout_text(raws: dict[str, Any], engine: Optional[str] = None) -> tuple[Optional[str], str]:
    """(the page's full layout text, the engine used). ``raws``: {engine: stored raw_text}.
    ``engine``: the one to use (the same-engine rule); else the best the page has."""
    engine = engine or best_engine(raws)
    if engine is None:
        return None, ""
    raw = raws.get(engine)
    if engine == "tesseract":
        return _tesseract(raw), engine
    doc = _load(raw)
    if doc is None:
        return _tesseract(raw), engine
    text = _azure(doc) if engine == "azuredocintel" else _docling(doc)
    if not text:
        flat = str(doc.get("content") or doc.get("markdown") or "")
        text = _tesseract(flat)
    return text, engine


def plain_text(raws: dict[str, Any]) -> str:
    """The page's best plain text (for the answer checks: a value must be on the page)."""
    for engine in ENGINES:
        raw = raws.get(engine)
        if not has_text(engine, raw):
            continue
        doc = _load(raw)
        if doc is None:
            return str(raw)
        return str(doc.get("content") or doc.get("markdown") or "") or "\n".join(
            str((ln or {}).get("content") or "") for m in doc.get("pagesMeta") or [] for ln in (m or {}).get("lines") or [])
    return ""
