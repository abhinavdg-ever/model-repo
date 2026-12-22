"""Algo output for Manual Review read straight from Postgres, many charts per
query.

Reading a chart through repo.get_imaging costs a dozen round trips (manifest,
verification, sections, ground truth, …) -- over a second a chart against a
remote database, minutes for a few hundred. Manual Review needs only the page
values, so one query fetches every page of a batch of charts. Values are
mapped as PostgresFolderRepository.get_imaging maps them (page type, "Not
Sure" codability, sequencing), so they match what the chart view shows.
"""

from __future__ import annotations

from pathlib import Path

from datetime import datetime

from app.core.schemas import ImagingDocumentResponse, ImagingPageResult
from app.services.db import connection

# Charts fetched per query: big enough to cut round trips, small enough that
# the first rows reach the screen quickly.
BATCH = 25

_PAGES = r"""
SELECT c.chart_name,
       COALESCE(p.page_number,
                NULLIF(regexp_replace(split_part(p.page_name, '.', 1), '\D', '', 'g'), '')::int)
           AS page_number,
       p.page_name,
       -- Extracted = Extracted (LLM assist) when the pipeline llm_assist stage ran (2026-12-05)
       (CASE WHEN /*LLM*/TRUE AND to_jsonb(m) ->> 'llm_method' IS NOT NULL THEN to_jsonb(m) ->> 'llm_name' ELSE m.extracted_name END), (CASE WHEN /*LLM*/TRUE AND to_jsonb(m) ->> 'llm_method' IS NOT NULL THEN (to_jsonb(m) ->> 'llm_dob')::date ELSE m.extracted_dob END), m.extracted_member_id,
       (CASE WHEN /*LLM*/TRUE AND to_jsonb(d) ->> 'llm_method' IS NOT NULL THEN (to_jsonb(d) ->> 'llm_dos_from')::date ELSE d.date_of_service_from END), (CASE WHEN /*LLM*/TRUE AND to_jsonb(d) ->> 'llm_method' IS NOT NULL THEN (to_jsonb(d) ->> 'llm_dos_to')::date ELSE d.date_of_service_to END),
       (CASE WHEN /*LLM*/TRUE AND to_jsonb(b) ->> 'llm_method' = 'llm' THEN (to_jsonb(b) ->> 'llm_blank_junk_flag') ELSE b.blank_junk_flag END), (CASE WHEN /*LLM*/TRUE AND to_jsonb(b) ->> 'llm_method' = 'llm' THEN (to_jsonb(b) ->> 'llm_junk_subtype') ELSE b.junk_subtype END),
       -- Extracted page type = the LLM answer where it answered (2026-12-08)
       pc.id IS NOT NULL, (CASE WHEN /*LLM*/TRUE AND to_jsonb(pc) ->> 'llm_method' = 'llm' THEN to_jsonb(pc) ->> 'llm_page_type' ELSE pc.page_type END), (CASE WHEN /*LLM*/TRUE AND to_jsonb(pc) ->> 'llm_method' = 'llm' THEN to_jsonb(pc) ->> 'llm_page_subtype' ELSE pc.page_subtype END), (CASE WHEN /*LLM*/TRUE AND to_jsonb(pc) ->> 'llm_method' = 'llm' THEN to_jsonb(pc) ->> 'llm_classification_category' ELSE pc.classification_category END),
       f.page_type, f.page_subtype, f.classification_category, f.dos_from, f.dos_to,
       s.id IS NOT NULL, COALESCE(s.original_page_number, p.page_number), s.seq,
       f.provider_name, f.signature_present, to_jsonb(f) ->> 'provider_credentials',
       to_jsonb(f) -> 'signers', to_jsonb(f) ->> 'provider_version',
       to_jsonb(q) ->> 'document_type', q.printed_or_handwritten,
       b.duplicate_of_page_id IS NOT NULL, b.reason,
       a.extraction_fields -> 'fields' -> 'member_id',
       to_jsonb(f) -> 'confidences', q.quality_detail -> 'confidences',
       to_jsonb(f) ->> 'blank_junk_flag'
  FROM chart_list c
  JOIN page_list p ON p.chart_id = c.id
  LEFT JOIN member_extraction_results m ON m.page_id = p.id
  LEFT JOIN dos_extraction_results d ON d.page_id = p.id
  LEFT JOIN blank_junk_classification b ON b.page_id = p.id AND b.is_final
  LEFT JOIN page_classification pc ON pc.page_id = p.id
  LEFT JOIN imaging_final f ON f.page_id = p.id
  LEFT JOIN page_sequencing_results s ON s.page_id = p.id
  LEFT JOIN ocr_quality_results q ON q.page_id = p.id
  LEFT JOIN additional_page_details a ON a.page_id = p.id
 WHERE c.chart_name = ANY(%s)
 ORDER BY c.chart_name, 2
"""

