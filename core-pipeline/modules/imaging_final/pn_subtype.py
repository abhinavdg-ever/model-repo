"""A Progress Note page's Final sub-type from its dominant section header (2026-12-12, user; overhaul doc
stage 7, in place of the 2026-12-07 rule below, ``apply``):

1. Only recognised headers count: stage 6's matches (``matched_canonical``, section_header_canon.json),
   each with its position on the page. A header's L2 is the sub-type whose header list
   (page_final_rules.json ``progress_note_subtype_headers``) names it.
2. The dominant header is the recognised one whose section covers the most lines of the page (a
   section runs from its header to the next recognised one); its L2 is the page's sub-type.
3. When the first recognised header starts low on the page (below ``low_from``, the top third), the
   lines above it continue the previous page's section: they count for the previous page's last
   recognised header.
4. No recognised header on the page: the previous page's last recognised header (the section runs
   over the whole page); none there either, or no header with an L2: the sub-type does not change.
Exempt sub-types (Signature: the note end's) are kept. Previous page = the one before in the same
document; an Additional page stands alone.

"""
from __future__ import annotations

from typing import Any, Mapping, Optional, Sequence

from modules.canon_store import CANON_DIR, CanonFile

PROGRESS_NOTE = "Progress Note"
SET_ASIDE = ("blank", "junk", "duplicate")

_RULES: CanonFile[dict[str, Any]] = CanonFile(CANON_DIR / "page_final_rules.json")


def _settings() -> dict[str, Any]:
    return _RULES.get().get("progress_note_subtype_headers") or {}


LOW_FROM = 1 / 3


def l2_of(header: Optional[dict[str, Any]]) -> Optional[str]:
    """The Progress Note sub-type a recognised header names, else None."""
    if not header:
        return None
    names = {str(header.get(k) or "").strip().rstrip(":").casefold() for k in ("matched_canonical", "text")}
    names.discard("")
    for subtype, phrases in (_settings().get("headers") or {}).items():
        if names & {str(p).strip().casefold() for p in phrases or ()}:
            return subtype
    return None


def recognised(headers: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """The page's recognised headers (stage 6 matched them to the canon) with a position, top first."""
    return sorted((h for h in headers or () if h.get("matched_canonical") and h.get("top") is not None),
                  key=lambda h: float(h["top"]))


def dominant(lines: Sequence[Any], headers: Sequence[dict[str, Any]], previous_last: Optional[str],
             low_from: Optional[float] = None) -> tuple[Optional[str], Optional[str], str]:
    """(the page's sub-type or None = unchanged, its last recognised header's L2 for the next page, how):
    how = ``dominant`` / ``carried`` / ``unchanged``."""
    low = LOW_FROM if low_from is None else float(low_from)
    found = recognised(headers)
    if not found:
        return (previous_last, previous_last, "carried") if previous_last else (None, None, "unchanged")
    tops = [float(getattr(line, "top", None)) for line in lines if getattr(line, "top", None) is not None]
    counts: dict[str, int] = {}
    first_seen: dict[str, int] = {}

    def add(l2: Optional[str], n: int, order: int) -> None:
        if l2 and n > 0:
            counts[l2] = counts.get(l2, 0) + n
            first_seen.setdefault(l2, order)

    first_top = float(found[0]["top"])
    if previous_last and first_top > low:
        add(previous_last, sum(1 for t in tops if t < first_top - 1e-6), -1)
    for k, header in enumerate(found):
        start = float(header["top"])
        end = float(found[k + 1]["top"]) if k + 1 < len(found) else 2.0
        add(l2_of(header), max(1, sum(1 for t in tops if start - 1e-6 <= t < end - 1e-6)), k)
    last = next((l2_of(h) for h in reversed(found) if l2_of(h)), None) or previous_last
    if not counts:
        return None, last, "unchanged"
    best = max(counts, key=lambda l2: (counts[l2], -first_seen[l2]))
    return best, last, "dominant"


def apply_dominant(rows: dict[int, dict[str, Any]], documents: Mapping[Any, Sequence[int]],
                   layouts: Mapping[int, tuple[Sequence[Any], Sequence[dict[str, Any]]]]) -> dict[str, int]:
    """Every Final Progress Note page, in document order (the 2026-12-12 rule). ``layouts``: page id ->
    (positioned lines, section headers). Returns counts."""
    exempt = set(_settings().get("exempt_dominant") or ("Signature",))
    low = _settings().get("low_from")
    counts = {"dominant": 0, "carried": 0, "unchanged": 0}
    seen: set[int] = set()
    order = [list(pages) for pages in documents.values()]
    order.append([pid for pid in rows if pid not in {q for pages in documents.values() for q in pages}])
    for pages in order:
        previous_last: Optional[str] = None
        for pid in pages:
            if pid not in rows or pid in seen:
                continue
            seen.add(pid)
            row = rows[pid]
            if row.get("blank_junk_flag") in SET_ASIDE:
                continue
            lines, headers = layouts.get(pid) or ((), ())
            subtype, previous_last, how = dominant(lines, headers, previous_last, low)
            if row.get("page_type") != PROGRESS_NOTE or row.get("page_subtype") in exempt:
                continue
            if subtype and subtype != row.get("page_subtype"):
                row["page_subtype"] = subtype
            counts[how] += 1
    return counts
