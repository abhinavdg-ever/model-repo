"""Progress Note sections: Note / Additional and the note-end page (2026-12-05, user).

A Progress Note document has a first, middle and last page, but the provider's signature is not
always on the last page: after the signature, more pages of the same encounter may follow (results,
orders, instructions, attachments). They stay in the encounter's document but are Additional. So
inside a Progress Note document every page is one of:

* ``note``       -- the note itself, from its first page through the note-end page;
* ``additional`` -- the pages after the note-end page.

The note-end page (``is_note_end``) is the page the provider signs the note on. Pages are read in
order and the first page that meets the strongest tier wins:

====================================  ==========  =====================================================
reason                                confidence  the page
====================================  ==========  =====================================================
``signature_after_plan``              0.95        a provider signature at the end of its text, with
                                                  Assessment / Plan on it or an earlier page
``signature_before_section_after_plan`` 0.90      a provider signature followed on the same page by an
                                                  additional section (Additional Documentation,
                                                  Results, Orders ...), Assessment / Plan seen
``signature``                         0.85        a provider signature at the end, no Assessment / Plan
``signature_before_section``          --          a signature before an additional section, no A / P:
                                                  read, but no longer decides (2026-12-07, below)
``next_page_opens_additional``        0.75        the next page opens on an additional heading
``page_n_of_n``                       0.75        printed "page N of N" while pages follow
``fallback_last_page``                0.50        none of the above: the document's last page, flagged
                                                  for review ("unsigned note")
====================================  ==========  =====================================================

Signatures are the ones continuity already reads (``PageInput.signed_in_tail``: the end-of-note
provider signature, LLM assist's answer where it ran). A signature in the middle of the page, in the
header or inside a result block does not count, and neither does a patient's, guardian's or
witness's signature with no provider marker beside it.

2026-12-07 (the 25 continuity charts, 105 labelled note documents): a signature before a section
with no Assessment / Plan seen picked the wrong page 12 times in 19 (a result's or order's sign-off
mid-page), so it no longer decides: the rules' exact note end went from 85 to 96 documents of 105.
It stays a signal the note-end model reads. Where the rules are not tier 1 the note-end model
(``ml/note_end.py``, when on disk) picks the page instead: ``note_end_reason`` is then ``model`` and the
confidence the model's probability (under 0.5 is flagged for review); where both pick the same page the
rules' reason stays.

2026-12-07 (user): Operative Notes too ("this will be needed for Operative Notes too";
``note_section_families`` in continuity_canon.json). In an Operative Note the operative body
(Procedure performed, Findings, Post-operative diagnosis, Estimated blood loss ...) stands where a
Progress Note's Assessment / Plan does; the surgeon's end-of-note signature then ends it. The note-end
model was trained on Progress Notes only, so it reads Operative Notes as it reads them.

Other documents get no section (NULL, shown "Not Applicable"). Positions (first / continue / last)
do not change. The document's Final DOS is taken from its Note pages only.
"""
from __future__ import annotations

import re
from typing import Any, Optional, Sequence

NOTE, ADDITIONAL = "note", "additional"

# reason -> confidence (the table above).
CONFIDENCE = {
    "signature_after_plan": 0.95,
    "signature_before_section_after_plan": 0.90,
    "signature": 0.85,
    "signature_before_section": 0.80,
    "next_page_opens_additional": 0.75,
    "page_n_of_n": 0.75,
    "fallback_last_page": 0.50,
}
# Tiers, strongest first: within a tier the earliest page wins.
TIERS = (
    ("signature_after_plan", "signature_before_section_after_plan"),
    ("signature",),
    ("next_page_opens_additional", "page_n_of_n"),
)
FALLBACK = "fallback_last_page"
UNSIGNED_NOTE = "unsigned note: no provider signature found, the last page is taken as the note end"

_PLAN = re.compile(r"\b(?:assessment|impression|plan)\b", re.IGNORECASE)
_PLAN_LINE = re.compile(
    r"^\s*(?:assessment(?:\s*(?:and|&|/)\s*plan)?|a\s*/\s*p|impression(?:\s*(?:and|&|/)\s*plan)?|plan(?:\s+of\s+care)?)"
    r"\s*[:\-]?\s*$|^\s*(?:assessment|plan|a\s*/\s*p)\s*:", re.IGNORECASE | re.MULTILINE)
