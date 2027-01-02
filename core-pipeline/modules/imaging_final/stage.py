"""Stage: Final values → ``imaging_final`` and ``imaging/<chart>_final.csv``.

The last stage. It reads every stage's stored output and writes, per page, the
value a reviewer should take as final, so review-ui and reports read Finals
from one place instead of re-deriving them.

Most Finals are the page's own value. Three are decided across a document:

* **Page type** (with model type, codability): every page of a continuity
  document takes its first page's page type —
  ``page_classify.arbitration.decide_final`` (a confidence-weighted vote only
  when the first page is Unknown). The sub-type can differ: a page whose own
  type differs is re-placed under the document's L1 (a Lab Report page inside a
  Progress Note: Progress Note / Lab and Imaging Results; ``final_placement``).
  ``page_type_source`` is page / continuation / embedded, and
  ``continuation_rule`` names the rule.
* **Date of service** (2026-12-04, user; ``final_dos.py``): the page's own (Extracted) DOS or
  none; a weak selected Key/Value Extract date on a continuation page is none; the document's
  first dated page's date (``continuity.engine.document_finals``) only cuts the confidence where
  it differs. **Encounter type**: the document's first page's.

Blank and junk pages belong to no document and keep their own values. A
duplicate page is skipped by every stage after blank/junk, so it takes the
content values of the page it duplicates (``COPIED_FROM_REFERENCE``):
``page_type_source`` / ``dos_source`` = duplicate and ``duplicate_of_page_id``
names that page. A copied page continuity's duplicate check made a Main page again
("duplicate content") fills the values it has none of from that page.

Confidences (2026-11-14, docs/specials/CONFIDENCE_LOGIC.md section 12, ``final_confidences``):
the anchor page keeps its own; a value carried from it reads anchor x 0.90; a page rules 7 / 8
re-placed reads flipped; member name / DOB / ID are three keys.
"""
from __future__ import annotations

import json
import logging
from dataclasses import replace
from datetime import date
from typing import Any, Optional

from common.db import (
    IMAGING_FINAL_COLUMNS,
    connect,
    get_blank_junk_final,
    get_continuity_map,
    get_dos_map,
    get_encounter_map,
    get_member_extraction_map,
    get_page_classification_map,
    get_provider_signature_map,
    get_quality_map,
    get_sequencing_map,
    upsert_imaging_final,
)
from common.db.paths import imaging_csv, write_csv
from apps.worker.stages._support import (
    INVOICE_DECIDED_BY, INVOICE_PAGE_SUBTYPE, INVOICE_PAGE_TYPE, SIGNATURE_LOG_DECIDED_BY, SIGNATURE_LOG_PAGE_SUBTYPE,
    SIGNATURE_LOG_PAGE_TYPE, blank_junk_weights, mark_completed, stage_run,
)
from modules import confidence as conf
from modules.continuity.engine import document_finals
from modules.imaging_final.final_dos import encounter_first_only, final_dos, selected_kv_dos
from modules.page_classify import result as page_result
from modules.page_classify.type_specialty import fixed_specialty
from modules.page_classify.arbitration import FinalPage, decide_final, note_sections, packets, path_of
from modules.non_codable_credentials import only_non_codable
from modules.page_classify.taxonomy import CATEGORY

logger = logging.getLogger(__name__)

STAGE = "imaging_final"

DEFAULT_SPECIALTY = "General"  # 2026-10-25 (user): never Unknown
# 2026-11-01 (user): a specialty is given only to a page whose Final L1 is one of these;
# every other page has none.
SPECIALTY_FAMILIES = frozenset({
    "Progress Note", "Lab Report", "Discharge Summary", "Operative Note", "Procedure Note",
})


def _document_signature(page_ids, signatures: dict[int, dict[str, Any]]) -> dict[str, Any]:
    """Every credential of a document's pages as one signature row (for only_non_codable)."""
    credentials, signers = [], []
    for pid in page_ids:
        row = signatures.get(pid) or {}
        if row.get("provider_credentials"):
            credentials.append(str(row["provider_credentials"]))
        signers.extend(s for s in row.get("signers") or [] if isinstance(s, dict))
    return {"provider_credentials": ", ".join(credentials), "signers": signers}


def has_specialty(page_type: Optional[str], page_subtype: Optional[str] = None) -> bool:
    """True when the Final page type's L1 is one that carries a specialty."""
    return path_of(page_type, page_subtype)[0] in SPECIALTY_FAMILIES

# The reason a "Copy of N" page carries (blank / junk, or continuity's date-of-service block:
# modules/continuity/duplicates.py CONTENT_MARK, DOS_NOTE).
CONTENT_MARK = "duplicate_content_of_page_id:"
DOS_NOTE = "blocked by date of service"

FINAL_COLS = ["chart_name", "page_name", "page_number",
              *(c for c in IMAGING_FINAL_COLUMNS if c != "readability_rule")]

# What a duplicate page takes from the page it duplicates. Every stage after
# blank/junk skips duplicates, so these are empty on the duplicate itself. It
# keeps its own image values (quality, orientation), its blank/junk flag and
# its position (``seq``).
COPIED_FROM_REFERENCE = (
    "member_name", "member_dob", "member_id",
    "document_seq",
    "page_type", "page_subtype", "specialty", "model_type", "codability", "classification_category",
    "continuation_rule", "needs_review",
    "dos_from", "dos_to",
    "encounter_type", "provider_name", "provider_credentials", "signers", "provider_version",
    "provider_confidence", "signature_present",
)


def take_original(row: dict[str, Any], reference: dict[str, Any], original: int) -> None:
    """A duplicate page's Final values: its original's content values and their confidences; its own
    blank / junk verdict and image values stay. 2026-12-09 (user: "its anchor page has Yes - copy that
    from anchor page too"): the signature too -- the anchor's Final signature, after the one signature
    per encounter rule (encounter_signature.apply runs first)."""
    row.update({key: reference[key] for key in COPIED_FROM_REFERENCE})
    row["page_type_source"] = "duplicate" if reference["page_type"] else None
    row["dos_source"] = "duplicate" if reference["dos_from"] else None
    row["duplicate_of_page_id"] = original
    own_values = {k: v for k, v in (row.get("confidences") or {}).items() if k in ("blank_junk", "handwriting")}
    row["confidences"] = {**(reference.get("confidences") or {}), **own_values}


def fill_from_original(row: dict[str, Any], reference: dict[str, Any], dos_blocked: bool) -> None:
    """A "Copy of N" page (a Main page): the values it has none of are its original's. A copy the
    date-of-service block stopped keeps its own document's DOS; its signature is always its own
    (encounter_signature kept or cleared it, 2026-12-07)."""
    from modules.imaging_final import encounter_signature

    for key in COPIED_FROM_REFERENCE:
        if dos_blocked and key in ("dos_from", "dos_to"):
            continue
        if key in encounter_signature.SIGNATURE_KEYS or key == "document_seq":
            continue
        if row.get(key) in (None, "", []):
            row[key] = reference[key]


def readability_llm(quality_row: dict[str, Any]) -> dict[str, Any]:
    """The LLM stage's readability answer (``quality_detail.readability_llm``, method llm), else {}."""
    detail = (quality_row or {}).get("quality_detail")
    if isinstance(detail, str):
        try:
            detail = json.loads(detail)
        except ValueError:
            detail = None
    found = (detail or {}).get("readability_llm") if isinstance(detail, dict) else None
    if not isinstance(found, dict) or found.get("method") != "llm" or not isinstance(found.get("is_readable"), bool):
        return {}
    return {k: found[k] for k in ("is_readable", "confidence") if k in found}


