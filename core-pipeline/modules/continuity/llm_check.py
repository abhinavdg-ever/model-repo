"""Continuity's LLM check (2026-12-12, user; overhaul doc stage 6): the LLM looks at only the least sure
calls -- 3 per 50 pages, rounded up (a 120-page chart gets 9), independent of any budget.

* Candidates, each a pair of neighbouring content pages (A, B): every break / continue call of the clue
  model (confidence max(p, 1 - p)), every Progress Note's note end the model chose (A = the end page,
  B = the next page; ``note_end_confidence``) and every page with an in-page split flag (A = the page
  before; confidence ``split_confidence``, 0.50). The lowest confidence first; one call per pair.
* The call (task ``continuity``): both page images, no OCR text, with the model's call and its
  probability, each page's type, DOS and signature, A's section, B's first header, whether the running
  header is the same.
* The answer: break or continue -> that meeting point's decision (``decided_by`` llm), confidence
  min(the model's + 0.20, the LLM's); section main / additional for B in a Progress Note -> the note
  end moves (the Note pages run up to the last Main one); split inside B -> B's split flag (review and
  llm_final), never a new document here.
"""
from __future__ import annotations

import logging
import math
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Optional, Sequence

logger = logging.getLogger(__name__)

TASK = "continuity"
MODULE = "continuity"
DEFAULTS = {"calls": 3, "per_pages": 50, "split_confidence": 0.50}


def settings() -> dict[str, Any]:
    from modules.llm_assist.stage import _canon_value

    found = _canon_value("continuity_check", {}) or {}
    return {**DEFAULTS, **{k: v for k, v in found.items() if k in DEFAULTS}}


def calls_for(page_count: int, cfg: Optional[dict[str, Any]] = None) -> int:
    """3 per 50 pages, rounded up: 120 pages -> 9."""
    cfg = cfg or settings()
    if page_count <= 0:
        return 0
    return int(cfg["calls"]) * math.ceil(page_count / int(cfg["per_pages"]))


def candidates(mains: Sequence[Any], rows_by_id: dict[Any, dict[str, Any]], pairs: dict[tuple[Any, Any], dict[str, Any]],
               split: dict[Any, list[str]], cfg: Optional[dict[str, Any]] = None) -> list[dict[str, Any]]:
    """The calls to check, least sure first: [{a, b, kinds, confidence}] (one per pair)."""
    cfg = cfg or settings()
    found: dict[tuple[Any, Any], dict[str, Any]] = {}

    def add(a: Any, b: Any, kind: str, confidence: float) -> None:
        one = found.setdefault((a, b), {"a": a, "b": b, "kinds": [], "confidence": confidence})
        one["kinds"].append(kind)
        one["confidence"] = min(one["confidence"], confidence)

    for (a, b), d in pairs.items():
        p = float(d.get("p_break") or 0.0)
        if d.get("decided_by") == "llm":
            continue
        add(a, b, "break", round(max(p, 1 - p), 4))
    order = [m.page_id for m in mains]
    for i, pid in enumerate(order):
        row = rows_by_id.get(pid) or {}
        if row.get("is_note_end") and row.get("note_end_confidence") is not None and i + 1 < len(order):
            nxt = rows_by_id.get(order[i + 1]) or {}
            if nxt.get("document_seq") == row.get("document_seq"):
                add(pid, order[i + 1], "section", float(row["note_end_confidence"]))
        if split.get(pid) and i > 0:
            add(order[i - 1], pid, "split", float(cfg["split_confidence"]))
    return sorted(found.values(), key=lambda c: (c["confidence"], str(c["b"])))


