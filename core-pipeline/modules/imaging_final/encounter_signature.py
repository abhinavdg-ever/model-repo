"""One provider signature per encounter, and the Progress Note signature page (2026-12-05, user).

1. **A signature in the middle of the page is dropped** (Final signature No) -- unless the page is its
   encounter's last page or note-end page (2026-12-09, user: it closes the encounter). Key/Value Extract marks it
   (``mid_page`` on each signer, ``modules/extraction/results.py``); Extracted keeps what was read.
2. **One signature per encounter** (a continuity document): the signed one of the document's last page
   and the note-end page (continuity ``is_note_end``), the later first (2026-12-09, user); else the
   first (top) page's; else (2b, 2026-12-13, user: "1) Note, End 2) First 3) then backwards middle"):
   from the last page back,
   the first signed page (mid-page or not) within one page of the note-end page or of the last page,
   so a superbill or admin page after the signed page does not lose it (not a lab page kept in the
   note, not a Non-Codable page); else none. Every other page of the encounter -- middle pages, Additional pages -- reads
   Signature No (confidence ``conf.not_found()``, 0.90).
3. **The note-end page is the Progress Note's Signature page**: Final ``Progress Note / Signature``
   (``continuation_rule`` ``note_end_signature``). It comes from continuity, not from the page
   classifier: a page the classifier called Signature that is not the note end reads
   ``Progress Note / Others``.

   A lab page that ``lab_in_note`` kept in its note sits inside the note by definition, so its
   signature is dropped unless continuity marks it as the note end -- also when continuity started a
   new document at it (a signature on a lab / instructions page in the middle of a Progress Note is
   never the encounter's (2026-12-09, user: "provider signature in the middle of
   the progress note for labs or instructions - not considered").

4. **A duplicate takes its anchor's Final signature** (2026-12-09, user; imaging_final take_original,
   after this rule); a "Copy of N" page is never filled with its original's (``SIGNATURE_KEYS``).

5. **Shared pages** (2026-12-09, user): a page on which a new note starts partway down (continuity
   ``is_shared_start``) is read as the previous encounter's last page, and not as the new encounter's
   first page (``_overlapped``).

6. **The Sign Page follows the surviving signature** (2026-12-11, user: "every encounter should have
   exactly one sign. End first, first next"): a Progress Note's Signature page is the page whose
   signature rule 2 kept, not continuity's note-end page; an encounter with no surviving signature
   falls back to the note-end page, so it still has exactly one.

7. **A short unsigned Progress Note encounter is Non-Codable** (2026-12-11, user: "upto 5"; 2026-12-13,
   user: "Progress Note becoming Summary on no sign - Undo - Keep it Progress Note. Make that encounter
   Non Codable"): an encounter that is mostly Progress Note, has at most ``unsigned_short_note.max_pages``
   (5) content pages and no page signed anywhere (before any rule dropped one) keeps its page types;
   every content page of it is Non-Codable (``codability_rule`` ``unsigned_short_note``;
   ``page_final_rules.json``).

Runs on the Final rows after chart codability (a Non-Codable page already has no signature).
provider_signature_results is never changed.
"""
from __future__ import annotations

from typing import Any, Optional

from modules import confidence as conf

SET_ASIDE = ("blank", "junk", "duplicate")
PROGRESS_NOTE = "Progress Note"
SIGNATURE_SUBTYPE = "Signature"
NOTE_END_RULE = "note_end_signature"
NOT_FROM_CLASSIFIER_RULE = "signature_not_note_end"
UNSIGNED_SHORT_RULE = "unsigned_short_note"
# The Final values that make up a page's provider signature.
SIGNATURE_KEYS = frozenset(("provider_name", "provider_credentials", "signers", "provider_version",
                            "provider_confidence", "signature_present"))


def is_mid_page(row: dict[str, Any]) -> bool:
    signers = row.get("signers")
    return isinstance(signers, list) and any(isinstance(s, dict) and s.get("mid_page") for s in signers)


def _lab_or_instructions(row: dict[str, Any]) -> bool:
    """A lab / results or patient-instructions page, or a lab page kept inside the note (lab_in_note):
    its signature in the middle of a note is never the encounter's (2026-12-09, user)."""
    from modules.imaging_final.lab_in_note import RULE as LAB_IN_NOTE

    kind = f"{row.get('page_type') or ''} {row.get('page_subtype') or ''}".casefold()
    return row.get("continuation_rule") == LAB_IN_NOTE or "instruction" in kind or "lab" in kind