def _iso(value: Any) -> Optional[str]:
    if isinstance(value, date):
        return value.isoformat()
    return str(value) if value else None


def _raw_member(member: dict[str, Any]) -> dict[str, Any]:
    """The member row as Extracted wrote it (before Extracted (LLM assist) replaced name / DOB), to
    read the field confidences from the key/value rows they came from."""
    if "extracted_name_raw" not in member:
        return member
    return {**member, "extracted_name": member.get("extracted_name_raw"), "extracted_dob": member.get("extracted_dob_raw")}


def _with_llm_member(fields: Optional[dict[str, Optional[float]]], member: dict[str, Any],
                     changed: Optional[set[str]]) -> Optional[dict[str, Optional[float]]]:
    """A member field the LLM changed takes the LLM-assist confidence (2026-12-05)."""
    if not changed or fields is None:
        return fields
    llm = _number(member.get("llm_confidence"))
    return {**fields, **{f: llm for f in changed if llm is not None}}


def _visit_setting(setting: Any) -> Optional[str]:
    """The encounter type Final shows: blank for a document encounter type does not apply
    to (2026-11-02, user: only Progress, Procedure and Operative Notes carry one)."""
    return None if not setting or setting == "not_applicable" else setting


def _number(value: Any) -> Optional[float]:
    return None if value is None else float(value)


def _signatures(rows: dict[int, dict[str, Any]]) -> dict[int, dict[str, Any]]:
    """Provider name, credentials, signers, signature and rule version per page_id, from
    provider_signature_results (written by kv_extract; never the staging)."""
    out: dict[int, dict[str, Any]] = {}
    for page_id, row in rows.items():
        signers = row.get("signers")
        if isinstance(signers, str):
            try:
                signers = json.loads(signers)
            except ValueError:
                signers = None
        from modules.names import trim_provider_name, trim_signers

        out[page_id] = {
            "signature_present": bool(row.get("signature_present")),
            # Without stray marks at either end ("→ Sameera T Raza"), 2026-10-28.
            # Role words out ("Legal Authenticator", "Signing Authority"), 2026-11-01.
            "provider_name": trim_provider_name(row.get("provider_name")) or None,
            "provider_credentials": row.get("provider_credentials") or None,
            "signers": trim_signers(signers) or None,
            "provider_version": row.get("provider_version"),
            "provider_confidence": row.get("confidence"),
        }
    return out


# 2026-11-24 (user) rule undone 2026-12-03 (user): no signature is dropped. In a Progress Note
# document a middle page's signature (not the first page, the last page, nor the last page that is
# not short) reads x MIDDLE_SIGNATURE_FACTOR.
MIDDLE_SIGNATURE_FACTOR = 0.90


def progress_note_signatures(signatures: dict[int, dict[str, Any]], documents: dict[int, list[int]],
                             verdicts: dict[int, Any], short: frozenset[int] | set[int] = frozenset(),
                             sections: Optional[dict[int, dict[str, Any]]] = None,
                             ) -> dict[int, dict[str, Any]]:
    """2026-12-03 (user): in a Progress Note document of three pages or more, the first page, the
    last page and the last page that is not short keep their signature's confidence; every other
    page's reads x MIDDLE_SIGNATURE_FACTOR. Nothing is dropped; other documents are unchanged.
    provider_signature_results keeps every signature as extracted.

    2026-12-05 (user): when continuity found the note-end page (``sections``: page id -> its
    continuity row, ``pn_section`` / ``is_note_end``), the note's signature is the note-end page's:
    the first page and the note-end page keep theirs, the Note pages between read x the factor, and
    the Additional pages after it (attachments, signed by their own authors) keep theirs."""
    out = dict(signatures)
    sections = sections or {}
    for pages in documents.values():
        if len(pages) < 3:
            continue
        first = verdicts.get(pages[0])
        if first is None or path_of(first.page_type, first.page_subtype)[0] != "Progress Note":
            continue
        end = next((pid for pid in pages if (sections.get(pid) or {}).get("is_note_end")), None)
        if end is not None:
            for page_id in pages[1:pages.index(end)]:
                row = signatures.get(page_id) or {}
                if row.get("provider_confidence") is None:
                    continue
                out[page_id] = {**row, "provider_confidence": round(
                    float(row["provider_confidence"]) * MIDDLE_SIGNATURE_FACTOR, 4)}
            continue
        last_full = next((pid for pid in reversed(pages) if pid not in short), None)
        for page_id in pages[1:-1]:
            row = signatures.get(page_id) or {}
            if page_id == last_full or row.get("provider_confidence") is None:
                continue
            out[page_id] = {**row, "provider_confidence": round(
                float(row["provider_confidence"]) * MIDDLE_SIGNATURE_FACTOR, 4)}
    return out


def _documents(
    pages: list[dict[str, Any]],
    continuity: dict[int, dict[str, Any]],
    junk: frozenset[int] = frozenset(),
) -> dict[int, list[int]]:
    """Document number → its content page ids in order. Junk pages share the numbering
    (junk groups, and a single junk page inside a document) but keep their own values."""
    documents: dict[int, list[tuple[int, int]]] = {}
    for page in pages:
        row = continuity.get(page["id"])
        if page["id"] in junk:
            continue
        if row and row.get("document_seq") is not None:
            documents.setdefault(int(row["document_seq"]), []).append(
                (int(row.get("seq") or 0), page["id"])
            )
    return {doc: [pid for _, pid in sorted(members)] for doc, members in documents.items()}


def _progress_note_always_codable() -> bool:
    """page_final_rules.json ``progress_note_always_codable.enabled`` (2026-12-13, user; on)."""
    from modules.imaging_final.pn_subtype import _RULES

    got = (_RULES.get() or {}).get("progress_note_always_codable")
    return bool(got.get("enabled", True)) if isinstance(got, dict) else True


def encounter_specialties(
    documents: dict[int, list[int]], classification: dict[int, dict[str, Any]]
) -> dict[int, str]:
    """Page id -> its encounter's specialty: only the first page of the document decides
    (2026-10-25, user), and every page takes it, so it never changes midway. A first
    page with none (or Unknown / Others) gives General."""
    out: dict[int, str] = {}
    for document_pages in documents.values():
        if not document_pages:
            continue
        first = page_result.stored(classification.get(document_pages[0]) or {}).get("specialty")
        found = first if first and first not in ("Unknown", "Others") else DEFAULT_SPECIALTY
        for pid in document_pages:
            out[pid] = found
    return out


MEMBER_CONFIDENCE_KEYS = {"name": "member_name", "dob": "member_dob", "member_id": "member_id"}


def _own_or_carried(page_id: int, anchor: Optional[int], value: Optional[float]) -> Optional[float]:
    """The anchor page keeps its own confidence; a page that took the value from it carries
    anchor x ``carried_factor`` (2026-11-14, user: CONFIDENCE_LOGIC.md 12.1 rule 6)."""
    if value is None:
        return None
    return value if anchor is None or anchor == page_id else conf.carried(value)


