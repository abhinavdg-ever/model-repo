"""Which pages go to the LLM (2026-12-05, user). Pure functions: no database, no network.

DOS (one call per page, the page and its neighbours' extractions):
  D1 low_confidence      the page's Extracted DOS confidence is under 0.50 (the review band)
  D2 weak_continuation   a continue / last page whose DOS is Key/Value Extract's selected date with
                         rule score x model score under 0.30 (Final would drop it: final_dos rule 2)
  D3 differs_from_first  a continue / last page whose own date differs from its document's date
                         (the first dated page's), the user's "within continue pages a date is
                         extracted different from first page"
  D4 first_page_no_dos   the first page of a visit document has no DOS
  D5 several_dates       Key/Value Extract accepted 2+ different dates and the pick is weak (< 0.70)

Member (its own call, decoupled from blank / junk and DOS):
  M1 low_confidence      the page's member confidence is under 0.50 while a name or DOB was read
  M2 several_names       Key/Value Extract accepted 2+ different names on the page

Provider signature (its own call, 2026-12-05): P1-P4 below (credentials but no signature, an unsigned
note end, a weak signature, an unused handwritten signer).

Blank / junk / duplicate pages are never sent (their DOS and member values are not shown).
"""
from __future__ import annotations

import re
from typing import Any, Iterable, Optional

LOW_CONFIDENCE_BELOW = 0.50
WEAK_CONTINUATION_BELOW = 0.30
WEAK_PICK_BELOW = 0.70
CONTINUATION_POSITIONS = ("continue", "last")
OPENING_POSITIONS = ("first", "single")
NOT_SENT_FLAGS = ("blank", "junk", "duplicate")


def number(value: Any) -> Optional[float]:
    try:
        return float(value) if value not in (None, "") and not isinstance(value, bool) else None
    except (TypeError, ValueError):
        return None


def iso(value: Any) -> Optional[str]:
    """A DATE column / ISO text / any written date as YYYY-MM-DD, else None."""
    if value in (None, ""):
        return None
    if hasattr(value, "isoformat"):
        return value.isoformat()[:10]
    from modules.extraction.util.dates import canonical_date, is_iso_date

    text = str(value).strip()
    found = text[:10] if is_iso_date(text[:10]) else canonical_date(text)
    return found if is_iso_date(found) else None


def kv_dates(rows: Iterable[dict[str, Any]]) -> list[str]:
    """The different dates Key/Value Extract accepted on the page, in page order."""
    out: list[str] = []
    for row in rows or []:
        if not (isinstance(row, dict) and row.get("accepted")):
            continue
        found = iso(row.get("dos_from") or row.get("value"))
        if found and found not in out:
            out.append(found)
    return out


def _person_key(name: Any) -> str:
    """A name compared without case, punctuation or word order ("DOE, JANE" == "Jane Doe")."""
    words = re.findall(r"[a-z]+", str(name or "").casefold())
    return " ".join(sorted(w for w in words if len(w) > 1))


def kv_names(rows: Iterable[dict[str, Any]]) -> list[str]:
    """The different names Key/Value Extract accepted on the page, in page order."""
    seen: dict[str, str] = {}
    for row in rows or []:
        if not (isinstance(row, dict) and row.get("accepted") and row.get("value")):
            continue
        key = _person_key(row.get("value"))
        if key and key not in seen:
            seen[key] = str(row["value"])
    return list(seen.values())


def selected_kv(rows: Iterable[dict[str, Any]]) -> Optional[dict[str, Any]]:
    from modules.imaging_final.final_dos import selected_kv_dos

    return selected_kv_dos(list(rows or []))