_OTHER_SIGNER = re.compile(
    r"\b(?:patient|guardian|parent|witness|representative|legal\s+rep\w*|caregiver|responsible\s+party)"
    r"(?:'s)?\s+(?:signature|signed|sign)\b|\bsignature\s+of\s+(?:the\s+)?(?:patient|guardian|parent|witness)\b",
    re.IGNORECASE)
_PROVIDER_MARK = re.compile(
    r"electronically\s+signed|digitally\s+signed|provider\s+signature|physician\s+signature|"
    r"signed\s+by\b|authenticated\s+by\b|\b(?:MD|DO|NP|PA-?C|APRN|FNP|DNP|ARNP|CNM)\b", re.IGNORECASE)
TAIL_LINES = 10
OPERATIVE_NOTE = "operative note"
# An Operative Note's body, its Assessment / Plan (2026-12-07).
_OPERATIVE_BODY = re.compile(
    r"\b(?:procedures?\s+performed|description\s+of\s+(?:the\s+)?(?:procedure|operation)|operative\s+"
    r"(?:report|findings|procedure|technique|description)|findings|post-?\s*op(?:erative)?\s+diagnos[ie]s|"
    r"estimated\s+blood\s+loss|\bEBL\b|specimens?|complications)\b", re.IGNORECASE)


def is_progress_note(family: Optional[str], families: Sequence[str] = ("Progress Note",)) -> bool:
    return (family or "").strip().casefold() in {f.casefold() for f in families}


def has_plan(page: Any, family: Optional[str] = None) -> bool:
    """Assessment / Plan on the page: a section heading (stage 6 / kv_extract) or a heading line. In an
    Operative Note, its operative body (2026-12-07)."""
    operative = (family or "").strip().casefold() == OPERATIVE_NOTE
    for header in getattr(page, "section_headers", None) or ():
        name = str((header or {}).get("matched_canonical") or (header or {}).get("text") or "")
        if _PLAN.search(name) or (operative and _OPERATIVE_BODY.search(name)):
            return True
    text = getattr(page, "text", "") or ""
    return bool(_PLAN_LINE.search(text)) or (operative and bool(_OPERATIVE_BODY.search(text)))


def other_signer_only(text: str) -> bool:
    """The page's closing lines name a patient / guardian / witness signature and no provider."""
    tail = "\n".join([line for line in (text or "").splitlines() if line.strip()][-TAIL_LINES:])
    return bool(_OTHER_SIGNER.search(tail)) and not _PROVIDER_MARK.search(tail)


def _kinds(text: str) -> dict[str, Any]:
    try:
        from modules.continuity.ml.clues import signature_kinds

        return signature_kinds(text or "")
    except Exception:  # noqa: BLE001 - a missing canon must not stop continuity
        return {}


def page_signals(page: Any, nxt: Optional[Any], plan_seen: bool) -> list[str]:
    """Every note-end reason the page meets (strongest first)."""
    text = getattr(page, "text", "") or ""
    out: list[str] = []
    provider = not other_signer_only(text)
    kinds = _kinds(text)
    if getattr(page, "signed_in_tail", False) and provider:
        out.append("signature_after_plan" if plan_seen else "signature")
    if kinds.get("sig_before_section") and provider:
        out.append("signature_before_section_after_plan" if plan_seen else "signature_before_section")
    if nxt is not None:
        if _kinds(getattr(nxt, "text", "") or "").get("opens_section"):
            out.append("next_page_opens_additional")
        printed = getattr(page, "printed", None)
        if printed and printed[0] == printed[1]:
            out.append("page_n_of_n")
    return out


def note_end(pages: Sequence[Any], family: Optional[str] = None) -> tuple[int, str]:
    """(index of the note-end page among ``pages``, reason). ``pages``: the document's content pages
    in order; ``family``: the document's type (Operative Note reads its operative body as the plan)."""
    found: dict[str, int] = {}
    plan_seen = False
    for k, page in enumerate(pages):
        plan_seen = plan_seen or has_plan(page, family)
        nxt = pages[k + 1] if k + 1 < len(pages) else None
        for reason in page_signals(page, nxt, plan_seen):
            found.setdefault(reason, k)
    for tier in TIERS:
        hits = [(found[r], r) for r in tier if r in found]
        if hits:
            k, reason = min(hits)
            return k, reason
    return len(pages) - 1, FALLBACK


MODEL_REASONS = ("model",)
MODEL_REVIEW_BELOW = 0.5  # the model's pick under this probability is flagged for review, as an unsigned note