def facts(a: Any, b: Any, row_a: dict[str, Any], row_b: dict[str, Any], decision: Optional[dict[str, Any]]) -> dict[str, Any]:
    def header(page: Any) -> str:
        heads = [h.get("matched_canonical") or h.get("text") for h in (page.section_headers or []) if h]
        return str(heads[0]) if heads else "none"

    def first_line(page: Any) -> str:
        return " ".join(str(getattr(page.lines[0], "text", "") or "").split()).casefold() if page.lines else ""

    p = None if decision is None else float(decision.get("p_break") or 0.0)
    return {
        "model_call": "none" if decision is None else ("break" if decision.get("break") else "continue"),
        "model_prob": "none" if p is None else round(max(p, 1 - p), 4),
        "a_type": a.names[0] if a.names else (a.page_type or "unknown"),
        "a_dos": a.dos_from or "none", "a_signed": bool(a.signed_in_tail or a.signed),
        "a_section": {"note": "Main", "additional": "Additional"}.get(str(row_a.get("pn_section") or ""), "not a note"),
        "b_type": b.names[0] if b.names else (b.page_type or "unknown"),
        "b_dos": b.dos_from or "none", "b_first_header": header(b),
        "same_header": bool(first_line(a)) and first_line(a) == first_line(b),
    }


def checked(found: Any, model_confidence: float) -> Optional[dict[str, Any]]:
    """{break, section, split, confidence, reason} or None (not usable)."""
    from modules import confidence as conf

    if not isinstance(found, dict) or not isinstance(found.get("break"), bool):
        return None
    section = str(found.get("section") or "").strip().lower()
    return {"break": found["break"], "section": section if section in ("main", "additional") else None,
            "split": bool(found.get("split_inside_b")),
            "confidence": conf.after_llm(model_confidence, found.get("confidence")),
            "reason": str(found.get("reason") or "")[:300]}


def ask_all(chart_id: int, chart_name: str, chosen: list[dict[str, Any]], by_id: dict[Any, Any],
            rows_by_id: dict[Any, dict[str, Any]], pairs: dict[tuple[Any, Any], dict[str, Any]]) -> dict[tuple[Any, Any], dict[str, Any]]:
    from modules.llm_assist import caller
    from modules.llm_assist.stage import _canon_value

    def one(c: dict[str, Any]) -> dict[str, Any]:
        a, b = by_id[c["a"]], by_id[c["b"]]
        images = [("page A", caller.page_image(chart_name, a.page_name)), ("page B", caller.page_image(chart_name, b.page_name))]
        return caller.ask(TASK, facts(a, b, rows_by_id.get(a.page_id) or {}, rows_by_id.get(b.page_id) or {},
                                      pairs.get((c["a"], c["b"]))),
                          module=MODULE, images=images, chart_id=chart_id, page_id=c["b"], codes=tuple(c["kinds"]))

    with ThreadPoolExecutor(max_workers=max(1, int(_canon_value("workers", 2)))) as pool:
        futures = {(c["a"], c["b"]): pool.submit(one, c) for c in chosen}
    return {k: f.result() for k, f in futures.items()}


def ready() -> bool:
    """LLM_CONTINUITY on and Azure OpenAI configured."""
    from modules.llm_assist.stage import status

    try:
        return bool(status(MODULE)["ready"])
    except Exception:  # noqa: BLE001 - no LLM: the model's calls stand
        return False


def move_note_end(rows: list[dict[str, Any]], b: Any, section: str) -> bool:
    """B's section from the LLM: main -> every page of B's note up to B is Note and B the note end (if
    it was Additional); additional -> B and the pages after it are Additional and the page before B the
    note end (if B was Note). True when something changed."""
    doc_rows = None
    for row in rows:
        if row.get("page_id") == b:
            doc_rows = [r for r in rows if r.get("document_seq") == row.get("document_seq") and r.get("pn_section")]
            break
    if not doc_rows:
        return False
    at = next((i for i, r in enumerate(doc_rows) if r.get("page_id") == b), None)
    if at is None:
        return False
    now = doc_rows[at].get("pn_section")
    if section == "main" and now == "additional":
        end = at
    elif section == "additional" and now == "note" and at > 0:
        end = at - 1
    else:
        return False
    for i, r in enumerate(doc_rows):
        r["pn_section"] = "note" if i <= end else "additional"
        r["is_note_end"] = i == end
        if i == end:
            r.update(note_end_reason="llm", note_end_confidence=None)
        elif r.get("note_end_reason") is not None and not r["is_note_end"]:
            r.update(note_end_reason=None, note_end_confidence=None)
    return True
