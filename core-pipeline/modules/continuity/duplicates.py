"""The date-of-service block on duplicates, once continuity knows the documents.

2026-11-11 (user: Duplicate_Logic.md, block 1). The blank / junk stage finds duplicates on their
text (``modules/blank_junk/dup_rules.py``); the documents and their Final DOS exist only here. A
pair is never a duplicate when both are Progress Note pages and their documents have different
dates of service (the document's Final DOS, not dates on the page). The copy has no page type of
its own (the stages after blank / junk skip duplicates): its text is its original's, so its page
type is the original's.

The copy's document DOS: the dates kv_extract read on the copied pages around it (its run of
duplicate and blank pages), when there are any -- a copied note carries its own; otherwise the
Final DOS of the document it sits in: the Main page before it, else the one after.

A blocked duplicate is a Main page again: "Copy of N" when its text is a 100% match
(``CONTENT_MARK``), a plain Main page otherwise (``CARRIED_MARK``). Both reasons carry
``DOS_NOTE`` and the duplicate reason they replaced, so the next continuity run checks the page
again and restores it when the dates no longer differ.

(Replaces the 2026-10-29 encounter-against-encounter re-check, removed 2026-11-11, user.)
"""
from __future__ import annotations

from typing import Any, Callable, Optional, Sequence

# The reason a copy blocked by the date of service carries when its text is a 100% match.
CONTENT_MARK = "duplicate_content_of_page_id:"
# ... and when it is not (a Rule A / Rule B duplicate): a plain Main page.
CARRIED_MARK = "carried_forward_of_page_id:"
DOS_NOTE = "blocked by date of service"
WAS = "; was: "
PROGRESS_NOTE = "Progress Note"


def _dates(row: dict[str, Any]) -> frozenset[str]:
    return frozenset(str(d) for d in (row.get("final_dos_from"), row.get("final_dos_to")) if d)


def dos_block(
    pages: Sequence[Any],
    rows: Sequence[dict[str, Any]],
    extracted_dos: Optional[dict[int, frozenset[str]]] = None,
) -> dict[int, tuple[int, frozenset[str], frozenset[str]]]:
    """Duplicates the date-of-service block stops: copy page id -> (original page id, the copy's
    document dates, the original's). ``pages`` are continuity's PageInputs in page order and
    ``rows`` its assign() rows for them."""
    dos = extracted_dos or {}
    index = {page.page_id: i for i, page in enumerate(pages)}
    out: dict[int, tuple[int, frozenset[str], frozenset[str]]] = {}
    for i, page in enumerate(pages):
        if page.kind != "duplicate" or page.duplicate_of not in index:
            continue
        o = index[page.duplicate_of]
        if pages[o].page_type != PROGRESS_NOTE:
            continue
        theirs = _dates(rows[o])
        if not theirs:
            continue
        mine = _copy_dates(pages, rows, dos, i)
        if mine and mine != theirs:
            out[page.page_id] = (page.duplicate_of, mine, theirs)
    return out


def _copy_dates(pages: Sequence[Any], rows: Sequence[dict[str, Any]],
                dos: dict[int, frozenset[str]], i: int) -> frozenset[str]:
    def copy_like(k: int) -> bool:
        return pages[k].kind in ("duplicate", "blank")

    start = i
    while start > 0 and copy_like(start - 1):
        start -= 1
    end = i
    while end + 1 < len(pages) and copy_like(end + 1):
        end += 1
    run = frozenset().union(*(dos.get(pages[k].page_id) or frozenset() for k in range(start, end + 1)))
    if run:
        return run
    for k in [*range(start - 1, -1, -1), *range(end + 1, len(pages))]:
        if pages[k].kind == "main" and rows[k].get("segment_kind") == "main":
            return _dates(rows[k])
    return frozenset()


def blocked_reason(original: int, exact: bool, mine: frozenset[str], theirs: frozenset[str],
                   was: str) -> str:
    dates = f"{', '.join(sorted(mine))} vs {', '.join(sorted(theirs))}"
    if exact:
        return f"{CONTENT_MARK}{original} (Copy of: 100% text match, {DOS_NOTE}: {dates}{WAS}{was})"
    return f"{CARRIED_MARK}{original} ({DOS_NOTE}: {dates}{WAS}{was})"


def restored_reason(reason: str, original: int) -> str:
    """The duplicate reason a blocked page had before."""
    if WAS in reason:
        was = reason.split(WAS, 1)[1]
        return was[:-1] if was.endswith(")") else was
    return f"duplicate_of_page_id:{original} (re-checked: the dates of service no longer differ)"


def exact_text(texts: dict[int, str]) -> Callable[[int, int], bool]:
    """Whether two pages' bodies are a 100% match (dup_rules: header / footer lines out)."""
    import sys

    from common.config import CORE_ROOT

    lib = str(CORE_ROOT / "modules" / "blank_junk")
    if lib not in sys.path:
        sys.path.insert(0, lib)
    import dup_rules  # noqa: E402

    cfg = dup_rules.settings()
    repeated = dup_rules.repeated_band_lines(list(texts.values()), cfg)

    def same(a: int, b: int) -> bool:
        ka = dup_rules.body(dup_rules.body_text(texts.get(a) or "", repeated, cfg)).exact_key
        kb = dup_rules.body(dup_rules.body_text(texts.get(b) or "", repeated, cfg)).exact_key
        return bool(ka) and ka == kb

    return same


