"""The same-engine rule, one helper (2026-12-06, user; Imaging Pipeline Overview stage 5).

Two pages are compared on ONE OCR engine, the first both read, in this order: Doc Intel, Docling,
Tesseract. Every page-to-page comparison uses it -- blank / junk (a short page against its
neighbours), the duplicate check (continuity/dup_check.py), continuity's gap clues and text model
(continuity/stage.py) and the LLM stage's page layout (llm_assist/layout.py). One page on its own
reads the best engine it has, in the same order.
"""
from __future__ import annotations

from typing import Any, Callable, Iterable, Mapping, Optional

ORDER: tuple[str, ...] = ("azuredocintel", "docling", "tesseract")


def _has(value: Any) -> bool:
    return bool(str(value or "").strip())


def shared(pages: Iterable[Optional[Mapping[str, Any]]], *,
           has: Callable[[str, Any], bool] = lambda engine, value: _has(value)) -> Optional[str]:
    """The first engine in ORDER every page ({engine: text}) has text from; None when none, or no
    page. ``has(engine, value)`` decides what counts as text (default: not blank)."""
    present = [p for p in pages if p]
    if not present:
        return None
    return next((e for e in ORDER if all(has(e, p.get(e)) for p in present)), None)


def best(page: Optional[Mapping[str, Any]], *,
         has: Callable[[str, Any], bool] = lambda engine, value: _has(value)) -> Optional[str]:
    """The first engine in ORDER this page has text from."""
    return next((e for e in ORDER if page and has(e, page.get(e))), None)
