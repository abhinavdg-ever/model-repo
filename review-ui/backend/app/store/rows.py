"""Row -> response logic shared by the Postgres and Cosmos repositories.

Each function takes the rows a chart view needs, in the shape the Postgres queries return
them (tuples in SELECT order), and builds the response. The Postgres repository feeds them
query results; the Cosmos repository turns its documents into the same tuples first, so
both backends show a chart the same way.
"""

from __future__ import annotations

import json
import logging
import re
from contextlib import contextmanager
from datetime import date, datetime
from pathlib import Path
from typing import Any, Callable, Iterator, Sequence

from fastapi import HTTPException

from app.core.schemas import (
    FolderDetail,
    ChartSequence,
    ImagingDocumentResponse,
    ImagingManifestDetails,
    ImagingPageResult,
    ImagingSectionsProcessed,
    ImagingVerificationDetails,
    OcrSectionHeader,
    OcrTextResponse,
    PageSummary,
    with_service_window,
)
from app.services import extracted_mode
from app.services.chart_run_batch import with_run_batch_default
from app.services.imaging_overlays import (
    compose_page_type,
    continuity_label,
    empty_imaging_pages,
    inherit_duplicate_blank_junk,
    page_type_fields,
    signer_fields,
    subtype_confidence,
)
from app.store.shared import _fmt_dos_display, _normalize_kind

logger = logging.getLogger("review_ui.postgres")

# A Final DOS imaging_final left empty: Not Found (2026-12-04, user), never the Extracted date.
NOT_FOUND = "Not Found"

# API kind → ocr_results.ocr_type
KIND_TO_OCR_TYPE: dict[str, str] = {
    "preliminary": "tesseract",
    "final1": "docling",
    "final2": "azuredocintel",
}

# schema v7 lifecycle values.
CHART_STATUS_TO_OCR: dict[str, str] = {
    "received": "QUEUED",
    "downloading": "IN_PROGRESS",
    "processing": "IN_PROGRESS",
    "completed": "IMAGING_COMPLETED",
    "failed": "FAILED",
    "needs_review": "IMAGING_COMPLETED",
    "rejected": "IMAGING_COMPLETED",
    # v6 packed the stage name into status. Kept so a database that has not run
    # migration 002 yet still renders sensibly.
    "ocr_prelim": "IN_PROGRESS",
    "rotation": "IN_PROGRESS",
    "ocr_quality": "IN_PROGRESS",
    "blank_junk": "IMAGING_IN_PROGRESS",
    "ocr_final1": "IN_PROGRESS",
    "ocr_final2": "IN_PROGRESS",
    "section_headers": "IMAGING_IN_PROGRESS",
    "kv_extract": "IMAGING_IN_PROGRESS",
    "member_verify": "IMAGING_IN_PROGRESS",
    "dos_extract": "IMAGING_IN_PROGRESS",
    "page_subtype": "IMAGING_IN_PROGRESS",
    "encounter_type": "IMAGING_IN_PROGRESS",
    "llm_assist": "IMAGING_IN_PROGRESS",
    "llm_page_type": "IMAGING_IN_PROGRESS",
    "continuity": "IMAGING_IN_PROGRESS",
    "duplicates": "IMAGING_IN_PROGRESS",
    "page_sequencing": "IMAGING_IN_PROGRESS",
    "imaging_final": "IMAGING_IN_PROGRESS",
    "llm_final": "IMAGING_IN_PROGRESS",
    "llm_encounter": "IMAGING_IN_PROGRESS",
    "member_decision": "IMAGING_IN_PROGRESS",
}

# v7: once status is just "processing", which stage it is in comes from
# current_stage. These stages mean the imaging modules are running.
IMAGING_STAGES = frozenset(
    {
        "blank_junk",
        "section_headers",
        "kv_extract",
        "member_verify",
        "dos_extract",
        "page_subtype",
        "llm_assist",
        "llm_page_type",
        "continuity",
        "duplicates",
        "encounter_type",
        "page_sequencing",
        "imaging_final",
        "llm_final",
        "llm_encounter",
        "member_decision",
    }
)

# A chart is Imaging Completed only when every stage in pipeline_stage is done
# for every page — chart_list.status 'completed' / 'needs_review' / 'rejected'.
IMAGING_DONE_STATUSES = frozenset({"completed", "needs_review", "rejected"})

# The reason a copied page carries when its encounter is not a copy (core-pipeline's
# modules/continuity/duplicates.py writes it).
DUPLICATE_CONTENT_MARK = "duplicate_content_of_page_id:"

# The imaging overlay's sections, in the order they are applied.
OVERLAY_SECTIONS = (
    "quality",
    "blank_junk",
    "member",
    "dos",
    "page_classification",
    "encounter_type",
    "sequencing",
    "continuity",
    "provider_signature",
    "imaging_final",
    "imaging_final_llm",
    "llm_checked",
)

# 2026-12-09 (user): the LLM assist answers that count as "the LLM checked this" (an answer kept,
# changed, refused or left ambiguous); "extracted" / "dropped" / "non_codable" / none were not asked.
LLM_CHECKED_METHODS = ("llm", "not_found", "rejected", "ambiguous")

# Which imaging sections have any result rows (see section_flags).
SECTION_FLAG_KEYS = (
    "member", "dos", "hw", "quality", "rotation", "junk", "codeable", "encounter", "sequencing",
)

_CODEABLE_DISPLAY = {
    "codeable": "Codable",
    "non_codeable": "Non-Codable",
    "discharge_summary": "Discharge",
    "discharge_frequency": "Discharge",
    "not_sure": "Not Sure",
}

_ENCOUNTER_DISPLAY = {
    "outpatient_f2f": "Outpatient (F2F)",
    "outpatient_tele": "Outpatient (Tele)",
    "inpatient": "Inpatient",
    "home": "Home",
    "not_applicable": "",  # 2026-11-02 (user): not a visit document -> blank
}

# "no_ink" (2026-12-06): a page with no ink, not sent to Doc Intel (core-pipeline routing row 0).
_BLANK_JUNK_SKIPS = {"blank_junk_pass1", "blank_junk", "blank_junk_pass2", "no_ink"}