def final_confidences(
    page_id: int,
    *,
    page_type: Optional[str],
    decider: int,
    type_pages: list[int],
    specialty_page: Optional[int],
    dos_page: Optional[int],
    encounter_page: int,
    classification: dict[int, dict[str, Any]],
    dos: dict[int, dict[str, Any]],
    encounters: dict[int, dict[str, Any]],
    members: dict[int, dict[str, Any]],
    provider_confidence: Optional[float],
    blank_junk: dict[int, dict[str, Any]],
    quality: dict[int, dict[str, Any]],
    replaced: bool = False,
    replaced_into_others: bool = False,
    join: Optional[float] = None,
    member_fields: Optional[dict[str, Optional[float]]] = None,
    member_raw: Optional[dict[str, tuple[Optional[float], str]]] = None,
) -> dict[str, Any]:
    """Each Final value's confidence (2026-11-14, user; CONFIDENCE_LOGIC.md section 12),
    from the page that decided it (the anchor): the anchor keeps its own; every other page
    of the document carries the anchor's x ``carried_factor`` (0.90). Page type and
    codability from the page whose type the document took (``decider``); 2026-12-06: a page of the
    same family reads min(anchor x 0.90, own), a page re-placed under the document's L1
    (``replaced``: a lab page inside a Progress Note) join x own (into Others: join x min(own,
    0.50)), ``confidence.final_page_type``. Specialty and encounter type from the encounter's first page; DOS
    from the document's dated page (none for a default date). Member name, DOB and member ID
    each their own (``member_fields``; a row without them: the page's single member
    confidence for each value it has). Provider, blank / junk and handwriting from the page
    itself (blank / junk: every page's verdict, Main too). Values with no confidence are
    left out."""
    out: dict[str, Optional[float]] = {}
    if page_type:
        # 2026-12-06 (user; Overview stage 12): anchor its own; same family min(anchor x 0.90, own);
        # re-placed with a mapped sub-type join x own (<= 0.85, >= 0.30); re-placed into Others
        # join x min(own, 0.50) (>= 0.30). Codability follows the page type.
        anchor = _number((classification.get(decider) or {}).get("confidence"))
        own = _number((classification.get(page_id) or {}).get("confidence"))
        placement = ("others" if replaced and replaced_into_others else "mapped" if replaced
                     else "anchor" if decider == page_id else "same_family")
        out["page_type"] = conf.final_page_type(own=own, anchor=anchor, placement=placement, join=join)
        out["codability"] = out["page_type"]
    if specialty_page is not None:
        out["specialty"] = _own_or_carried(
            page_id, specialty_page,
            _number(page_result.stored(classification.get(specialty_page) or {}).get("specialty_confidence")))
    # 2026-12-01 (user): a DOS or encounter type not found reads not_found (0.90).
    if dos_page is not None:
        out["dos"] = _own_or_carried(page_id, dos_page, _number((dos.get(dos_page) or {}).get("confidence")))
    else:
        out["dos"] = conf.not_found()
    encounter = encounters.get(encounter_page) or {}
    out["encounter_type"] = (
        _own_or_carried(page_id, encounter_page, _number(encounter.get("confidence")))
        if _visit_setting(encounter.get("encounter_type")) else conf.not_found()
    )
    member = members.get(page_id) or {}
    if member_fields is None:
        # No extraction staging to read the fields' own confidences from: the row's one value
        # for each identifier it has.
        single = _number(member.get("confidence"))
        # 2026-11-23 (user): a field not found reads member_not_found (0.90 since 2026-12-01).
        member_fields = {
            field: single if member.get(column) not in (None, "") else (conf.member_not_found() if member else None)
            for field, column in (("name", "extracted_name"), ("dob", "extracted_dob"),
                                  ("member_id", "extracted_member_id"))
        }
    for field, key in MEMBER_CONFIDENCE_KEYS.items():
        out[key] = member_fields.get(field)
    out["provider"] = provider_confidence
    # Every page's verdict, Main included: a page kept Main on a weak verdict is flagged too.
    out["blank_junk"] = _number((blank_junk.get(page_id) or {}).get("confidence"))
    out["handwriting"] = _number((quality.get(page_id) or {}).get("hw_confidence"))
    # 2026-11-19 (user): no Final confidence below the floor (0.20), whichever stage gave it.
    final: dict[str, Any] = {k: conf.at_least_floor(v) for k, v in out.items() if v is not None}
    if member_raw:
        # 2026-11-23: each member field's raw value and source, so the calibration is refitted on
        # raw scores (modules/member/calibration.py). Not a number: readers that take numbers skip it.
        final["member_raw"] = {key: {"raw": member_raw[field][0], "source": member_raw[field][1]}
                               for field, key in MEMBER_CONFIDENCE_KEYS.items()
                               if field in member_raw and field != "member_id"}
    return final


def _anchor(type_pages: list[int], page_type: Optional[str], page_subtype: Optional[str],
            classification: dict[int, dict[str, Any]]) -> int:
    """The page the document's Final page type came from: its first page of that L1."""
    l1 = path_of(page_type, page_subtype)[0]
    return next((pid for pid in type_pages if page_result.family_of(classification.get(pid) or {}) == l1), type_pages[0])


def review_fields(confidences: dict[str, float]) -> list[str]:
    """The Final values below the review line."""
    return sorted(k for k, v in confidences.items()
                  if isinstance(v, (int, float)) and not isinstance(v, bool) and conf.needs_review(v))


SHORT_PAGE = "short_page"


def short_pages(chart_name: str) -> set[str]:
    """2026-12-02 (user): the page names blank / junk pass 2 judged as short pages
    (staging/blank_junk.json pass_2.short_page); none when the file cannot be read."""
    import json

    from modules.blank_junk.stage import votes_path

    try:
        pages = json.loads(votes_path(chart_name).read_text(encoding="utf-8")).get("pages") or {}
    except (OSError, ValueError, AttributeError):
        return set()
    return {name for name, page in pages.items()
            if isinstance(page, dict) and isinstance(page.get("pass_2"), dict) and page["pass_2"].get("short_page")}


SHORT_CARRY = "short_page_carry"


def carry_short_pages(rows: dict[int, dict[str, Any]], pages: list[dict[str, Any]], short_names: set[str],
                      classification: dict[int, dict[str, Any]]) -> int:
    """2026-12-15 (user): each short page kept Main takes the previous Main page's Final page type, sub-type and
    codability -- only inside its own continuity document (2026-12-16, user: "Progress Note becoming Procedure Note
    across encounters", 52745472_45728400 p5): a short page that starts a document keeps its own type, so a run of
    short pages no longer carries one encounter's type into the next. Returns the pages changed."""
    changed = 0
    previous: Optional[dict[str, Any]] = None
    for page in sorted(pages, key=lambda p: (int(p.get("page_number") or 0), p["id"])):
        row = rows.get(page["id"])
        if row is None or str(row.get("blank_junk_flag") or "") in ("blank", "junk", "duplicate"):
            continue
        kind = classification.get(page["id"]) or {}
        own_kind = kind.get("decided_by") in (INVOICE_DECIDED_BY, SIGNATURE_LOG_DECIDED_BY)
        same_document = previous is not None and previous.get("document_seq") == row.get("document_seq")
        # 2026-12-21 (user: "Invoice pages have no continue logic"): nothing is carried from an Invoice page.
        from_invoice = previous is not None and str(previous.get("page_type") or "") == INVOICE_PAGE_TYPE
        if (page["page_name"] in short_names and previous is not None and same_document and not own_kind
                and not from_invoice and previous.get("page_type")):
            from apps.worker.stages._support import not_invoice

            subtype = previous.get("page_subtype")
            # 2026-12-21 (user): an Invoice page's type is not carried as Invoice (Billing & Invoices).
            carried_type, subtype = not_invoice(previous.get("page_type"), subtype)
            new = {"page_type": carried_type,
                   "page_subtype": "Others" if str(subtype or "").casefold() == "signature" else subtype,
                   "codability": previous.get("codability"),
                   "classification_category": previous.get("classification_category")}
            if any(row.get(k) != v for k, v in new.items()):
                row.update(new)
                # page_type_source is limited by the schema's CHECK: "continuation", the reason in continuation_rule.
                row["page_type_source"] = "continuation"
                row["continuation_rule"] = SHORT_CARRY
                changed += 1
        previous = row
    return changed