def signed(row: Optional[dict[str, Any]]) -> bool:
    return bool(row and row.get("signature_present"))


def clear(row: dict[str, Any], confidence: Optional[float]) -> None:
    """Drop the page's signature. Its confidence (2026-12-13, user: "Same drop confidence for pages whose
    tags are removed"): the signature's own less 30 points (confidence.rule_drop), else ``confidence``."""
    own = (row.get("confidences") or {}).get("provider", row.get("provider_confidence")) if signed(row) else None
    confidence = conf.rule_drop(own, confidence)
    row.update(signature_present=False, provider_name=None, provider_credentials=None, signers=None)
    row["provider_confidence"] = confidence
    confidences = row.get("confidences")
    if isinstance(confidences, dict) and confidence is not None:
        confidences["provider"] = confidence


def _unsigned_short_settings() -> dict[str, Any]:
    from modules.imaging_final.pn_subtype import _RULES

    got = (_RULES.get() or {}).get("unsigned_short_note")
    return got if isinstance(got, dict) else {}


def _to_non_codable(row: dict[str, Any]) -> None:
    """A page of an unsigned short Progress Note encounter: Non-Codable, its page type kept (rule 7). Its
    confidence drops 30 points later, with every codability Final turned round
    (chart_codability.flipped_confidence)."""
    from modules.imaging_final.chart_codability import CATEGORY, NON_CODABLE

    row.update(codability=NON_CODABLE, codability_rule=UNSIGNED_SHORT_RULE)
    row["classification_category"] = CATEGORY.get(NON_CODABLE) or row.get("classification_category")


def _family(row: dict[str, Any]) -> str:
    from modules.page_classify.arbitration import path_of

    return str(path_of(row.get("page_type"), row.get("page_subtype"))[0] or row.get("page_type") or "")


def _overlapped(documents: dict[int, list[int]], continuity: dict[int, dict[str, Any]]) -> dict[int, list[int]]:
    """The documents as the signature rule reads them (2026-12-09, user): a shared page (continuity
    ``is_shared_start``: a new note starts partway down it) is the previous document's last page -- its
    signature, above the start, ends that note -- and is left out of its own document, so the new
    encounter never takes it as its first-page signature."""
    out = {number: list(pages) for number, pages in documents.items()}
    keys = sorted(out)
    for k, number in enumerate(keys[1:], start=1):
        pages = out[number]
        if pages and (continuity.get(pages[0]) or {}).get("is_shared_start"):
            shared = pages.pop(0)
            out[keys[k - 1]].append(shared)
    return out