_LAST_RUN = "SELECT chart_name, updated_at FROM chart_list WHERE chart_name = ANY(%s)"


class FailedChart:
    """In ``fetch``'s documents: a chart one of whose pages could not be read (2026-11-25, user:
    one bad chart must not stop a Manual Review). Loading it raises; the other charts of the
    batch are unaffected."""

    def __init__(self, detail: str) -> None:
        self.detail = detail


def _page(row: tuple) -> ImagingPageResult:
    from app.store.postgres.repository import _blank_junk_ui, _fmt_date
    from app.services.accuracy_cache import _CODEABLE, _confidences, _text
    from app.services import final_source
    from app.services.imaging_overlays import compose_page_type, page_type_fields, signer_fields

    (
        _chart, page_number, page_name,
        name, dob, member_id, dos_from, dos_to,
        flag, junk_subtype,
        classified, page_type, subtype, category,
        final_type, final_subtype, final_category, final_from, final_to,
        sequenced, current_seq, actual_seq,
        provider, signed, credentials, signers, version,
        document_type, printed_or_handwritten,
        names_original, bj_reason, *extra,
    ) = row
    id_rows = extra[0] if extra else None  # additional_page_details member_id rows (2026-11-03)
    # The Final and stage-1 measured confidences (2026-11-25): Manual Review's brackets. Numbers
    # only, as the Accuracy view reads them: imaging_final.confidences also holds nested detail
    # (member_raw: {member_dob: {raw, source}}) that ImagingPageResult rejects.
    final_conf = _confidences(extra[1]) if len(extra) > 1 else None
    measured_conf = _confidences(extra[2]) if len(extra) > 2 else None
    # The signature rows' provider(s) (imaging_final), as the chart view shows them.
    people = signer_fields(signers, _text(provider), credentials, version)
    provider_name, provider_credentials = people.get("providerName"), people.get("providerCredentials")
    blank, duplicate, shown_type = _blank_junk_ui(_text(flag), _text(junk_subtype))
    # 2026-12-23 (user: "Duplicates: logic and LLM calls"): Final (LLM) / Client score their own duplicate verdict
    # (imaging_final_llm's, which the duplicate LLM may have changed); Final keeps the duplicates stage's.
    layer_flag = _text(extra[3]) if len(extra) > 3 else None
    if layer_flag and final_source.llm():
        duplicate = layer_flag == "duplicate"
        if layer_flag == "junk" and _text(flag) != "junk":
            blank, _dup, shown_type = _blank_junk_ui("junk", _text(junk_subtype))
    codeable = None
    if classified:
        # A classified page shows its own type; blank category reads Not Sure.
        shown_type = compose_page_type(_text(page_type), _text(subtype)) or shown_type
        key = _text(category) or ""
        codeable = _CODEABLE.get(key, key or "Not Sure")
    if (shown_type or "").strip() == "Not Available" and not codeable:
        codeable = "Not Sure"  # a main page with no classification row
    final_key = _text(final_category) or ""
    return ImagingPageResult(
        pageNumber=int(page_number),
        fileName=_text(page_name) or f"{page_number}.jpg",
        memberName=_text(name),
        memberDob=_fmt_date(dob),
        memberId=all_member_ids(_text(member_id), id_rows),
        dosFrom=_fmt_date(dos_from),
        dosTo=_fmt_date(dos_to),
        blankOrJunk=blank,
        isDuplicate=duplicate,
        # "Copy of N" (2026-11-11, user); there are no Partials any more.
        isPartialDuplicate=False,
        isDuplicateContent=False,  # no Copy of N / Partial any more (2026-12-21, user)
        pageType=shown_type,
        isCodeable=codeable,
        currentSequence=int(current_seq) if sequenced and current_seq is not None else None,
        actualSequence=int(actual_seq) if sequenced and actual_seq is not None else None,
        finalPageType=compose_page_type(_text(final_type), _text(final_subtype)) or None,
        finalCodeable=_CODEABLE.get(final_key, final_key or None) if final_key else None,
        # 2026-12-04 (user): a Final DOS imaging_final left empty is Not Found.
        finalDosFrom=_fmt_date(final_from) or ("Not Found" if final_conf is not None else None),
        finalDosTo=_fmt_date(final_to) if final_from else ("Not Found" if final_conf is not None else None),
        providerName=provider_name or None,
        providerCredentials=provider_credentials or None,
        providerSignature=None if signed is None else ("Yes" if signed else "No"),
        # The chart view's Type: document_type (Printed / Handwritten / Form /
        # Visual / Blank), else the older printed_or_handwritten label.
        documentType=page_type_fields(document_type, None, None).get("documentType"),
        handwrittenOrPrinted=_hw_label(printed_or_handwritten),
        finalConfidences=final_conf,
        measuredConfidences=measured_conf,
    )