def page_texts(conn: Any, chart_id: int, pages: list[dict[str, Any]], quality: dict[int, Any]) -> dict[int, str]:
    """Each page's best OCR text (Final 2, Final 1, then Tesseract), for note_sections."""
    from common.db import get_ocr_contents, get_ocr_texts
    from apps.worker.stages._support import best_page_text

    prelim = get_ocr_texts(conn, chart_id, "tesseract")
    final1 = get_ocr_contents(conn, chart_id, "docling")  # 2026-12-26 (memory): text only
    final2 = get_ocr_contents(conn, chart_id, "azuredocintel")
    return {
        page["id"]: best_page_text(final2=final2.get(page["id"]), final1=final1.get(page["id"]),
                                   prelim=prelim.get(page["id"]), quality_row=quality.get(page["id"]))
        for page in pages
    }


def _final_page(page_id: int, kind: dict[str, Any], link: dict[str, Any], *,
                text: Optional[str] = None, signed: bool = False, weight: Optional[float] = None) -> FinalPage:
    return FinalPage(
        page_id=page_id,
        page_type=kind.get("page_type"),
        page_subtype=kind.get("page_subtype"),
        family=page_result.family_of(kind) or None,
        names=page_result.names_of(kind),
        l2=page_result.l2_of(kind),
        under_l1=page_result.under_l1_of(kind),
        category=kind.get("classification_category"),
        codeability_rule=page_result.stored(kind).get("codeability_rule"),
        title_l1=page_result.title_of(kind),
        model_type=kind.get("model_type"),
        document_seq=link.get("document_seq"),
        seq=link.get("seq"),
        link_strength=link.get("link_strength"),
        # The pre-2026-11-14 confidence: the vote weight (no decision changes with the new one).
        confidence=weight if weight is not None else page_result.decision_confidence(kind),
        sections=note_sections(text),
        signed=signed,
    )


def chart_quality_from_final(chart_id: int, rows: dict[int, dict[str, Any]], pages: list[dict[str, Any]],
                             quality: dict[int, Any]) -> Optional[float]:
    """The chart quality share from Final's readability (modules/member/chart_decision.chart_quality)."""
    from common.db import set_chart_quality
    from modules.member import chart_decision

    reasons = {
        pid: chart_decision.readability_reason(quality.get(pid) or {}, {}, row.get("readability_rule"))
        for pid, row in rows.items() if row.get("is_readable") is False
    }
    share, detail = chart_decision.chart_quality(pages, rows, reasons)
    with connect() as conn:
        set_chart_quality(conn, chart_id, chart_quality=share, chart_quality_detail=detail)
    return share


def write_final_csv(chart_id: int, chart_name: str, pages: list[dict[str, Any]]) -> Any:
    """2026-12-12 (user): ``imaging/<chart>_final.csv`` (the deliverable) from Final (LLM),
    imaging_final_llm; Final's rows where a page has none (the chain stopped before llm_final)."""
    from common.db import get_imaging_final_llm_map, get_imaging_final_map

    with connect() as conn:
        final_llm = get_imaging_final_llm_map(conn, chart_id)
        final = get_imaging_final_map(conn, chart_id) if len(final_llm) < len(pages) else {}
    out = []
    for page in sorted(pages, key=lambda p: (int(p.get("page_number") or 0), p["id"])):
        row = final_llm.get(page["id"]) or final.get(page["id"])
        if row is None:
            continue
        values = {}
        for column in FINAL_COLS[3:]:
            v = row.get(column)
            if isinstance(v, (date,)):
                v = v.isoformat()
            values[column] = "" if v is None else json.dumps(v, ensure_ascii=False, default=str) if isinstance(v, (list, dict)) else v
        out.append({"chart_name": chart_name, "page_name": page["page_name"], "page_number": page.get("page_number"), **values})
    return write_csv(imaging_csv(chart_name, "final"), FINAL_COLS, out)


def _page_layouts(chart_name: str, pages: list[dict[str, Any]]) -> dict[int, tuple[list[Any], list[dict[str, Any]]]]:
    """Each page's positioned lines and section headers (Final OCR 2, else Final OCR 1): the
    Progress Note sub-type rule reads them (pn_subtype.apply_dominant)."""
    from modules.continuity.layout import load_pages, page_layout

    final2, final1 = load_pages(chart_name, "final2"), load_pages(chart_name, "final1")
    out: dict[int, tuple[list[Any], list[dict[str, Any]]]] = {}
    for page in pages:
        lines, headers, _engine = page_layout(final2.get(page["page_name"]), final1.get(page["page_name"]))
        out[page["id"]] = (lines, headers)
    return out


def apply_llm_page_types(chart_name: str, rows: dict[int, dict[str, Any]],
                         continuity: Optional[dict[int, dict[str, Any]]]) -> int:
    """Final takes the page type LLM's answers (2026-12-20); returns the pages whose type changed."""
    from common import llm_answers
    from modules.llm_assist.encounter_stage import codability_of
    from modules.llm_assist.final_stage import page_type_change, page_type_groups

    answers = llm_answers.read(chart_name, "llm_page_type")
    if not answers:
        return 0
    groups = page_type_groups(rows, continuity)
    changed = 0
    for page_id, row in rows.items():
        values, _entry = page_type_change(page_id, row, answers.get(page_id),
                                          str(row.get("blank_junk_flag") or ""), continuity, groups)
        if not values.get("page_type"):
            continue
        if values.get("blank_junk_flag") == "junk":
            # The invoice check junked the page (2026-12-21, user): as Final's own junk pages.
            row.update(values)
            row["continuation_rule"] = "llm_page_type"
            changed += 1
            continue
        before = (row.get("page_type"), row.get("page_subtype"))
        row.update(values)
        row.update(codability_of(str(values["page_type"]), str(values.get("page_subtype") or "")))
        # As Final (LLM): a type with a fixed specialty takes it (type_specialty.py).
        from modules.page_classify.type_specialty import fixed_specialty

        fixed = fixed_specialty(values.get("page_subtype"), values.get("page_type"))
        if fixed:
            row["specialty"] = fixed
        if (row.get("page_type"), row.get("page_subtype")) != before:
            # page_type_source has a CHECK (page / continuation / ...): the page's own type, set by the LLM.
            row["page_type_source"] = "page"
            row["continuation_rule"] = "llm_page_type"
            changed += 1
    return changed