def document_dates(pages: list[dict[str, Any]], continuity: dict[int, dict[str, Any]],
                   own: dict[int, Optional[str]]) -> dict[int, Optional[str]]:
    """Each page's document date: the first dated page of its continuity document, in page order
    (as continuity.engine.document_finals carries it)."""
    first_dated: dict[Any, Optional[str]] = {}
    for page in pages:
        doc = (continuity.get(page["id"]) or {}).get("document_seq")
        if doc is not None and first_dated.get(doc) is None and own.get(page["id"]):
            first_dated[doc] = own[page["id"]]
    return {page["id"]: first_dated.get((continuity.get(page["id"]) or {}).get("document_seq"))
            for page in pages}


def dos_cases(page_id: int, *, own_from: Optional[str], confidence: Optional[float], position: Optional[str],
              document_date: Optional[str], kv_rows: list[dict[str, Any]], visit_document: bool) -> list[str]:
    """The DOS reasons (D1-D5) a page is sent for; empty = not sent."""
    reasons: list[str] = []
    if own_from and confidence is not None and confidence < LOW_CONFIDENCE_BELOW:
        reasons.append("D1 low_confidence")
    picked = selected_kv(kv_rows)
    if position in CONTINUATION_POSITIONS and picked and own_from == picked["iso"]:
        score, model = picked.get("score"), picked.get("model_score")
        if score is not None and model is not None and score * model < WEAK_CONTINUATION_BELOW:
            reasons.append("D2 weak_continuation")
    if position in CONTINUATION_POSITIONS and own_from and document_date and own_from != document_date:
        reasons.append("D3 differs_from_first")
    if position in OPENING_POSITIONS and not own_from and visit_document:
        reasons.append("D4 first_page_no_dos")
    if len(kv_dates(kv_rows)) >= 2 and (confidence is None or confidence < WEAK_PICK_BELOW):
        reasons.append("D5 several_dates")
    return reasons


def member_cases(*, name: Any, dob: Any, confidence: Optional[float], name_rows: list[dict[str, Any]]) -> list[str]:
    """The member reasons (M1-M2) a page is sent for; empty = not sent."""
    reasons: list[str] = []
    if (name or dob) and confidence is not None and confidence < LOW_CONFIDENCE_BELOW:
        reasons.append("M1 low_confidence")
    if len(kv_names(name_rows)) >= 2:
        reasons.append("M2 several_names")
    return reasons


def name_on_page(name: str, text: str) -> bool:
    """Every word of the LLM's name is on the page (it may not invent one)."""
    words = re.findall(r"[a-z]+", (name or "").casefold())
    page = set(re.findall(r"[a-z]+", (text or "").casefold()))
    return bool(words) and all(w in page for w in words if len(w) > 1)


# --- provider signature (2026-12-05, user) -----------------------------------------------------
# P1 credentials_no_signature  Key/Value Extract accepted provider credentials outside the page header
#                              (a signing line, not "Provider: Dr X, MD" at the top) but counted no signature
# P2 note_end_unsigned          the note-end page of a Progress Note document (continuity.pn_sections:
#                              the signed page, else its last page) has no signature
# P3 low_confidence             a signature was found with confidence under 0.50
# P4 handwritten_unused         the handwritten-signature detector found a signer that was not used


def provider_cases(*, signature: dict[str, Any], credential_rows: list[dict[str, Any]],
                   esig_rows: list[dict[str, Any]], note_end: bool) -> list[str]:
    """The provider-signature reasons (P1-P4) a page is sent for; empty = not sent."""
    reasons: list[str] = []
    signed = bool(signature.get("signature_present"))
    if not signed and any(row.get("accepted") and row.get("value") and "header" not in str(row.get("region") or "")
                          for row in credential_rows or []):
        reasons.append("P1 credentials_no_signature")
    if not signed and note_end:
        reasons.append("P2 note_end_unsigned")
    conf = number(signature.get("confidence"))
    if signed and conf is not None and conf < LOW_CONFIDENCE_BELOW:
        reasons.append("P3 low_confidence")
    if not signed and any(str(row.get("source") or "").startswith("handwritten") and row.get("accepted")
                          for row in esig_rows or []):
        reasons.append("P4 handwritten_unused")
    return reasons