def _decide(doc_pages: Sequence[Any], rule_k: int, rule_reason: str) -> tuple[int, str, Optional[float]]:
    """The note-end model's hybrid decision (ml/note_end.py); the rules alone when it is missing."""
    try:
        from modules.continuity.ml import note_end as model

        return model.decide(doc_pages, rule_k, rule_reason)
    except Exception:  # noqa: BLE001 - the model must never stop continuity
        return rule_k, rule_reason, None


def apply(rows: list[dict[str, Any]], pages: Sequence[Any],
          families: Sequence[str] = ("Progress Note", "Operative Note")) -> dict[str, Any]:
    """Set ``pn_section``, ``is_note_end``, ``note_end_reason``, ``note_end_confidence`` and
    ``in_progress_note`` on continuity's rows (``engine.assign`` order = ``pages`` order), and the
    Progress Note documents' Final DOS from their Note pages. Returns a summary per document."""
    for row in rows:
        row.update(pn_section=None, is_note_end=False, note_end_reason=None, note_end_confidence=None,
                   in_progress_note=False)
    docs: dict[Any, list[int]] = {}
    for i, row in enumerate(rows):
        if row.get("segment_kind") == "main" and row.get("document_seq") is not None:
            docs.setdefault(row["document_seq"], []).append(i)
    summary: list[dict[str, Any]] = []
    for doc, members in docs.items():
        content = [i for i in members if getattr(pages[i], "kind", "main") == "main"]
        if not content:
            continue
        family = rows[content[0]].get("final_page_type") or getattr(pages[content[0]], "page_type", "")
        if not is_progress_note(family, families):
            continue
        doc_pages = [pages[i] for i in content]
        rule_k, rule_reason = note_end(doc_pages, family)
        k, reason, prob = _decide(doc_pages, rule_k, rule_reason)
        # 2026-12-13 (user: "Progress Note Signature Page can't become Superbill or non codable types";
        # 52759284_47616517 page 8): a superbill joined to its visit is never the note end -- the page before it
        # is, and the superbill is Additional.
        from modules.continuity.engine import is_superbill

        while k > 0 and is_superbill(doc_pages[k]):
            k -= 1
        end_index = content[k]
        confidence = CONFIDENCE.get(reason) if reason in CONFIDENCE else round(float(prob or 0.0), 4)
        for i in members:
            row = rows[i]
            row["in_progress_note"] = True
            row["pn_section"] = NOTE if i <= end_index else ADDITIONAL
        end_row = rows[end_index]
        end_row.update(is_note_end=True, note_end_reason=reason, note_end_confidence=confidence)
        if reason == FALLBACK or (reason in MODEL_REASONS and confidence < MODEL_REVIEW_BELOW):
            end_row["review_required"] = True
            end_row["evidence"] = f"{end_row['evidence']}; {UNSIGNED_NOTE}" if end_row.get("evidence") else UNSIGNED_NOTE
        # The document's Final DOS from its Note pages (the first dated one).
        note_pages = [i for i in content if i <= end_index]
        dated = next((i for i in note_pages if getattr(pages[i], "dos_from", "")), None)
        if dated is not None:
            dos_from = pages[dated].dos_from
            dos_to = getattr(pages[dated], "dos_to", "") or dos_from
            for i in content:
                rows[i]["final_dos_from"], rows[i]["final_dos_to"] = dos_from, dos_to
        summary.append({
            "document": doc,
            "note_end_page": getattr(pages[end_index], "page_number", None),
            "note_end_reason": reason,
            "note_end_confidence": confidence,
            "rule_reason": rule_reason,
            "note_pages": len([i for i in members if i <= end_index]),
            "additional_pages": len([i for i in members if i > end_index]),
        })
    return {"documents": summary, "note_end_model": _model_status()}


def _model_status() -> dict[str, Any]:
    try:
        from modules.continuity.ml import note_end as model

        return model.status()
    except Exception as exc:  # noqa: BLE001
        return {"ready": False, "reason": str(exc)[:200]}


def sections_by_page(rows: Sequence[dict[str, Any]]) -> dict[Any, dict[str, Any]]:
    """page_id -> {pn_section, is_note_end, note_end_reason, note_end_confidence} for rows with one."""
    return {
        row["page_id"]: {k: row.get(k) for k in ("pn_section", "is_note_end", "note_end_reason", "note_end_confidence")}
        for row in rows if row.get("pn_section")
    }