def run(chart_id: int, *, force: bool = False) -> dict[str, Any]:
    with stage_run(chart_id, STAGE, force=force) as ctx:
        with connect() as conn:
            quality = get_quality_map(conn, chart_id)
            provider_rows = get_provider_signature_map(conn, chart_id)
            blank_junk = get_blank_junk_final(conn, chart_id)
            classification = get_page_classification_map(conn, chart_id)
            dos = get_dos_map(conn, chart_id)
            members = get_member_extraction_map(conn, chart_id)
            encounters = get_encounter_map(conn, chart_id)
            sequencing = get_sequencing_map(conn, chart_id)
            continuity = get_continuity_map(conn, chart_id)
            texts = page_texts(conn, chart_id, ctx.pages, quality)
        # 2026-12-12 (user): Final reads only Extracted (the stage tables); every LLM answer goes to Final
        # (LLM), imaging_final_llm (llm_final). Was: Extracted (LLM assist) replaced them (2026-12-05).
        llm_dos_pages: set[int] = set()
        llm_member_fields: dict[int, set[str]] = {}
        signatures = _signatures(provider_rows)
        from modules.extraction import staging as extraction_staging
        from modules.member.stage import member_field_confidences, member_field_raw

        # Member name / DOB / member ID confidences from the extraction rows they came from.
        staged = extraction_staging.read(ctx.chart_name)
        # 2026-11-02 (user): a page junked after page type / DOS / member ran on it (continuity's
        # short page contained in a nearby page) shows what any blank / junk page shows:
        # none of those stages' values.
        # 2026-11-14 (user, "for now"): the member and provider extraction stay on blank / junk
        # pages (pass 1 and 2) -- kv_extract reads them -- so they are shown (was cleared
        # 2026-11-02 / 2026-11-06). Page type, DOS and encounter type are still cleared.
        for pid, row in blank_junk.items():
            if (row or {}).get("blank_junk_flag") not in ("blank", "junk"):
                continue
            # 2026-12-03 (user): a Junk / Invoice page keeps its DOS, as any other page.
            invoice = row.get("blank_junk_flag") == "junk" and str(row.get("junk_subtype") or "") == "Invoice"
            for values in ((classification, encounters) if invoice else (classification, dos, encounters)):
                values.pop(pid, None)

        # Each page's own DOS, Extracted page type and encounter type come
        # first; continuity grouped the pages from them; then every page of a
        # document takes its first page's page type, DOS and encounter type.
        # Continuity never reads a Final value, so a Final cannot feed back
        # into the grouping.
        own: dict[int, dict[str, Any]] = {}
        for page in ctx.pages:
            page_dos = dos.get(page["id"]) or {}
            kind = classification.get(page["id"]) or {}
            own[page["id"]] = {
                "dos_from": _iso(page_dos.get("date_of_service_from")),
                "dos_to": _iso(page_dos.get("date_of_service_to")),
                # A stand-alone non-visit document takes the default DOS.
                "page_type": kind.get("page_type"),
                "page_subtype": kind.get("page_subtype"),
                "names": page_result.names_of(kind),
                "encounter_type": _visit_setting((encounters.get(page["id"]) or {}).get("encounter_type")),
            }
        junk_pages = frozenset(
            pid for pid, row in blank_junk.items() if (row or {}).get("blank_junk_flag") in ("blank", "junk", "duplicate")
        )
        documents = _documents(ctx.pages, continuity, junk_pages)
        carried: dict[int, dict[str, Any]] = {}
        # 2026-12-05 (user): a Progress Note document's DOS and encounter type come from its Note pages
        # (continuity's pn_section); its Additional pages take them.
        section_of = {pid: (continuity.get(pid) or {}).get("pn_section") for pid in own}
        for document_pages in documents.values():
            note_pages = [pid for pid in document_pages if section_of.get(pid) == "note"]
            finals = document_finals([own[pid] for pid in (note_pages or document_pages)])
            for pid in document_pages:
                carried[pid] = finals
        # An Invoice page's vote weight is its blank / junk verdict's older number (as before).
        junk_weights = blank_junk_weights(ctx.chart_name)
        final_pages = {
            page["id"]: _final_page(
                page["id"], classification.get(page["id"]) or {}, continuity.get(page["id"]) or {},
                text=texts.get(page["id"]), signed=bool((signatures.get(page["id"]) or {}).get("signature_present")),
                weight=junk_weights.get(page["page_name"])
                if (classification.get(page["id"]) or {}).get("decided_by") == INVOICE_DECIDED_BY else None,
            )
            for page in ctx.pages
        }
        # The page type's documents: continuity's, with short packets decided by their
        # last page joined (a consent's notice pages and its signed page). DOS and
        # encounter type keep continuity's documents.
        type_document_of: dict[int, list[int]] = {}
        for packet in packets([[final_pages[pid] for pid in pages] for _, pages in sorted(documents.items())]):
            for p in packet:
                type_document_of[p.page_id] = [q.page_id for q in packet]
        # 2026-12-07 (user): continuity's page type and DOS do not reach past a Progress Note's
        # main section -- an Additional page (after the note end) is decided on its own, and the
        # Note pages agree without it.
        additional = {pid for pid in own if section_of.get(pid) == "additional"}
        for pid in list(type_document_of):
            type_document_of[pid] = ([] if pid in additional
                                     else [q for q in type_document_of[pid] if q not in additional])

        document_of = {pid: pages for pages in documents.values() for pid in pages}
        short_names = short_pages(ctx.chart_name)
        signatures = progress_note_signatures(
            signatures, documents,
            {pid: decide_final(final_pages[pid], [final_pages[q] for q in type_document_of.get(pid, [])] or None)
             for pages in documents.values() for pid in pages},
            short={page["id"] for page in ctx.pages if page["page_name"] in short_names},
            sections=continuity)
        # 2026-12-05 (user): a Progress Note's Note pages and its Additional pages are read apart for
        # the document's credentials (an attachment's nurse line does not change the note).
        section_pages: dict[int, list[int]] = {}
        for pages in documents.values():
            for section in ("note", "additional"):
                part = [pid for pid in pages if section_of.get(pid) == section]
                for pid in part:
                    section_pages[pid] = part
        rows: dict[int, dict[str, Any]] = {}
        no_document_rules: set[int] = set()  # Additional + Invoice pages: none of the encounter DOS rules
        non_codable_pages = 0
        # Every row first: a duplicate copies its reference page's, which can
        # come after it in page order.
        for page in ctx.pages:
            page_id = page["id"]
            q = quality.get(page_id) or {}
            flag = (blank_junk.get(page_id) or {}).get("blank_junk_flag")
            kind = classification.get(page_id) or {}
            member = members.get(page_id) or {}
            signature = signatures.get(page_id) or {}
            # The page type is agreed across the document; the sub-type stays the page's.
            verdict = decide_final(
                final_pages[page_id],
                [final_pages[pid] for pid in type_document_of.get(page_id, [])] or None,
            )
            if kind.get("decided_by") == INVOICE_DECIDED_BY:
                # 2026-11-05 (user): an invoice blank / junk kept stays Invoice / Invoice Page.
                verdict = replace(verdict, page_type=INVOICE_PAGE_TYPE, page_subtype=INVOICE_PAGE_SUBTYPE,
                                  codability="Non-Codable", source="page", continuation_rule="invoice_page",
                                  needs_review=False)
            signature_log = kind.get("decided_by") == SIGNATURE_LOG_DECIDED_BY
            if signature_log:
                # 2026-11-28 (user): a filled Signature Log stays Signature Page / Signature Log in any
                # document, Non-Codable, with no specialty.
                verdict = replace(verdict, page_type=SIGNATURE_LOG_PAGE_TYPE, page_subtype=SIGNATURE_LOG_PAGE_SUBTYPE,
                                  codability="Non-Codable", source="page", continuation_rule="signature_log",
                                  needs_review=False)
            # DOS and encounter type: the document's (first dated page / first page) when
            # the page belongs to one, else its own.
            document = carried.get(page_id)
            # A stand-alone non-visit document (dos_default): each page its own date, or none
            # (2026-12-01, user; was 2222-02-22).
            dates = own[page_id] if not document or document.get("dos_default") else document
            # 2026-12-03 (user): an Invoice page keeps its own date (Key/Value Extract's selected one); 2026-12-21
            # (user: "Invoice pages have no continue logic"): its own or none, never its document's.
            if kind.get("decided_by") == INVOICE_DECIDED_BY or str(kind.get("page_type") or "") == "Invoice":
                dates = own[page_id]
            dos_origin = "document" if dates is document else "page"
            with_specialty = has_specialty(verdict.page_type, verdict.page_subtype) and not signature_log
            # 2026-11-01 (user): a Codable page is Non-Codable when every provider credential
            # in its *document* is a non-codable one (RN, LPN, MA, PharmD ...): one nurse's
            # line on a page of a physician's note does not change that page.
            codability = verdict.codability
            downgraded = codability == "Codable" and only_non_codable(
                _document_signature(section_pages.get(page_id) or document_of.get(page_id) or [page_id], signatures)
            ) is not None
            # 2026-12-13 (user: "Progress Note codable irrespective of encounter and sign for now"): a Progress
            # Note page is Codable -- no credential downgrade (signed_codable_progress_note in page_final_rules.json).
            progress_note = path_of(verdict.page_type, verdict.page_subtype)[0] == "Progress Note"
            if progress_note and _progress_note_always_codable():
                codability, downgraded = "Codable", False
            if downgraded:
                codability = "Non-Codable"
                non_codable_pages += 1
            # 2026-11-19 (user): a Blank / Junk page is Non-Codable (its confidence below is the
            # Blank / Junk verdict's).
            blank_or_junk = flag in ("blank", "junk")
            if blank_or_junk:
                codability = "Non-Codable"
            # 2026-12-12 (user): Final's readability is the rules'; the LLM's goes to Final (LLM).
            readable: dict[str, Any] = {}
            row = {
                "member_name": member.get("extracted_name") or None,
                "member_dob": _iso(member.get("extracted_dob")),
                "member_id": member.get("extracted_member_id") or None,
                "printed_or_handwritten": q.get("printed_or_handwritten"),
                "handwritten_area_pct": _number(q.get("handwritten_area_pct")),
                "is_visible": q.get("is_visible"),
                # 2026-11-28 (user): Yes / No; NULL on a page routed before it (shown as visibility).
                # R0 -- a Blank page is Not Applicable (NULL, rule R0, the Blank verdict's confidence);
                # 2026-11-29 (user): every Blank page, whether or not stage 5 measured it.
                "is_readable": None if flag == "blank" else readable.get("is_readable", q.get("is_readable")),
                "readability_confidence": (
                    _number((blank_junk.get(page_id) or {}).get("confidence"))
                    if flag == "blank" else _number(readable.get("confidence", q.get("readability_confidence")))),
                "readability_rule": "R0" if flag == "blank" else ("LLM" if readable else q.get("readability_rule")),
                "quality_tag": q.get("quality_tag"),
                # 2026-12-23 (user: "Blank image as 90 degrees"): a Blank page has nothing to turn -- 0 degrees, level.
                "orientation_angle": 0.0 if flag == "blank" else _number(q.get("orientation_angle")),
                "tilt_angle": 0.0 if flag == "blank" else _number(q.get("tilt_angle")),
                "mirrored": False if flag == "blank" else q.get("mirrored"),
                "blank_junk_flag": flag,
                "is_duplicate": flag == "duplicate" or bool(kind.get("duplicate_flag")),
                "document_seq": (continuity.get(page_id) or {}).get("document_seq"),
                "page_type": verdict.page_type,
                "page_subtype": verdict.page_subtype,
                "model_type": verdict.model_type,
                "codability": codability,
                "classification_category": (
                    CATEGORY.get(codability or "")
                    or kind.get("classification_category")
                ),
                "page_type_source": verdict.source if verdict.page_type or verdict.page_subtype else None,
                "continuation_rule": verdict.continuation_rule,
                # Codability is the Final type's (verdict); the Extracted row's flag counts
                # only for a page type nobody was sure of, not for its own codability.
                "needs_review": bool(verdict.needs_review or (
                    kind.get("needs_review") and page_result.decided_by_of(kind) in (None, page_result.BY_OTHERS))),
                "dos_from": dates["dos_from"],
                "dos_to": dates["dos_to"],
                "dos_source": dos_origin if dates["dos_from"] else None,
                "encounter_type": (document or own[page_id])["encounter_type"],
                "provider_name": signature.get("provider_name"),
                "provider_credentials": signature.get("provider_credentials"),
                "signers": signature.get("signers") or None,
                "provider_version": signature.get("provider_version"),
                "provider_confidence": _number(signature.get("provider_confidence")),
                "signature_present": signature.get("signature_present") if signature else None,
                "seq": (sequencing.get(page_id) or {}).get("seq"),
                "duplicate_of_page_id": None,
                # The page's own, like the sub-type; not carried across the document.
                # Unknown on a classified page the axes gave no specialty.
                # 2026-12-13 (user: "continue logic shouldn't change speciality"): the page's own specialty
                # (no longer its encounter's first page's), a type with a fixed one taking it (type_specialty).
                "specialty": (
                    fixed_specialty(verdict.page_subtype, verdict.page_type)
                    or (own_specialty if (own_specialty := page_result.stored(kind).get("specialty"))
                        not in (None, "", "Unknown", "Others") else None)
                    or (DEFAULT_SPECIALTY if kind else None)
                ) if with_specialty else None,
            }
            in_document = document_of.get(page_id) or [page_id]
            type_pages = type_document_of.get(page_id) or [page_id]
            dated = (
                page_id if document and document.get("dos_default") and dates["dos_from"]
                else None if document and document.get("dos_default")
                else next((pid for pid in in_document if own[pid]["dos_from"] == dates["dos_from"]), page_id)
                if dates["dos_from"] else None
            )
            row["confidences"] = final_confidences(
                page_id,
                page_type=verdict.page_type,
                decider=page_id if verdict.continuation_rule != "agreed" else _anchor(
                    type_pages, verdict.page_type, verdict.page_subtype, classification),
                replaced=verdict.source in ("continuation", "embedded"),
                replaced_into_others=verdict.page_subtype == page_result.OTHERS,
                join=_number((continuity.get(page_id) or {}).get("confidence")),
                member_fields=_with_llm_member(
                    member_field_confidences(_raw_member(member), staged.page(page["page_name"]), texts.get(page["id"], ""))
                    if staged is not None and member else None,
                    member, llm_member_fields.get(page_id)),
                member_raw=(
                    member_field_raw(_raw_member(member), staged.page(page["page_name"]), texts.get(page["id"], ""))
                    if staged is not None and member
                    else None
                ),
                type_pages=type_pages,
                specialty_page=in_document[0] if kind and with_specialty else None,
                dos_page=dated,
                encounter_page=in_document[0],
                classification=classification,
                dos=dos,
                encounters=encounters,
                members=members,
                provider_confidence=_number(signature.get("provider_confidence")),
                blank_junk=blank_junk,
                quality=quality,
            )
            # 2026-12-04 (user): the Final DOS is the page's own (Extracted) DOS; a weak selected
            # Key/Value Extract date on a continuation page is none; the document's carried date
            # only cuts the confidence where it differs (final_dos.py).
            staged_page = staged.page(page["page_name"]) if staged is not None else None
            # A DOS the LLM answered was checked against the page, its key/value rows and the
            # document's date: Final keeps it and its confidence (no weak-continuation or
            # carried-date cut on top).
            by_llm = page_id in llm_dos_pages
            first_only = encounter_first_only()
            # An Additional page (after a Progress Note's note end) takes none of the encounter's DOS rules.
            is_additional = page_id in additional
            # 2026-12-23 (user): nor an Invoice page -- its own date, never measured against the document's first page.
            invoice_page = kind.get("decided_by") == INVOICE_DECIDED_BY or str(kind.get("page_type") or "") == "Invoice" \
                or str(verdict.page_subtype or "") == INVOICE_PAGE_SUBTYPE
            if is_additional or invoice_page:
                no_document_rules.add(page_id)
            # 2026-12-31 (user, DOS overhaul): with encounter_first_only the page's own date and its model score here
            # (rules 1, 3) and the encounter rule E1-E8 below. 2027-01-01 (user: "undo for now"): off by default -- the
            # position rules from before: the carried date, the weak continuation, a middle page more than 10 days
            # from its encounter's first page's DOS is Not Found (unless its DOS went to the LLM).
            if first_only:
                carry_dos, position, first_from = (None, None), None, None
            else:
                flagged_llm = by_llm or (dos.get(page_id) or {}).get("llm_method") not in (None, "", "extracted")
                in_doc = document_of.get(page_id) or []
                carry_dos = (None, None) if by_llm or is_additional else (dates["dos_from"], dates["dos_to"])
                position = None if is_additional or invoice_page else (continuity.get(page_id) or {}).get("position")
                first_from = (own[in_doc[0]]["dos_from"] if in_doc and in_doc[0] != page_id
                              and not flagged_llm and not is_additional and not invoice_page else None)
            dos_from, dos_to, dos_confidence, dos_rule = final_dos(
                own[page_id]["dos_from"], own[page_id]["dos_to"],
                _number((dos.get(page_id) or {}).get("confidence")),
                carried_from=carry_dos[0], carried_to=carry_dos[1], position=position,
                kv=selected_kv_dos(staged_page.rows("dos")) if staged_page is not None and not by_llm else None,
                not_found=conf.not_found(),
                first_from=first_from,
            )
            row["dos_from"], row["dos_to"] = dos_from, dos_to
            row["dos_source"] = "page" if dos_from else None
            if dos_confidence is not None:
                # Every Final confidence is at least the floor (0.30 since 2026-12-04, user).
                row["confidences"]["dos"] = conf.at_least_floor(dos_confidence)
            if dos_rule != "extracted":
                logger.debug("final dos %s page %s: %s", ctx.chart_name, page["page_name"], dos_rule)
            if blank_or_junk and row["confidences"].get("blank_junk") is not None:
                row["confidences"]["codability"] = row["confidences"]["blank_junk"]
            rows[page_id] = row

        # 2026-12-31 (user, DOS overhaul doc section 3): E6 admit / discharge only in an Inpatient encounter, then the
        # encounter rule E1-E8 (final_dos.py).
        from modules.imaging_final.final_dos import DIAGNOSTIC_STUDY, encounter_rules, stay_key_rule

        first_only = encounter_first_only()
        from modules.page_classify.arbitration import path_of as _type_path

        own_dates = {pid: own[pid]["dos_from"] for pid in rows if pid in own}
        stay_cleared = stay_key_rule(rows, dos, own_dates)
        study_pages = {pid for pid, row in rows.items()
                       if str(_type_path(row.get("page_type"), row.get("page_subtype"))[1] or "").startswith(DIAGNOSTIC_STUDY)}
        page_order_ids = [p["id"] for p in sorted(ctx.pages, key=lambda p: (int(p.get("page_number") or 0), p["id"]))]
        position_of = {pid: i for i, pid in enumerate(page_order_ids)}
        encounter_docs = sorted({tuple(sorted(pages, key=lambda q: position_of.get(q, 0)))
                                 for pages in document_of.values() if pages}, key=lambda d: position_of.get(d[0], 0))
        by_id = {p["id"]: p for p in ctx.pages}
        staged_dos = {pid: (staged.page(by_id[pid]["page_name"]).rows("dos")
                            if staged is not None and staged.page(by_id[pid]["page_name"]) is not None else [])
                      for pid in rows if pid in by_id}
        e_counts = (encounter_rules(rows, [list(d) for d in encounter_docs], dos, own_dates, staged_dos,
                                    exempt=set(no_document_rules) | study_pages)
                    if first_only else {})
        if stay_cleared or any(e_counts.get(k) for k in ("E2", "E3", "E7", "E8", "print_date")):
            logger.info("final dos encounter rule: E6 %d, %s", stay_cleared,
                        {k: v for k, v in e_counts.items() if k not in ("missed_first", "later_strong")})

        # 2026-12-14 (user): a Diagnostic Study page with no DOS takes the study's date before it (final_dos.py 7).
        from modules.imaging_final.final_dos import carry_diagnostic_study

        study_dates = carry_diagnostic_study(
            rows, [p["id"] for p in sorted(ctx.pages, key=lambda p: (int(p.get("page_number") or 0), p["id"]))])
        if study_dates:
            logger.info("diagnostic study dates carried: %d", study_dates)

        # 2026-12-09 (user): a Lab Report page right after an unsigned Progress Note page with the same
        # note title (and no other DOS) is Progress Note / Lab and Imaging Results (lab_in_note.py).
        from modules.imaging_final import lab_in_note

        page_order = [p["id"] for p in sorted(ctx.pages, key=lambda p: (int(p.get("page_number") or 0), p["id"]))]
        in_note = lab_in_note.apply(rows, page_order, texts)
        if in_note:
            logger.info("lab pages kept in their note: %d", in_note)

        # 2026-12-05 (user): the first Demographics page alone is Codable, a visual EKG is
        # Non-Codable, and a Non-Codable page has no provider signature in Final.
        from modules.imaging_final import chart_codability

        codability_counts = chart_codability.apply(
            rows, [p["id"] for p in sorted(ctx.pages, key=lambda p: (int(p.get("page_number") or 0), p["id"]))],
            {pid: (to_q or {}).get("document_type") for pid, to_q in quality.items()}, texts)
        if any(codability_counts.values()):
            logger.info("chart codability: %s", codability_counts)

        # 2026-12-05 (user): a mid-page signature is dropped; one signature per encounter (the end --
        # a Progress Note's note-end page -- else the first page, else none); the note-end page is
        # the Progress Note's Signature page (encounter_signature.py).
        from modules.imaging_final import encounter_signature

        # 2026-12-09 (user: "provider signature is still valid"): on a page where a new note starts
        # partway down, the signature above the start ends the earlier note -- not a mid-page one.
        from modules.continuity import note_start

        note_starts = {pid for pid, body in (texts or {}).items() if note_start.find(body or "")}
        signature_counts = encounter_signature.apply(rows, documents, continuity, note_starts=note_starts)
        if any(signature_counts.values()):
            logger.info("encounter signature: %s", signature_counts)

        # 2026-12-12 (user; overhaul doc stage 7): a Progress Note page's sub-type is its dominant
        # recognised section header's L2 (pn_subtype.apply_dominant; replaces the 2026-12-07 rule).
        from modules.imaging_final import pn_subtype

        # An Additional page carries no section from the page before it (2026-12-07): alone.
        subtype_documents = {**{doc: [pid for pid in pages if pid not in additional] for doc, pages in documents.items()},
                             **{("additional", pid): [pid] for pid in additional}}
        subtype_counts = pn_subtype.apply_dominant(rows, subtype_documents, _page_layouts(ctx.chart_name, ctx.pages))
        if subtype_counts["dominant"] or subtype_counts["carried"]:
            logger.info("progress note sub-type: %s", subtype_counts)

        # Duplicates are skipped by every stage after blank/junk, so they have
        # no values of their own: they take the reference page's. Their own
        # quality / orientation and their blank-junk / duplicate status stay.
        for page_id, row in rows.items():
            original = (blank_junk.get(page_id) or {}).get("duplicate_of_page_id")
            if row["blank_junk_flag"] != "duplicate" or original not in rows:
                continue
            take_original(row, rows[original], original)

        # A "Copy of N" page (2026-11-11): a Main page; the values it has none of (a copy the
        # date-of-service block stopped was skipped by the stages after blank / junk) are its
        # original's.
        for page_id, row in rows.items():
            final = blank_junk.get(page_id) or {}
            original = final.get("duplicate_of_page_id")
            if row["blank_junk_flag"] == "duplicate" or original not in rows:
                continue
            if CONTENT_MARK not in str(final.get("reason") or ""):
                continue
            fill_from_original(row, rows[original], DOS_NOTE in str(final.get("reason") or ""))
            row["duplicate_of_page_id"] = original
            # Not a duplicate: the page-type row's duplicate_flag was written before the check.
            row["is_duplicate"] = False

        # 2026-12-15 (user: "a short page non junked the page type - same as last page in Final"): a short page kept
        # Main takes the previous Main page's Final type, sub-type and codability (an Invoice / Signature Log page
        # keeps its own; a Signature sub-type is not carried).
        carried_short = carry_short_pages(rows, ctx.pages, short_pages(ctx.chart_name), classification)
        if carried_short:
            logger.info("short pages typed as the page before: %d", carried_short)

        # 2026-12-20 (user: "build it"; LLM design 2026-12-19 "page type LLM into Final"): the page type LLM's answer
        # (llm_page_type) is Final's, placed in its encounter as Final (LLM) places it; a page whose multi-page
        # document has one type keeps it. The rules below (a Progress Note stays one) still have the last word.
        llm_typed = apply_llm_page_types(ctx.chart_name, rows, continuity)
        if llm_typed:
            logger.info("page type from the LLM: %d", llm_typed)

        # 2026-12-16 (user: "Progress Note in Extracted can't become Demographics.. it will retain"): the last word on
        # the type -- a page Extracted as Progress Note keeps it whatever a step above turned it into.
        from modules.page_classify.arbitration import (
            _CATEGORY_OF_TAG, CODABILITY_OF, consent_must_stay, final_tag, progress_note_must_stay,
        )

        for page_id, row in rows.items():
            kind = classification.get(page_id) or {}
            if str(row.get("blank_junk_flag") or "") in ("blank", "junk", "duplicate"):
                continue
            if progress_note_must_stay(kind.get("page_type"), kind.get("page_subtype"),
                                       row.get("page_type"), row.get("page_subtype")):
                row.update(page_type=kind.get("page_type"), page_subtype=kind.get("page_subtype"), codability="Codable",
                           classification_category=CATEGORY.get("Codable"),
                           page_type_source="page", continuation_rule="progress_note_kept")
            elif consent_must_stay(kind.get("page_type"), kind.get("page_subtype"),
                                   row.get("page_type"), row.get("page_subtype")):
                # 2026-12-16 (user): only Extracted Clinical Summary / Forms / Administrative / Others may become Demographics in Final.
                tag = final_tag(kind.get("page_type"), kind.get("page_subtype"))
                kept = CODABILITY_OF.get(_CATEGORY_OF_TAG.get(tag or "", "")) or row.get("codability")
                row.update(page_type=kind.get("page_type"), page_subtype=kind.get("page_subtype"), codability=kept,
                           classification_category=CATEGORY.get(kept) if kept else row.get("classification_category"),
                           page_type_source="page", continuation_rule="kept_not_demographics")

        # 2026-12-09 (user): the last word -- no Non-Codable page keeps a provider signature, whatever
        # the duplicate / copy / sub-type steps above did.
        late = chart_codability.clear_non_codable_signatures(rows)
        if late:
            logger.info("non-codable signatures cleared late: %d", late)
        flipped = chart_codability.flipped_confidence(rows, classification)
        if flipped:
            logger.info("codability turned round by Final (confidence flipped): %d", flipped)

        # Below the review line anywhere: the page needs review (2026-10-25, user).
        short = short_pages(ctx.chart_name)
        names_by_id = {page["id"]: page["page_name"] for page in ctx.pages}
        from modules.confidence import penalise_handwritten

        for page_id, row in rows.items():
            # 2027-01-02 (user: "Handwritten pages - confidence can never be above 90% for any metric"; "penalize by
            # 10pp"): every confidence of a handwritten page, 10 points lower.
            penalise_handwritten(row)
            row["review_fields"] = review_fields(row.get("confidences") or {})
            # 2026-12-02 (user): a short page is never High: "short_page" caps the page confidence
            # at Medium in review-ui.
            if names_by_id.get(page_id) in short:
                row["review_fields"] = sorted({*row["review_fields"], SHORT_PAGE})
            row["needs_review"] = bool(row["needs_review"] or row["review_fields"])

        csv_rows: list[dict[str, Any]] = []
        with connect() as conn:
            for page in ctx.pages:
                page_id = page["id"]
                row = rows[page_id]
                upsert_imaging_final(conn, chart_id=chart_id, page_id=page_id, row=row)
                if page_id in ctx.todo:
                    mark_completed(conn, ctx, page_id)
                csv_rows.append(
                    {
                        "chart_name": ctx.chart_name,
                        "page_name": page["page_name"],
                        "page_number": page.get("page_number"),
                        **{
                            k: "" if v is None else json.dumps(v, ensure_ascii=False) if isinstance(v, (list, dict)) else v
                            for k, v in row.items()
                        },
                    }
                )

        path = write_csv(imaging_csv(ctx.chart_name, "final"), FINAL_COLS, csv_rows)
        # Chart quality from Final; the member decision runs last, on Final (LLM) (2026-12-12, user:
        # modules/member/decision_stage.py).
        quality_share = chart_quality_from_final(chart_id, rows, ctx.pages, quality)
        member_decision = None
        changed = sum(
            1 for r in csv_rows
            if r["page_type_source"] in ("continuation", "embedded")
        )
        logger.info(
            "imaging_final chart=%s pages=%d page_type_changed_by_continuation=%d "
            "non_codable_credentials=%d → %s",
            ctx.chart_name, len(csv_rows), changed, non_codable_pages, path,
        )
        return {
            "chart_id": chart_id,
            "final_csv": str(path),
            "pages_done": ctx.done,
            "page_type_changed": changed,
            "non_codable_by_credentials": non_codable_pages,
            "member_status": member_decision,
            "chart_quality": quality_share,
        }