def all_member_ids(chosen: str | None, rows: object) -> str | None:
    """2026-11-03 (user): every member ID the page carries, the member stage's own first, each
    value once, joined with " | " -- Manual Review matches the ground truth against any of them
    (field_comparator._values_match) and shows the one that matched."""
    from app.services.excel_compare.normalizer import _identifier_core, same_identifier_core
    from app.services.extraction_review import _chosen

    ids: list[str] = []
    seen: list[str] = []
    for value in [chosen or "", *(str(r.get("value") or "") for r in _chosen(rows))]:
        value = value.strip()
        key = _identifier_core(value) or value.casefold()
        # 968645600-00, 968645600 and 96864560000 are one ID (2026-11-10, user).
        if value and value.upper() not in ("N/A", "NA", "-") and not any(
                k == key or same_identifier_core(k, key) for k in seen):
            seen.append(key)
            ids.append(value)
    return " | ".join(ids) or chosen


def with_every_member_id(doc, data_root, folder_id: str):
    """Local Mode (2026-11-03, user): the chart view's pages with every member ID each page
    carries (staging/extraction.json, the member_id rows), as all_member_ids gives them in
    Production Mode. A chart without the file keeps its pages as they were."""
    import json

    from app.services.extraction_review import _folder_dir, _page_fields, _page_for

    from fastapi import HTTPException

    try:
        path = _folder_dir(Path(data_root), folder_id) / "staging" / "extraction.json"
        payload = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None
    except (HTTPException, OSError, ValueError):
        payload = None
    staged = payload.get("pages") if isinstance(payload, dict) else None
    if not isinstance(staged, dict) or doc is None:
        return doc
    pages = [
        page.model_copy(update={"memberId": all_member_ids(
            page.memberId, _page_fields(_page_for(staged, page.fileName or f"{page.pageNumber}.jpg")).get("member_id"))})
        for page in doc.pages
    ]
    return doc.model_copy(update={"pages": pages})


def _hw_label(value: object) -> str | None:
    """printed_or_handwritten as PostgresFolderRepository.get_imaging shows it."""
    label = str(value or "").strip().lower()
    if not label:
        return None
    if "hand" in label:
        return "Handwritten"
    if "uncertain" in label:
        return "Uncertain"
    if "mix" in label:
        return "Mixed"
    return "Printed"


def fetch(
    database_url: str, db_schema: str, chart_names: list[str]
) -> tuple[dict[str, ImagingDocumentResponse], dict[str, datetime | None]]:
    """(chart -> its pages as a slim document, chart -> last run) for charts in
    chart_list. A chart with no pages there is absent from the documents."""
    from app.services.imaging_overlays import inherit_duplicate_blank_junk

    pages: dict[str, list[ImagingPageResult]] = {}
    failed: dict[str, str] = {}
    with connection(database_url, db_schema) as conn, conn.cursor() as cur:
        from app.services import extracted_mode

        from app.services import final_source

        ready = final_source.table_ready(cur, database_url) if final_source.llm() else False
        cur.execute(final_source.sql(extracted_mode.sql(_PAGES), ready=ready), (chart_names,))
        for row in cur.fetchall():
            if row[1] is None:
                continue  # no page number to match on
            chart = str(row[0])
            if chart in failed:
                continue
            try:
                pages.setdefault(chart, []).append(_page(row))
            except Exception as exc:  # noqa: BLE001 - this chart only, not the batch
                failed[chart] = f"page {row[1]}: {exc}".splitlines()[0][:300]
                pages.pop(chart, None)
        cur.execute(_LAST_RUN, (chart_names,))
        last_run = {str(name): updated for name, updated in cur.fetchall()}
    documents = {
        chart: ImagingDocumentResponse.model_construct(
            folder_id=chart,
            pages=inherit_duplicate_blank_junk(chart_pages),
            verifications=[],
            verification=None,
        )
        for chart, chart_pages in pages.items()
    }
    documents.update({chart: FailedChart(detail) for chart, detail in failed.items()})  # type: ignore[misc]
    return documents, last_run