# --- the duplicate encounter (2026-11-29, user) -------------------------------------------------
# "If more than 50% of an encounter is duplicated, duplicate the entire encounter", counting every
# page that matches a page of another encounter at over 95%; and "a duplicate encounter can't
# override the DOS logic: then the whole encounter is not a duplicate".

ENCOUNTER_MARK = "duplicate_encounter_of_page_id:"
ENCOUNTER_NOTE = "encounter not a duplicate"
ENCOUNTER_MATCH_AT = 0.95
ENCOUNTER_SHARE = 0.5


def encounter_copies(
    pages: Sequence[Any],
    rows: Sequence[dict[str, Any]],
    closest: dict[int, tuple[int, float]],
    dos_blocked: set[int],
    match_at: float = ENCOUNTER_MATCH_AT,
    share: float = ENCOUNTER_SHARE,
) -> list[dict[str, Any]]:
    """The copied encounters of a chart. ``pages`` are continuity's PageInputs in page order,
    ``rows`` their assign() rows, ``closest`` page id -> (its most similar earlier page, the
    similarity) from blank / junk, ``dos_blocked`` the pages the date-of-service block stopped.

    The encounter of a main document D: its own pages and the duplicate pages right around and
    among them (duplicates are attached to their original's document). A page of it is copied
    when it is a duplicate, or its closest earlier page matches at over ``match_at``; the original
    encounter A is the document most of those originals sit in. When over ``share`` of its pages
    are copies of A (2+ pages):
      * the date-of-service logic stops it -- a page of it was blocked, or A is a Progress Note
        whose dates differ from D's -- -> {"action": "keep", "pages": its duplicates}: every
        duplicate of the encounter is a Main page again;
      * else -> {"action": "duplicate", "targets": {D's page: A's page in the same position}}.
    """
    index = {page.page_id: i for i, page in enumerate(pages)}

    def doc(i: int) -> Optional[int]:
        row = rows[i]
        return row.get("document_seq") if row.get("segment_kind") == "main" else None

    own_pages: dict[int, list[int]] = {}
    for i, page in enumerate(pages):
        if page.kind == "main" and doc(i) is not None:
            own_pages.setdefault(doc(i), []).append(i)

    out: list[dict[str, Any]] = []
    for d, own in own_pages.items():
        lo, hi = min(own), max(own)
        while lo > 0 and pages[lo - 1].kind in ("duplicate", "blank"):
            lo -= 1
        while hi + 1 < len(pages) and pages[hi + 1].kind in ("duplicate", "blank"):
            hi += 1
        encounter = [i for i in range(lo, hi + 1)
                     if pages[i].kind == "duplicate" or (pages[i].kind == "main" and doc(i) == d)]
        if len(encounter) < 2:
            continue
        original: dict[int, int] = {}  # index in the encounter -> index of its original
        for i in encounter:
            page = pages[i]
            if page.kind == "duplicate" and page.duplicate_of in index:
                original[i] = index[page.duplicate_of]
            elif page.page_id in closest and closest[page.page_id][1] > match_at and closest[page.page_id][0] in index:
                original[i] = index[closest[page.page_id][0]]
        docs = [doc(o) for o in original.values() if doc(o) is not None and doc(o) != d]
        if not docs:
            continue
        a = max(set(docs), key=docs.count)
        copied = [i for i, o in original.items() if doc(o) == a]
        if len(copied) / len(encounter) <= share:
            continue
        a_pages = own_pages.get(a) or []
        record = {"document": d, "original_document": a, "copied": len(copied), "pages": len(encounter)}
        mine, theirs = (_dates(rows[own[0]]) if own else frozenset()), (_dates(rows[a_pages[0]]) if a_pages else frozenset())
        dos_differs = bool(a_pages) and pages[a_pages[0]].page_type == PROGRESS_NOTE and bool(mine) and bool(theirs) and mine != theirs
        if dos_differs or any(pages[i].page_id in dos_blocked for i in encounter):
            dups = [pages[i].page_id for i in encounter if pages[i].kind == "duplicate"]
            if dups:
                out.append({**record, "action": "keep", "pages": dups, "mine": mine, "theirs": theirs})
            continue
        # Align by position: the offset most copied pages share; a page off A's ends takes its
        # own closest page in A, else the nearest copied page's original.
        offsets = [original[i] - i for i in copied]
        offset = max(set(offsets), key=offsets.count)
        a_set = set(a_pages)
        targets: dict[int, int] = {}
        for i in own:
            if i in original and doc(original[i]) == a:
                target = original[i]
            elif i + offset in a_set:
                target = i + offset
            else:
                target = original[min(copied, key=lambda k: abs(k - i))]
            targets[pages[i].page_id] = pages[target].page_id
        out.append({**record, "action": "duplicate", "targets": targets})
    return out


def encounter_reason(original: int, record: dict[str, Any], first_page: Any) -> str:
    return (f"{ENCOUNTER_MARK}{original} (duplicate encounter: {record['copied']} of {record['pages']} pages match "
            f"the encounter from page {first_page} at over {ENCOUNTER_MATCH_AT:.0%})")