def _fmt_date(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d")
    if isinstance(value, date):
        return value.strftime("%Y-%m-%d")
    return _fmt_dos_display(value)


def _blank_junk_ui(flag: str | None, subtype: str | None) -> tuple[str | None, bool | None, str | None]:
    """Map DB blank_junk_flag → UI blankOrJunk / isDuplicate / pageType."""
    if not flag:
        return None, None, None
    f = flag.strip().lower()
    if f == "blank":
        return "Yes (Blank)", False, "Not Available"
    if f == "duplicate":
        # A duplicate is not junk (2026-10-29, user): Blank / Junk No, Duplicate Yes.
        return "No", True, "Not Available"
    if f == "junk":
        # 2026-12-21 (user: "Yes (Junk) Invoice make it Junk Others"): no junk sub-type Invoice since 2026-12-21;
        # older rows show Others.
        if (subtype or "").strip().lower() == "invoice":
            subtype = "Others"
        return "Yes (Junk)", False, subtype or "Junk"
    if f == "not_blank_junk":
        return "No", False, "Not Available"
    return None, None, None


def json_text(value: Any) -> str | None:
    """A JSON value as Postgres ``->>`` returns it: strings as they are, booleans as
    'true' / 'false', numbers and objects as their JSON text."""
    if value is None:
        return None
    if isinstance(value, str):
        return value
    if isinstance(value, bool):
        return "true" if value else "false"
    return json.dumps(value)


@contextmanager
def _skip_on_error(name: str, folder_id: str) -> Iterator[None]:
    """One part of a chart's overlay: a failure while applying its rows skips that part
    with a warning; the parts after it still load."""
    try:
        yield
    except Exception as exc:
        logger.warning("imaging overlay %s skipped for %s: %s", name, folder_id, exc)


# ---------------------------------------------------------------------------
# get_folder
# ---------------------------------------------------------------------------

def page_list(page_rows: Sequence[tuple]) -> list[tuple[int, str]]:
    """(page_number, page_name) rows, already ordered → viewer pages (a missing number is
    the page's position)."""
    return [(int(num or idx), str(name)) for idx, (num, name) in enumerate(page_rows, start=1)]


def folder_detail(
    folder_id: str,
    chart_row: tuple | None,
    page_rows: Sequence[tuple],
    flag_rows: Sequence[tuple],
    imaging_done: set[str],
    manifest_row: tuple | None,
) -> FolderDetail | None:
    """FolderDetail from: chart (id, status, current_stage, run_id, batch_id); pages
    (page_number, page_name) ordered; OCR flags (page_name, ocr_type) for non-empty text;
    page names done in every stage; manifest (member_name, member_dob, external_member_id)."""
    if not chart_row or not page_rows:
        return None
    _chart_id, status_raw, stage_raw, run_id, batch_id = chart_row
    pages = page_list(page_rows)

    flags: dict[str, dict[str, bool]] = {}
    for page_name, ocr_type in flag_rows:
        flags.setdefault(str(page_name), {})[str(ocr_type)] = True

    page_summaries = [
        PageSummary(
            page_number=num,
            filename=name,
            image_url=f"/api/folders/{folder_id}/pages/{num}/image",
            has_preliminary_ocr=bool(flags.get(name, {}).get("tesseract")),
            has_final1_ocr=bool(flags.get(name, {}).get("docling")),
            has_final2_ocr=bool(flags.get(name, {}).get("azuredocintel")),
            has_imaging=name in imaging_done
            or str(status_raw or "").lower() in IMAGING_DONE_STATUSES,
        )
        for num, name in pages
    ]
    kinds_present = {k for page_flags in flags.values() for k, ok in page_flags.items() if ok}
    ocr_processed = sum(1 for k in ("tesseract", "docling", "azuredocintel") if k in kinds_present)

    status = str(status_raw or "").lower()
    stage = str(stage_raw or "").lower()
    chart_status = stage if status == "processing" and stage else (status or None)
    ocr_status = CHART_STATUS_TO_OCR.get(str(chart_status or "").lower(), "QUEUED")
    if ocr_status == "IN_PROGRESS" and ocr_processed == 3:
        ocr_status = "IMAGING_IN_PROGRESS"
    elif ocr_status == "QUEUED" and ocr_processed > 0:
        ocr_status = "IN_PROGRESS"

    manifest = None
    if manifest_row:
        name, dob, member_id = manifest_row
        manifest = ImagingManifestDetails(member=name, dob=_fmt_date(dob), memberId=member_id)

    shown_run, shown_batch = with_run_batch_default(
        str(run_id) if run_id else None,
        str(batch_id) if batch_id else None,
    )
    return FolderDetail(
        id=folder_id,
        name=folder_id,
        page_count=len(pages),
        ocr_processed=ocr_processed,
        imaging_processed=sum(1 for p in page_summaries if p.has_imaging),
        ocr_status=ocr_status,  # type: ignore[arg-type]
        last_updated_at=None,
        run_id=shown_run,
        batch_id=shown_batch,
        manifest=manifest,
        pages=page_summaries,
    )


# ---------------------------------------------------------------------------
# get_ocr_text
# ---------------------------------------------------------------------------

def ocr_text(folder_id: str, kind: str, rows: Sequence[tuple]) -> OcrTextResponse:
    """Assemble OCR rows (page_name, raw_text, skip_reason), in page order, into
    ===== page ===== marker text for the UI. 404 when there are none."""
    from app.store.shared import (
        FINAL2_QUALITY_SKIP_MESSAGE,
        FINAL_OCR_BLANK_JUNK_SKIP_MESSAGE,
        _filter_headers_against_canon,
        _section_headers_from_page,
        clean_ocr_display_text,
    )

    normalized = _normalize_kind(kind)
    ocr_type = KIND_TO_OCR_TYPE[normalized]
    final = ocr_type in {"azuredocintel", "docling"}
    if not rows:
        raise HTTPException(
            status_code=404,
            detail=f"No ocr_results for chart={folder_id!r} ocr_type={ocr_type!r}",
        )

    chunks: list[str] = []
    headers_by_file: dict[str, list[OcrSectionHeader]] = {}
    for page_name, raw_text, skip_reason in rows:
        body = (raw_text or "").strip()
        parsed: dict[str, Any] | None = None
        if final and body.startswith("{"):
            try:
                maybe = json.loads(body)
                if isinstance(maybe, dict) and ("content" in maybe or "markdown" in maybe):
                    parsed = maybe
                    body = str(maybe.get("content") or maybe.get("markdown") or "").strip()
            except Exception:
                pass
        if final and not body and parsed is not None:
            reason = str(parsed.get("skippedReason") or parsed.get("skipped_reason") or "").strip().lower()
            if reason == "high_quality_printed":
                body = FINAL2_QUALITY_SKIP_MESSAGE
            elif reason in _BLANK_JUNK_SKIPS:
                body = FINAL_OCR_BLANK_JUNK_SKIP_MESSAGE
        skip = str(skip_reason or "").strip().lower()
        if ocr_type == "azuredocintel" and not body and skip == "high_quality_printed":
            body = FINAL2_QUALITY_SKIP_MESSAGE
        if final and not body and skip in _BLANK_JUNK_SKIPS:
            body = FINAL_OCR_BLANK_JUNK_SKIP_MESSAGE
        if body and final and not body.startswith("Skipped for "):
            body = clean_ocr_display_text(body)
        if final and parsed is not None:
            headers = _filter_headers_against_canon(_section_headers_from_page(parsed))
            if headers:
                headers_by_file[str(page_name)] = headers
                headers_by_file[str(page_name).lower()] = headers
        chunks.append(f"===== {page_name} =====\n{body}".rstrip())

    if ocr_type == "azuredocintel" and not any(
        (c.split("\n", 1)[-1] if "\n" in c else "").strip() for c in chunks
    ):
        raise HTTPException(
            status_code=404,
            detail=f"No ocr_results for chart={folder_id!r} ocr_type={ocr_type!r}",
        )

    return OcrTextResponse(
        folder_id=folder_id,
        kind=normalized,
        text="\n\n".join(chunks),
        section_headers_by_file=headers_by_file,
    )


# ---------------------------------------------------------------------------
# get_imaging
# ---------------------------------------------------------------------------

def manifest_details(row: tuple | None) -> ImagingManifestDetails | None:
    """(member_name, member_dob, external_member_id, measure, service_note) → details."""
    if not row:
        return None
    name, dob, member_id, measure, service_note = row
    return with_service_window(ImagingManifestDetails(
        member=name,
        dob=_fmt_date(dob),
        memberId=member_id,
        measure=measure,
        serviceNote=service_note,
    ))


def verification_details(row: tuple | None) -> ImagingVerificationDetails | None:
    """(final_status, matched_name, external_member_id, confidence, pages_matched,
    pages_checked, decision_reason) → details."""
    if not row:
        return None
    return ImagingVerificationDetails(
        finalStatus=row[0],
        matchedName=row[1],
        matchedMemberId=row[2],
        matchedConfidence=float(row[3]) if row[3] is not None else None,
        pagesMatched=row[4],
        pagesChecked=row[5],
        decisionReason=row[6],
    )


def page_imaging_fields(folder_id: str, rows: dict[str, list[tuple] | None]) -> dict[str, dict[str, Any]]:
    """page_name → field dict from the overlay sections' rows (each section's tuple is its
    _OVERLAY_SQL SELECT list; None or [] = no rows)."""
    by_page: dict[str, dict[str, Any]] = {}

    def _ensure(name: str) -> dict[str, Any]:
        return by_page.setdefault(name, {})

    try:
        with _skip_on_error("quality", folder_id):
            for (
                page_name, hw, conf, qscore, qtag, orient, tilt, mirrored,
                doc_type, visible, hw_area, measured, *more,
            ) in rows.get("quality") or []:
                fields = _ensure(str(page_name))
                if hw:
                    label = str(hw).strip().lower()
                    if "hand" in label:
                        fields["handwrittenOrPrinted"] = "Handwritten"
                    elif "uncertain" in label:
                        fields["handwrittenOrPrinted"] = "Uncertain"
                    elif "mix" in label:
                        fields["handwrittenOrPrinted"] = "Mixed"
                    else:
                        fields["handwrittenOrPrinted"] = "Printed"
                if conf is not None:
                    fields["handwrittenOrPrintedConfidence"] = float(conf)
                # A blank page has no image quality to grade (2026-11-12, user): its
                # sharpness and contrast say nothing, so it shows none, not Low.
                blank_type = str(doc_type or "").strip().lower() == "blank"
                if qscore is not None and not blank_type:
                    fields["pageQualityConfidence"] = float(qscore)
                if qtag and not blank_type:
                    fields["pageQualityTag"] = str(qtag)
                if orient is not None:
                    fields["orientationAngle"] = float(orient)
                if tilt is not None:
                    fields["tiltAngle"] = float(tilt)
                if mirrored is not None:
                    fields["mirrored"] = bool(mirrored)
                fields.update(page_type_fields(doc_type, visible, hw_area))
                # The OCR match rate the routing ended on (2026-11-19, user): the three engines'
                # when Doc Intel read the page, else Docling vs Tesseract; 0-1.
                routing = more[0] if more else None
                if isinstance(routing, str):
                    try:
                        routing = json.loads(routing)
                    except ValueError:
                        routing = None
                if isinstance(routing, dict):
                    # 2026-11-29 (user): a short page (under 20 words read) is not judged on its image
                    # quality -- its Page Quality score is floored at 50 so it is never listed as poor.
                    profile = ((routing.get("readability") or {}).get("profile") or {}) if isinstance(
                        routing.get("readability"), dict) else {}
                    tokens = profile.get("tokens") if isinstance(profile, dict) else None
                    score = fields.get("pageQualityConfidence")
                    if isinstance(tokens, int) and tokens < 20 and isinstance(score, float):
                        fields["pageQualityConfidence"] = max(score, 0.5 if score <= 1 else 50.0)
                    rate = routing.get("overlap_3") if routing.get("overlap_3") is not None else routing.get("overlap")
                    if isinstance(rate, (int, float)):
                        fields["ocrMatchRate"] = float(rate)
                    # 2026-11-28 (user): Readability (was Visibility): is_readable, and why not.
                    if isinstance(routing.get("is_readable"), bool):
                        fields["isReadable"] = routing["is_readable"]
                        fields["readabilityWhy"] = routing.get("readability_why") or ""
                # The is_readable column (migrations/2026-11-28.sql) wins over the routing copy;
                # NULL on an older run: the UI shows its visibility as Yes / No.
                column = more[1] if len(more) > 1 else None
                if isinstance(column, str):
                    column = {"true": True, "false": False}.get(column.strip().lower())
                if isinstance(column, bool):
                    fields["isReadable"] = column
                # 2026-12-19 (user: "For Spanish show a small S on the page"): page_list.language.
                language = more[3] if len(more) > 3 else None
                if isinstance(language, str) and language.strip():
                    fields["language"] = language.strip().lower()
                # Readability v2 (2026-11-28): score, confidence, rule (R0 = Not Applicable), review.
                v2 = more[2] if len(more) > 2 else None
                if isinstance(v2, str):
                    try:
                        v2 = json.loads(v2)
                    except ValueError:
                        v2 = None
                if isinstance(v2, dict) and v2.get("readability_rule"):
                    fields["readabilityRule"] = v2.get("readability_rule")
                    value = v2.get("readability_confidence")
                    if isinstance(value, (int, float, str)) and str(value).strip():
                        fields["readabilityConfidence"] = float(value)
                # 2026-12-06 (user; Overview step 11): the LLM stage's readability answer is the page's
                # Extracted (LLM), shown as Extracted unless the browser picked No LLM. Its review mark
                # is stored only, never shown.
                answer = v2.get("readability_llm") if isinstance(v2, dict) else None
                if isinstance(answer, str):
                    try:
                        answer = json.loads(answer)
                    except ValueError:
                        answer = None
                if (extracted_mode.llm() and isinstance(answer, dict) and answer.get("method") == "llm"
                        and isinstance(answer.get("is_readable"), bool)):
                    fields["isReadable"] = answer["is_readable"]
                    fields["readabilityWhy"] = str(answer.get("cause") or answer.get("reason") or "")
                    if isinstance(answer.get("confidence"), (int, float)):
                        fields["readabilityConfidence"] = float(answer["confidence"])
                    fields["readabilityLlm"] = True
                if isinstance(measured, dict) and measured:
                    fields["measuredConfidences"] = {
                        k: float(v) for k, v in measured.items() if isinstance(v, (int, float))
                    }

        # 2026-11-02 (user): a blank / junk page shows only what blank / junk reports, even
        # when a later stage wrote a row for it (continuity junks a short page contained in a
        # nearby page after page type, DOS and member ran on it).
        junk_pages: set[str] = set()
        # 2026-12-03 (user): a Junk / Invoice page shows its DOS, as any other page.
        invoice_pages: set[str] = set()
        with _skip_on_error("blank_junk", folder_id):
            # Blank/junk — v7 stamps exactly one final row per page,
            # so precedence is not re-derived here any more.
            for page_name, flag, subtype, conf, duplicate_of, best, reason in rows.get("blank_junk") or []:
                fields = _ensure(str(page_name))
                if (flag or "").strip().lower() in ("blank", "junk"):
                    junk_pages.add(str(page_name))
                if (flag or "").strip().lower() == "junk" and str(subtype or "") == "Invoice":
                    invoice_pages.add(str(page_name))
                if (flag or "").strip().lower() == "blank":
                    fields.pop("pageQualityTag", None)
                    fields.pop("pageQualityConfidence", None)
                blank, dup, page_type = _blank_junk_ui(flag, subtype)
                fields["blankOrJunk"] = blank
                fields["isDuplicate"] = dup
                # "Copy of N" (2026-11-11, user): a 100% text match a hard block kept from
                # being a duplicate; a Main page. There are no Partials any more.
                fields["isDuplicateContent"] = False  # no Copy of N / Partial any more (2026-12-21, user)
                fields["isPartialDuplicate"] = False
                fields["pageType"] = page_type
                if duplicate_of:
                    fields["duplicateOf"] = str(duplicate_of)
                if conf is not None:
                    fields["pageTypeConfidence"] = float(conf)
                    fields["blankJunkConfidence"] = float(conf)
                if reason:
                    fields["blankJunkWhy"] = str(reason)[:600]
                if best is not None:
                    fields["duplicateConfidence"] = float(best)

        with _skip_on_error("member", folder_id):
            for page_name, name, dob, mid, conf, member_status, other_names, *rest in rows.get("member") or []:
                # Blank / junk pages are read too since 2026-11-04 (user): shown, not verified.
                if not page_name:
                    continue
                fields = _ensure(str(page_name))
                fields["memberName"] = name
                fields["memberDob"] = _fmt_date(dob)
                fields["memberId"] = mid
                if conf is not None:
                    fields["memberConfidence"] = float(conf)
                fields["memberPageStatus"] = member_status
                if isinstance(other_names, list):
                    fields["memberOtherNames"] = person_names(other_names)
                # 2026-12-30 (user: "Same as member name same logic"): the page's other strong DOBs beside its own,
                # "a; b" as the LLM's dob_list shows them.
                other_dobs = rest[0] if rest else None
                if isinstance(other_dobs, list):
                    shown = [d for d in dict.fromkeys([fields["memberDob"], *(str(x)[:10] for x in other_dobs if x)]) if d]
                    if len(shown) > 1:
                        fields["memberDob"] = "; ".join(shown)

        with _skip_on_error("dos", folder_id):
            # DOS (Extracted): the DOS stage's own row per page, the same values it
            # writes to <chart>_dos.csv.
            for page_name, d_from, d_to, doc_from, doc_to, conf in rows.get("dos") or []:
                if str(page_name) in junk_pages and str(page_name) not in invoice_pages:
                    continue
                fields = _ensure(str(page_name))
                fields["dosFrom"] = _fmt_date(d_from)
                fields["dosTo"] = _fmt_date(d_to)
                fields["docDosFrom"] = _fmt_date(doc_from)
                fields["docDosTo"] = _fmt_date(doc_to)
                if conf is not None:
                    fields["dosConfidence"] = float(conf)

        with _skip_on_error("page_classification", folder_id):
            # Codable / non-codable / discharge (page_classification)
            for page_name, subtype, cat, conf, page_type, specialty, specialty_conf, axes_json in (
                rows.get("page_classification") or []
            ):
                if str(page_name) in junk_pages:
                    continue
                fields = _ensure(str(page_name))
                if isinstance(axes_json, dict):
                    sub = subtype_confidence(axes_json.get("l2"), axes_json.get("l2_confidence"),
                                             axes_json.get("l3"), axes_json.get("l3_confidence"))
                    if sub is not None:
                        fields["subtypeConfidence"] = sub
                    # 2026-12-03 (user): the Extracted codability's own confidence, used when only
                    # the Extracted value matches the ground truth.
                    cod_conf = axes_json.get("codeability_confidence")
                    if isinstance(cod_conf, (int, float)):
                        fields["codabilityConfidence"] = float(cod_conf)
                    # 2026-12-30 (user: "add Page classification model results to the debug"): the leaf decision
                    # from page_classification.axes -- how it was decided, the model's and the keywords' top 5,
                    # the priority rule, the title and the winning keyword hits (no page text).
                    fields["pageTypeDebug"] = page_type_debug(axes_json)
                fields["specialty"] = specialty or "Unknown"
                if specialty_conf:
                    fields["specialtyConfidence"] = float(specialty_conf)
                key = str(cat or "").strip()
                shown = compose_page_type(page_type, subtype)
                if shown:
                    fields["pageType"] = shown
                fields["isCodeable"] = _CODEABLE_DISPLAY.get(key, key or "Not Sure")
                if conf is not None:
                    fields["pageTypeConfidence"] = float(conf)

        # Main pages with no page_classification row keep junk's
        # pageType="Not Available" — stamp Not Sure for codability.
        for fields in by_page.values():
            pt = str(fields.get("pageType") or "").strip()
            if pt == "Not Available" and not fields.get("isCodeable"):
                fields["isCodeable"] = "Not Sure"

        with _skip_on_error("encounter_type", folder_id):
            for page_name, et, conf in rows.get("encounter_type") or []:
                if str(page_name) in junk_pages:
                    continue
                fields = _ensure(str(page_name))
                key = str(et or "").strip()
                fields["encounterType"] = _ENCOUNTER_DISPLAY.get(key, key)
                if conf is not None:
                    fields["encounterConfidence"] = float(conf)

        with _skip_on_error("sequencing", folder_id):
            for page_name, page_num, orig, seq, conf in rows.get("sequencing") or []:
                fields = _ensure(str(page_name))
                current = orig if orig is not None else page_num
                if current is not None:
                    fields["currentSequence"] = int(current)
                if seq is not None:
                    fields["actualSequence"] = int(seq)
                if conf is not None:
                    fields["sequenceConfidence"] = float(conf)

        with _skip_on_error("continuity", folder_id):
            # Document continuity, then Final values. A database without
            # these tables yet skips them, not the page.
            if rows.get("continuity"):
                # The gap scorer's columns (2026-10-20) may not exist yet: read the
                # row as JSON so an older database still shows its documents.
                members: dict[int, list[dict[str, Any]]] = {}
                for page_name, k in rows.get("continuity") or []:
                    k = k or {}
                    document = k.get("document_seq")
                    position = k.get("position")
                    fields = _ensure(str(page_name))
                    fields["documentSeq"] = int(document) if document is not None else None
                    fields["documentPosition"] = position
                    # The engine's own label (2026-10-25), else rebuilt from position.
                    fields["documentLabel"] = k.get("label") or continuity_label(
                        position, int(document) if document is not None else None,
                        k.get("confidence_level"),
                    )
                    fields["continuityDecidedBy"] = k.get("decided_by")
                    # 2026-12-30 (user: "The debug can we have continuity rules also shown"): the break-before
                    # decision, its score and the signals behind it (engine.py summary()).
                    # relation was dropped 2026-12-27 (schema/migrations/2026-12-27.sql): new vs continues from the position. The signals
                    # and score are back since 2026-12-30 (migrations/2026-12-30.sql).
                    fields["continuityRelation"] = (
                        "new_document" if position in ("first", "single") else "continue" if position else None
                    )
                    fields["continuityEvidence"] = str(k.get("evidence") or "")[:600] or None
                    fields["continuityScore"] = float(k["score"]) if k.get("score") not in (None, "") else None
                    fields["noteSection"] = k.get("pn_section")
                    # 2026-12-09 (user): a new note starts partway down the page -- it also ends the
                    # previous encounter (the Encounter tab shows the two overlapping on it).
                    fields["sharedStart"] = bool(k.get("is_shared_start"))
                    fields["isNoteEnd"] = bool(k.get("is_note_end")) if k.get("pn_section") else None
                    fields["noteEndConfidence"] = (
                        float(k["note_end_confidence"]) if k.get("note_end_confidence") is not None else None
                    )
                    fields["continuityConfidence"] = (
                        float(k["confidence"]) if k.get("confidence") is not None else None
                    )
                    if document is not None:
                        members.setdefault(int(document), []).append(fields)
                # Documents and junk groups share the numbering: a group whose every
                # page is junk reads 'New (Junk 4)'.
                for document, group in members.items():
                    if all(str(f.get("blankOrJunk") or "").lower().startswith("yes (junk)") for f in group):
                        for f in group:
                            f["documentLabel"] = (f.get("documentLabel") or "").replace(
                                f"(Doc {document})", f"(Junk {document})"
                            )

        with _skip_on_error("provider_signature", folder_id):
            # The extraction stage's signature rows; imaging_final, below, replaces them
            # with the document's values once it ran.
            for (page_name, provider, signed, credentials, signers, version,
                 provider_confidence) in rows.get("provider_signature") or []:
                fields = _ensure(str(page_name))
                people = signer_fields(signers, provider, credentials, version)
                fields.update({key: value for key, value in people.items() if value})
                if provider_confidence is not None:
                    fields["providerSignatureConfidence"] = float(provider_confidence)
                if signed is not None:
                    fields["providerSignature"] = "Yes" if signed else "No"

        with _skip_on_error("llm_checked", folder_id):
            for page_name, module in rows.get("llm_checked") or []:
                checked = _ensure(str(page_name)).setdefault("llmChecked", [])
                if module not in checked:
                    checked.append(str(module))

        with _skip_on_error("imaging_final", folder_id):
            for (page_name, final_type, category, final_from, final_to, final_sub,
                 final_specialty, provider, signed, credentials, signers, version,
                 provider_confidence, confidences, review, *later) in rows.get("imaging_final") or []:
                (member_name, member_dob, member_id, encounter_type,
                 final_flag, final_readable, final_rule) = (list(later) + [None] * 7)[:7]
                fields = _ensure(str(page_name))
                fields["hasFinal"] = True
                if isinstance(confidences, dict):
                    fields["finalConfidences"] = {
                        k: float(v) for k, v in confidences.items() if isinstance(v, (int, float))
                    }
                if isinstance(review, list):
                    fields["reviewFields"] = [str(k) for k in review]
                # 2026-12-09 (user: "the final UI should just show db values"): Final's own fields,
                # read as stored; the extraction's (providerName ...) are never overwritten.
                people = signer_fields(signers, provider, credentials, version)
                fields["finalProviderName"] = people.get("providerName") or None
                fields["finalProviderCredentials"] = people.get("providerCredentials") or None
                fields["finalProviderSigners"] = people.get("providerSigners") or None
                fields["finalProviderSignatureConfidence"] = (
                    float(provider_confidence) if provider_confidence not in (None, "") else None)
                fields["finalProviderSignature"] = (
                    None if signed is None else "Yes" if str(signed).lower() == "true" else "No")
                fields["finalMemberName"] = member_name or None
                # Stored as a DATE; read as text it is already YYYY-MM-DD, as memberDob is.
                fields["finalMemberDob"] = (str(member_dob)[:10] if isinstance(member_dob, str)
                                            else _fmt_date(member_dob)) or None
                # 2026-12-30 (user: "Same as member name same logic"): Final shows the page's other strong DOBs too
                # when its DOB is Extracted's own.
                read = str(fields.get("memberDob") or "")
                if "; " in read and read.split("; ")[0] == fields["finalMemberDob"]:
                    fields["finalMemberDob"] = read
                fields["finalMemberId"] = member_id or None
                # The stored code shown as Extracted shows it ("outpatient_f2f" -> "Outpatient (F2F)").
                key = str(encounter_type or "").strip().lower()
                fields["finalEncounterType"] = (_ENCOUNTER_DISPLAY.get(key, encounter_type) or None) if key else None
                fields["finalSpecialty"] = final_specialty or None
                # 2026-12-10 (user): Final's blank / junk and readability, as stored (the browser's
                # LLM / No LLM switch never changes them).
                fields["finalBlankOrJunk"] = _blank_junk_ui(final_flag, None)[0] if final_flag else None
                readable = str(final_readable).strip().lower() if final_readable is not None else ""
                fields["finalReadable"] = True if readable in ("true", "t", "1") else False if readable in ("false", "f", "0") else None
                fields["finalReadabilityRule"] = final_rule or None
                fields["finalPageType"] = compose_page_type(final_type, final_sub) or None
                fields["finalCodeable"] = _CODEABLE_DISPLAY.get(category or "")
                fields["finalDosFrom"] = _fmt_date(final_from) or NOT_FOUND
                fields["finalDosTo"] = _fmt_date(final_to) if final_from else NOT_FOUND
        # 2026-12-12 (user: "Final_LLM -> imaging_final_llm"): Final (LLM), the third layer -- the
        # fields the LLM answered (llm_detail), read from imaging_final_llm.
        with _skip_on_error("imaging_final_llm", folder_id):
            for (page_name, *values) in rows.get("imaging_final_llm") or []:
                fields = _ensure(str(page_name))
                fields["hasFinalLlm"] = True
                fields["finalLlm"] = final_llm_fields(*values)
                fields["llmCalls"] = llm_calls(values[FINAL_LLM_OVERLAY_COLUMNS.index("llm_detail")]) or None
    except Exception as exc:
        logger.warning("imaging overlay unavailable for %s: %s", folder_id, exc)
        return by_page

    return by_page


# 2026-12-29 (user): the Debug tab's LLM calls -- per metric the answer, whether it agrees with Final, the LLM's
# reason and why it was asked, from imaging_final_llm.llm_detail (no page text is stored there).
_LLM_METRICS = {
    "rotation": "Rotation", "readability": "Readability", "blank_junk": "Blank / Junk", "duplicate": "Duplicate",
    "page_type": "Page Type", "encounter_page_type": "Page Type (encounter check)", "dos": "Date of Service",
    "signature": "Provider Signature", "member": "Member",
}
_LLM_STATUS = {"checked": "Checked, no change", "llm": "Used", "not_found": "Used (Not Found)", "non_codable": "Used (Non-Codable)",
               "rejected": "Not used", "not_sent": "Not sent"}


def _yes_no(value: Any) -> str:
    return "" if value is None else "Yes" if value else "No"


def _llm_answer(key: str, entry: dict[str, Any]) -> str:
    """The LLM's answer for one metric, in a few words."""
    if key == "dos":
        start, end = entry.get("from"), entry.get("to")
        if entry.get("method") == "not_found" or (not start and entry.get("method") == "llm"):
            return "Not Found"
        return f"{start} – {end}" if start and end and end != start else str(start or "")
    if key == "signature":
        bits = [_yes_no(entry.get("signed")), str(entry.get("name") or ""), str(entry.get("credentials") or "")]
        return " · ".join(b for b in bits if b)
    if key == "member":
        bits = [f"match {_yes_no(entry.get('match'))}" if entry.get("match") is not None else "",
                # 2026-12-29 (user: "show both names if sent"): the page's name and every other name the LLM gave.
                " / ".join(n for n in dict.fromkeys([str(entry.get("name") or ""), *(str(o) for o in entry.get("other_names") or [])]) if n),
                "; ".join(str(d) for d in entry.get("dob_list") or []) or str(entry.get("dob") or "")]
        return " · ".join(b for b in bits if b)
    if key == "rotation":
        return f"{entry['turn']}°" if entry.get("turn") is not None else ""
    if key == "readability":
        return "Readable" if entry.get("is_readable") is True else "Not readable" if entry.get("is_readable") is False else ""
    if key == "blank_junk":
        # 2026-12-29 (user: "Not able to understand this response"): Main / Junk (subtype) / Blank, not the stored code.
        flag = str(entry.get("flag") or "")
        label = {"not_blank_junk": "Main (not junk)", "junk": "Junk", "blank": "Blank", "duplicate": "Duplicate"}.get(flag, flag)
        subtype = str(entry.get("junk_subtype") or "")
        return f"{label} ({subtype})" if flag == "junk" and subtype else label
    if key == "duplicate":
        if entry.get("duplicate") is None:
            return ""
        return f"Yes, of {entry.get('original_page_name')}" if entry.get("duplicate") and entry.get("original_page_name") \
            else _yes_no(entry.get("duplicate"))
    if key == "encounter_page_type":
        return "No change" if entry.get("method") == "checked" else str(entry.get("to") or "")
    if key in ("page_type", "encounter_page_type"):
        if entry.get("junk"):
            return "Junk"
        return compose_page_type(entry.get("page_type"), entry.get("page_subtype")) or ""
    return ""


# 2026-12-29 (user: "Can why asked be more understandable"): each LLM scenario (core-pipeline
# resources/canon/llm_scenarios.json) in plain words, with its case code.
_LLM_WHY: dict[str, tuple[str, str]] = {
    "rot.turn": ("R1", "Page may be turned"),
    "read.edge_cut": ("Q2", "Page edge cuts the text"),
    "read.low_match": ("Q1", "Low OCR match"),
    "read.handwritten_low": ("Q3", "Handwritten page"),
    "bj.blank_with_text": ("B1", "Blank but has text"),
    "bj.visual_junked": ("B2", "Visual page junked"),
    "bj.short_header_end": ("B3", "Short page ends in a title"),
    "bj.few_own_words": ("B4", "Short page, few own words"),
    "bj.short_junked": ("B5", "Short page junked"),
    "bj.blank_band": ("B6", "Mostly empty page"),
    "bj.card": ("B7", "Card words, unsure"),
    "bj.contents": ("B8", "Contents page, unsure"),
    "bj.fax_cover": ("B9", "Fax cover overruled"),
    "bj.overturned": ("B10", "Rules vs model"),
    "bj.invoice": ("B11", "Junked with invoice words"),
    "bj.visual_unsure": ("B12", "Visual page, unsure"),
    "bj.short_kept": ("B13", "Short page kept: cover?"),
    "bj.unreadable_junked": ("B14", "Unreadable page junked"),
    "bj.unsure": ("B15", "Low blank / junk confidence"),
    "bj.placeholder": ("B16", "Note not downloaded, kept"),
    "pt.others": ("P1", "Page type Others"),
    "pt.overruled": ("P2", "Keyword overruled"),
    "pt.table_in_note": ("P3", "Table inside a note?"),
    "pt.discharge_vs_note": ("P4", "Discharge or visit note?"),
    "pt.summary_kind": ("P5", "Summary kind unsure"),
    "pt.final_vs_extracted": ("P6", "Final vs Extracted type"),
    "pt.low_conf": ("P7", "Low page type confidence"),
    "pt.spanish": ("P8", "Spanish page"),
    "mem.two_people": ("M1", "Two patients named"),
    "mem.regex_only": ("M2", "Member by text search only"),
    "mem.partial_match": ("M3", "Partial name match"),
    "mem.missed_first": ("M4", "No name / DOB on encounter start"),
    "mem.two_dobs": ("M5", "Two DOBs"),
    "mem.scan_name": ("M6", "Handwritten page"),
    "mem.low_name": ("M7", "Low name confidence"),
    "sig.note_end_unsigned": ("S1", "Note end unsigned"),
    "sig.handwritten": ("S2", "Handwritten page"),
    "sig.mid_note": ("S3", "Mid-note signature"),
    "sig.credentials_no_sig": ("S4", "Credentials, no signature"),
    "sig.weak_credential": ("S5", "Doubtful credential"),
    "sig.low_conf": ("S6", "Low signature confidence"),
    "sig.word_no_sig": ("S8", "'Signature' word, none found"),
    "sig.non_codable": ("S7", "Non-Codable page signature"),
    "dos.split_page": ("D1", "Two notes on one page"),
    "dos.two_strong": ("D2", "Two strong DOS dates"),
    "dos.list_page": ("D3", "DOS on a list page"),
    "dos.sticky_header": ("D4", "DOS from header / footer"),
    "dos.report_in_stay": ("D5", "Stay dates on a report"),
    "dos.final_vs_extracted": ("D6", "Final vs Extracted DOS"),
    "dos.neighbours": ("D7", "DOS differs from neighbours"),
    "dos.many_dates": ("D8", "Several weak dates"),
    "dos.weak_source": ("D9", "Weak DOS key"),
    "dos.low": ("D10", "Low DOS confidence"),
    "dos.handwritten": ("D11", "Handwritten page"),
    "dos.no_date": ("D12", "No DOS, page has a date"),
    "chart.type_consistency": ("", "Type vs encounter (chart)"),
    "dup.near_copy": ("DU1", "Near-copy encounter"),
    "dup.contained": ("DU2", "Encounter inside another"),
    "dup.partial_copy": ("DU3", "Pages repeated elsewhere"),
    "dup.standalone_near": ("DU4", "Near-copy page"),
    "dup.junk_repeat": ("DU5", "Junk repeat"),
    "dup.loose_page": ("DU6", "Loose page in encounter"),
    "dup.blocked": ("DU7", "Copy blocked, maybe misread"),
    "dup.group": ("DU8", "3+ matching pages"),
    "dup.within_encounter": ("DU9", "Repeated in own encounter"),
}
_LLM_WHY_BY_CASE = {case: label for case, label in _LLM_WHY.values() if case}
# Page-type flags that are not a scenario's case code.
_LLM_WHY_BY_CASE.update({"T1": "Low page type confidence", "T2": "Page type Others",
                         "T3": "Invoice check"})


def _llm_why(entry: dict[str, Any]) -> str:
    """Why the LLM was asked, in plain words: the scenario's label (its case code after it), the
    flags no scenario covers, and why a question was not sent."""
    parts: list[str] = []
    scenario = str(entry.get("scenario") or "")
    if scenario in _LLM_WHY:
        case, label = _LLM_WHY[scenario]
        parts.append(f"{label} ({case})" if case else label)
    elif scenario:
        parts.append(scenario)
    flags = entry.get("flags")
    for flag in flags if isinstance(flags, list) else ([flags] if flags else []):
        code = str(flag).split(".")[1] if str(flag).startswith("flags.") else str(flag)
        label = _LLM_WHY_BY_CASE.get(code)
        text = f"{label} ({code})" if label else str(flag)
        if not any(f"({code})" in part for part in parts) and text not in parts:
            parts.append(text)
    if not parts and entry.get("task"):
        parts.append(str(entry["task"]).replace("_", " "))
    if entry.get("method") == "not_sent":
        parts.append(f"not sent: {entry.get('why') or 'no reason given'}")
    return " · ".join(parts)


def llm_calls(detail: Any) -> list[dict[str, Any]]:
    """One row per metric in ``llm_detail``: metric, status, answer, agrees, confidence, reason, why it was asked."""
    if isinstance(detail, str):
        import json

        try:
            detail = json.loads(detail)
        except ValueError:
            detail = None
    out: list[dict[str, Any]] = []
    for key, entry in (detail or {}).items() if isinstance(detail, dict) else []:
        if not isinstance(entry, dict):
            continue
        confidence = entry.get("confidence")
        out.append({
            "metric": _LLM_METRICS.get(key, key.replace("_", " ").title()),
            "status": _LLM_STATUS.get(str(entry.get("method") or ""), str(entry.get("method") or "")),
            "answer": _llm_answer(key, entry),
            "agrees": entry.get("agrees") if isinstance(entry.get("agrees"), bool) else None,
            "confidence": float(confidence) if isinstance(confidence, (int, float)) else None,
            "reason": (f"{entry['reason']} -- not used: {entry['error']}" if entry.get("reason") and entry.get("error")
                       else str(entry.get("reason") or entry.get("error") or ""))[:300],
            "why": _llm_why(entry),
            "model": str(entry.get("model") or ""),
        })
    return out


# The imaging_final_llm columns the overlay reads, in final_llm_fields' order (both stores).
FINAL_LLM_OVERLAY_COLUMNS = (
    "page_type", "page_subtype", "dos_from", "dos_to", "signature_present", "provider_name",
    "provider_credentials", "member_match", "llm_detail", "blank_junk_flag", "is_readable",
    "readability_confidence", "classification_category", "member_name", "member_dob", "specialty",
    "encounter_type",
)



def _truth(value: Any) -> bool | None:
    text = str(value).strip().lower() if value is not None else ""
    return True if text in ("true", "t", "1") else False if text in ("false", "f", "0") else None


# 2026-12-14 (user; 67991985_56071247 page 16): a document title read as a name ("Consent Form") is not another
# patient -- the pipeline's member.stage.NOT_A_PERSON, applied to older runs on display.
NOT_A_PERSON = re.compile(
    r"\b(?:form|forms|consent|authori[sz]ation|agreement|report|record|records|note|notes|summary|history|"
    r"information|info|instructions?|questionnaire|registration|statement|notice|policy|letter|results?|"
    r"order|orders|plan|list|chart|page|document|education|insurance|signature|portal|request|release|"
    r"assessment|screening|referral|scheduling|schedule|privacy|financial|billing|medication|medications|"
    # 2026-12-14 (user; 52745170_48221115 page 9, the LLM's "Another Patient"): another patient without a name
    r"patient|patients|person|individual|member|unknown|unnamed|unidentified|redacted|anonymous|none|n/?a|"
    # 2026-12-15 (user; 52752338_46399222 page 2, "Malignant Neoplasm"): a diagnosis is not a person
    r"malignant|benign|neoplasms?|carcinoma|cancer|tumou?r|lymphoma|leukemia|melanoma|sarcoma|disease|disorder|syndrome|"
    r"not\s+(?:provided|stated|given|listed|found)|name\s+(?:not|unknown)|"
    # 2026-12-14 (user; 70097908_56517826: "post falls"): a place or address read as a name
    r"falls|springs|heights|beach|harbou?r|county|avenue|ave|street|blvd|boulevard|suite|ste|road|highway|hwy|"
    r"plaza|clinic|hospital|urology|pllc|llc|inc|"
    # 2026-12-25 (user; 66593523_56318774 page 8, "Cw Historical"): an archive / source label is not a person
    r"historical|archived?|legacy|scanned|imported|documents)\b",
    re.IGNORECASE)


def person_names(names: Any) -> list[str]:
    """The names that are people: blank and document titles dropped."""
    out = []
    for name in names if isinstance(names, list) else []:
        text = " ".join(str(name or "").split())
        if text and not NOT_A_PERSON.search(text):
            out.append(text)
    return out


def final_llm_fields(page_type: Any = None, subtype: Any = None, dos_from: Any = None, dos_to: Any = None,
                     signed: Any = None, provider: Any = None, credentials: Any = None, member_match: Any = None,
                     detail: Any = None, blank_junk_flag: Any = None, readable: Any = None,
                     readability_confidence: Any = None, category: Any = None, member_name: Any = None,
                     member_dob: Any = None, specialty: Any = None, encounter_type: Any = None) -> dict[str, Any] | None:
    """2026-12-12 (user): a page's Final (LLM) values for Page Details, from imaging_final_llm -- the
    fields the LLM answered (``llm_detail``: readability, blank / junk, page type, DOS, signature,
    member, the encounter check's page type); None when it answered none. The rest of the row is a
    copy of Final."""
    if isinstance(detail, str):
        import json

        try:
            detail = json.loads(detail)
        except ValueError:
            detail = None
    detail = detail if isinstance(detail, dict) else {}
    out: dict[str, Any] = {}

    def answered(key: str) -> bool:
        return isinstance(detail.get(key), dict) and detail[key].get("method") in ("llm", "not_found", "non_codable")

    if (answered("page_type") or answered("encounter_page_type")) and page_type:
        out["pageType"] = compose_page_type(page_type, subtype) or None
        if category:
            out["codeable"] = _CODEABLE_DISPLAY.get(str(category))
    if answered("blank_junk"):
        out["blankOrJunk"] = _blank_junk_ui(blank_junk_flag, None)[0] if blank_junk_flag else None
        # 2026-12-13 (user: "not junked did not take the type of the progress note or of the previous page"):
        # a page the LLM made Main again shows what the pipeline gave it (the previous Main page's type,
        # codability, DOS, specialty and encounter type), not Final's junk values.
        if str(blank_junk_flag or "").strip().lower() in ("blank", "junk"):
            # 2026-12-13 (user: "Non Codable not match"): a page the LLM junked is Non-Codable, scored as such.
            out["codeable"] = "Non-Codable"
            out["pageType"] = compose_page_type(page_type or "Others", subtype or "Others") or None
        if str(blank_junk_flag or "").strip().lower() not in ("blank", "junk", "duplicate"):
            if page_type:
                out["pageType"] = compose_page_type(page_type, subtype) or None
            if category:
                out["codeable"] = _CODEABLE_DISPLAY.get(str(category))
            out["dosFrom"] = _fmt_date(dos_from) or NOT_FOUND
            out["dosTo"] = _fmt_date(dos_to) if dos_from else NOT_FOUND
            out["specialty"] = specialty or None
            key = str(encounter_type or "").strip().lower()
            out["encounterType"] = (_ENCOUNTER_DISPLAY.get(key, encounter_type) or None) if key else None
    if answered("readability"):
        out["readable"] = _truth(readable)
    # 2026-12-23 (user: "Duplicates: logic and LLM calls"): the duplicate LLM's verdict, Final (LLM)'s own -- Yes
    # (Duplicate of N, or Junk like a Junk original) or No; greyed where the LLM decided.
    duplicate = detail.get("duplicate") if isinstance(detail.get("duplicate"), dict) else {}
    if answered("duplicate"):
        out["isDuplicate"] = bool(duplicate.get("duplicate")) and duplicate.get("flag") != "junk"
        if duplicate.get("duplicate") and duplicate.get("original_page_name"):
            out["duplicateOf"] = str(duplicate["original_page_name"])
        if duplicate.get("duplicate") and duplicate.get("flag") == "junk":
            out["blankOrJunk"] = _blank_junk_ui("junk", None)[0]
            out["codeable"] = "Non-Codable"
    # 2026-12-20 (user: "why is the rotation LLM's answer not shown?"): the rotation LLM's turn (llm_detail.rotation,
    # written by llm_final from quality_detail.rotation.r1); a turned page is never mirrored in Final (LLM).
    rotation = detail.get("rotation") if isinstance(detail.get("rotation"), dict) else {}
    if answered("rotation") and rotation.get("turn") is not None:
        out["orientationAngle"] = float(rotation["turn"]) % 360
        out["mirrored"] = False
    if answered("dos"):
        out["dosFrom"] = _fmt_date(dos_from) or NOT_FOUND
        out["dosTo"] = _fmt_date(dos_to) if dos_from else NOT_FOUND
    if answered("signature"):
        signed_now = _truth(signed)
        out["providerSignature"] = None if signed_now is None else "Yes" if signed_now else "No"
        out["providerName"] = provider or None
        out["providerCredentials"] = credentials or None
    # 2026-12-13 (user: "Anyone else compares final?"): the codability and specialty Final (LLM) holds, also when
    # a rule (not an LLM answer) set them -- a Progress Note always Codable, a type's fixed specialty.
    if category and "codeable" not in out:
        out["codeable"] = _CODEABLE_DISPLAY.get(str(category))
    if specialty and "specialty" not in out:
        out["specialty"] = specialty
    member_detail = detail.get("member") if isinstance(detail.get("member"), dict) else {}
    if answered("member"):
        # 2026-12-15 (user: "If i send 2 and it has 1 - it should do that"): the LLM's own list of other people,
        # empty too -- Final's other names are never carried into Final (LLM) once the LLM answered.
        out["memberOtherNames"] = person_names(member_detail.get("other_names") or [])
    if answered("member"):
        match = _truth(member_match)
        out["memberMatch"] = None if match is None else "Yes" if match else "No"
        out["memberName"] = member_name or None
        out["memberDob"] = (str(member_dob)[:10] if isinstance(member_dob, str) else _fmt_date(member_dob)) or None
        # 2026-12-27 (user, member spec): two or more different DOBs -- every one, the manifest's first.
        dob_list = [str(d)[:10] for d in member_detail.get("dob_list") or [] if d]
        if len(dob_list) > 1:
            out["memberDob"] = "; ".join(dob_list)
        # 2027-01-02 (user: "Illegble (No) for both name and DOB"): a handwritten name the LLM could not read that is
        # not the member's -- the DOB read with it is Illegible too (the pipeline keeps member_dob empty).
        if member_detail.get("illegible_dob") and not out["memberDob"]:
            out["memberDob"] = "Illegible"
    # 2026-12-12 (user): the fields sent to the LLM whose answer was not used (rejected, ambiguous,
    # failed) -- shown in a lighter gray than an answer.
    used = {"page_type" if k == "encounter_page_type" else k for k in detail if answered(k)}
    sent = sorted({"page_type" if k == "encounter_page_type" else k for k, v in detail.items()
                   if isinstance(v, dict) and v.get("method") not in (None, "not_sent", "checked")} - used)
    if sent:
        out["sent"] = sent
    # 2026-12-20 (user: "I just want the fields LLM was asked about the page in grey"): the questions whose answer
    # Final (LLM) used, so the page greys those rows only.
    if used:
        out["used"] = sorted(used)
    if out:
        out["confidences"] = {k: float(v["confidence"]) for k, v in detail.items()
                              if isinstance(v, dict) and isinstance(v.get("confidence"), (int, float))}
        out["reasons"] = {k: str(v.get("reason") or "")[:300] for k, v in detail.items()
                          if isinstance(v, dict) and v.get("reason")}
    return out or None


def imaging_document(
    folder_id: str,
    pages: Sequence[tuple[int, str]],
    db_fields: dict[str, dict[str, Any]],
    manifest: ImagingManifestDetails | None,
    verification: ImagingVerificationDetails | None,
    stage_flags: dict[str, bool],
    attach_truth: Callable[[list[ImagingPageResult]], list[ImagingPageResult]],
    chart_sequence: dict[str, Any] | None = None,
) -> ImagingDocumentResponse:
    """The imaging panel: the page skeleton with each page's overlay fields, ground truth
    (``attach_truth``), manifest, verification and which sections have run."""
    page_files = [(num, Path(name)) for num, name in pages]
    merged: list[ImagingPageResult] = []
    for page in empty_imaging_pages(page_files):
        hit = db_fields.get(page.fileName) or db_fields.get(page.fileName.lower())
        if not hit:
            stem = Path(page.fileName).stem
            for key, val in db_fields.items():
                if Path(key).stem == stem:
                    hit = val
                    break
        merged.append(page.model_copy(update=hit) if hit else page)
    merged = inherit_duplicate_blank_junk(merged)
    merged = attach_truth(merged)

    # "Processed" means the stage wrote rows — not that it found a value.
    # Using non-empty memberName/dosFrom here made empty-but-finished charts
    # show "Yet to Process" instead of "Not Found".
    sections = ImagingSectionsProcessed(
        member=stage_flags["member"] or verification is not None,
        dos=stage_flags["dos"],
        hw=stage_flags["hw"] or any(p.handwrittenOrPrinted for p in merged),
        quality=stage_flags["quality"]
        or any(p.pageQualityTag or p.pageQualityConfidence is not None for p in merged),
        rotation=stage_flags["rotation"]
        or any(p.orientationAngle is not None or p.tiltAngle is not None for p in merged),
        junk=stage_flags["junk"]
        or any(p.blankOrJunk is not None or p.isDuplicate is not None for p in merged),
        codeable=stage_flags["codeable"] or any(p.isCodeable is not None for p in merged),
        encounter=stage_flags["encounter"] or any(p.encounterType is not None for p in merged),
        sequencing=stage_flags["sequencing"] or any(p.actualSequence is not None for p in merged),
        verification=verification is not None,
    )

    return ImagingDocumentResponse(
        folder_id=folder_id,
        manifest=manifest or ImagingManifestDetails(),
        verification=verification,
        verifications=[verification] if verification else [],
        pages=merged,
        sectionsProcessed=sections,
        chartSequence=chart_sequence_details(chart_sequence),
    )


def chart_sequence_details(row: dict[str, Any] | None) -> ChartSequence | None:
    """A chart_sequencing_results row (2026-12-19, user) -> ChartSequence; None when the stage has not written it."""
    if not row or not row.get("sequence_method"):
        return None

    def num(key: str) -> float | None:
        try:
            return None if row.get(key) is None else float(row[key])
        except (TypeError, ValueError):
            return None

    def whole(key: str) -> int | None:
        value = num(key)
        return None if value is None else int(value)

    return ChartSequence(method=str(row["sequence_method"]), confidence=num("confidence"),
                         minConfidence=num("min_confidence"), pOutOfOrder=num("p_out_of_order"),
                         pagesMoved=whole("pages_moved"), mainPages=whole("main_pages"))


def empty_section_flags() -> dict[str, bool]:
    return {key: False for key in SECTION_FLAG_KEYS}


# ---------------------------------------------------------------------------
# page images
# ---------------------------------------------------------------------------

def page_locations(rows: Sequence[tuple]) -> dict[int, tuple]:
    """Location rows (blob_container, blob_path, output_path, page_name, page_number,
    use_corrected, image_path), in page order → page_number → (container, blob_path,
    output_path, page_name, use_corrected, image_path, ingest_index)."""
    by_num: dict[int, tuple] = {}
    for idx, (container, blob_path, output_path, page_name, db_num, use_corrected, image_path) in enumerate(
        rows, start=1
    ):
        num = int(db_num or idx)
        by_num.setdefault(
            num,
            (
                (container or "").strip(),
                blob_path,
                output_path,
                str(page_name),
                bool(use_corrected),
                str(image_path or ""),
                idx,
            ),
        )
    return by_num


def page_type_debug(axes: dict[str, Any]) -> dict[str, Any] | None:
    """The Debug tab's page classification row from ``page_classification.axes`` (leaf.py's ``leaf`` dict)."""
    leaf = axes.get("leaf") if isinstance(axes.get("leaf"), dict) else {}

    def top(items: Any) -> list[dict[str, Any]]:
        out = []
        for item in (items or [])[:5]:
            if isinstance(item, dict) and item.get("path"):
                score = item.get("score")
                out.append({"path": str(item["path"]),
                            "score": float(score) if isinstance(score, (int, float)) else None})
        return out

    rule = leaf.get("priority_rule")
    hits = leaf.get("hits") if isinstance(leaf.get("hits"), dict) else {}
    out = {
        "decidedBy": axes.get("decided_by"),
        "how": leaf.get("how"),
        "leaf": leaf.get("leaf"),
        "confidence": axes.get("page_type_confidence"),
        "tier": (leaf.get("agreement") or {}).get("tier") if isinstance(leaf.get("agreement"), dict) else None,
        "modelSource": leaf.get("model_source"),
        "modelTop": top(leaf.get("model_top")),
        "keywordTop": top(leaf.get("keyword_top")),
        "titleL1": axes.get("title_l1"),
        "rule": (rule.get("rule") if isinstance(rule, dict) else None) or ", ".join(axes.get("rules") or []) or None,
        "deciding": leaf.get("deciding") if isinstance(leaf.get("deciding"), (str, list)) else None,
        "hits": {str(k): [str(h) for h in (v if isinstance(v, list) else [v])][:8] for k, v in list(hits.items())[:4]},
    }
    return out if any(v for v in out.values()) else None