def apply(rows: dict[int, dict[str, Any]], documents: dict[int, list[int]],
          continuity: dict[int, dict[str, Any]], note_starts: frozenset[int] | set[int] = frozenset()) -> dict[str, int]:
    """Rules 1-3 on the Final rows, in place. ``documents``: document number -> its content page ids in
    order (imaging_final._documents); ``continuity``: page id -> its continuity row. Counts per rule."""
    counts = {"mid_page_dropped": 0, "encounter_dropped": 0, "kept_end": 0, "kept_first": 0,
              "no_signature": 0, "signature_page": 0, "signature_not_note_end": 0, "lab_in_note_dropped": 0,
              "unsigned_short_note": 0, "kept_near_end": 0}
    not_found = conf.not_found()
    # Rule 7 asks whether a page was signed anywhere, before any rule here dropped a signature.
    signed_at_start = {pid for pid, row in rows.items() if signed(row)}
    # Rule 2b keeps a dropped signature when it is its encounter's only one: each signed page's values.
    original = {pid: ({k: rows[pid].get(k) for k in SIGNATURE_KEYS},
                      (rows[pid].get("confidences") or {}).get("provider")) for pid in signed_at_start}
    # 2026-12-09 (user: "the sign before the end of the encounter should be considered ... using layout,
    # not hardcoding"): a mid-page signature on its encounter's last page or note-end page closes the
    # encounter -- nothing of it comes after; what is below is the note's tail (Additional
    # Documentation, orders) or the next note (a shared page). Only a mid-page signature with more of
    # its encounter after it is dropped.
    closing = {pid for pid, k in continuity.items() if (k or {}).get("is_note_end")}
    for pages in _overlapped(documents, continuity).values():
        content = [pid for pid in pages if pid in rows and rows[pid].get("blank_junk_flag") not in SET_ASIDE]
        if content:
            closing.add(content[-1])
    for pid, row in rows.items():
        if row.get("blank_junk_flag") in SET_ASIDE:
            continue
        # 2026-12-09 (user): a page on which a new note starts partway down (note_starts) -- its
        # mid-page signature ends the earlier note and stays.
        if signed(row) and is_mid_page(row) and pid not in note_starts and pid not in closing:
            clear(row, not_found)
            counts["mid_page_dropped"] += 1
    from modules.imaging_final.lab_in_note import RULE as LAB_IN_NOTE

    for pid, row in rows.items():
        if (signed(row) and row.get("continuation_rule") == LAB_IN_NOTE
                and not (continuity.get(pid) or {}).get("is_note_end")):
            clear(row, not_found)
            counts["lab_in_note_dropped"] += 1
    sign_pages: set[int] = set()
    settings = _unsigned_short_settings()
    max_pages = int(settings.get("max_pages", 5))
    for pages in _overlapped(documents, continuity).values():
        pages = [pid for pid in pages if pid in rows and rows[pid].get("blank_junk_flag") not in SET_ASIDE]
        if not pages:
            continue
        # 2026-12-09 (user: "final has to choose only 1 signature to survive - either the last page or
        # note end one whichever is later or if not found the first one top one"): the signed one of
        # the last page and the note-end page, the later first; else the first page; else none.
        note_end = next((pid for pid in pages if (continuity.get(pid) or {}).get("is_note_end")), None)
        ends = [pid for pid in dict.fromkeys(p for p in (pages[-1], note_end) if p is not None)
                if signed(rows[pid])]
        keep = ends[0] if ends else pages[0] if signed(rows[pages[0]]) else None
        if ends:
            counts["kept_end"] += 1
        elif keep is not None:
            counts["kept_first"] += 1
        else:
            # Rule 2b (2026-12-13, user: "1) Note, End 2) First 3) then backwards middle ... provided its
            # in 1 page from note end page ... or end page"): with the end and the first page unsigned,
            # from the last page back, the first page that was signed (mid-page or not, before any rule
            # here dropped it) within one page of the note-end page or of the last page. Not a lab,
            # results or instructions page (_lab_or_instructions), nor a Non-Codable page.
            anchors = {len(pages) - 1} | ({pages.index(note_end)} if note_end is not None else set())
            keep = next((pid for k, pid in reversed(list(enumerate(pages))) if any(abs(k - a) <= 1 for a in anchors)
                         and pid in original and not _lab_or_instructions(rows[pid])
                         and rows[pid].get("codability") != "Non-Codable"), None)
            if keep is not None:
                values, provider = original[keep]
                rows[keep].update(values)
                if isinstance(rows[keep].get("confidences"), dict) and provider is not None:
                    rows[keep]["confidences"]["provider"] = provider
                counts["kept_near_end"] += 1
        if keep is None:
            counts["no_signature"] += 1
        for pid in pages:
            if pid != keep and signed(rows[pid]):
                clear(rows[pid], not_found)
                counts["encounter_dropped"] += 1
        notes = [pid for pid in pages if _family(rows[pid]) == PROGRESS_NOTE]
        if keep is not None:
            sign_pages.add(keep)
        elif (settings.get("enabled", True) and notes and 2 * len(notes) > len(pages) and len(pages) <= max_pages
              and not any(pid in signed_at_start for pid in pages)):
            for pid in pages:
                _to_non_codable(rows[pid])
            counts["unsigned_short_note"] += 1
        elif note_end is not None:
            sign_pages.add(note_end)
    for pid, row in rows.items():
        if row.get("blank_junk_flag") in SET_ASIDE or _family(row) != PROGRESS_NOTE:
            continue
        if pid in sign_pages:
            if row.get("page_subtype") != SIGNATURE_SUBTYPE:
                counts["signature_page"] += 1
            row["page_subtype"] = SIGNATURE_SUBTYPE
            row["continuation_rule"] = NOTE_END_RULE
        elif str(row.get("page_subtype") or "").casefold() == SIGNATURE_SUBTYPE.casefold():
            row["page_subtype"] = "Others"
            row["continuation_rule"] = NOT_FROM_CLASSIFIER_RULE
            counts["signature_not_note_end"] += 1
    return counts

