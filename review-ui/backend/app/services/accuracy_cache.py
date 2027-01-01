"""Accuracy rows from v_accuracy_page.

The view joins page_ground_truth to the pipeline page. This module reads
those rows for charts that are on disk and turns them into the slim
documents the screen scores. Nothing is written back.
"""

from __future__ import annotations

import logging
import re
import threading
import time
from datetime import datetime
from pathlib import Path

from app.store.postgres.repository import _blank_junk_ui, _fmt_date
from app.core.config import Settings
from app.core.schemas import (
    with_service_window,
    AccuracyChartPayload,
    AccuracyReportResponse,
    FolderSummary,
    ImagingDocumentResponse,
    ImagingManifestDetails,
    ImagingPageResult,
    ImagingSectionsProcessed,
    PageGroundTruth,
)
from app.services.chart_run_batch import database_url_usable
from app.services.chart_tags import chart_languages
from app.services.db import connection
from app.services.folder_list import FolderListParams, build_folder_list
from app.services import semantic
from app.services.classification_agreement import tier as agreement_tier
from app.services.ground_truth import GroundTruthSource, latest_bulk_labels, spell_codeable
from app.services.imaging_overlays import (
    compose_page_type,
    display_page_type,
    inherit_duplicate_blank_junk,
    signer_fields,
)

_ready: set[tuple[str, str]] = set()
# The view as created for each database: every to_jsonb(row) ->> 'column' read resolved to the column
# itself, or NULL where the database has no such column (2026-12-13, user: the report query called
# to_jsonb on whole rows for every page, about 12 minutes on the VM).
_views: dict[tuple[str, str], str] = {}
_view_columns: dict[tuple[str, str, bool], frozenset[str]] = {}
_table_columns: dict[tuple[str, str], dict[str, set[str]]] = {}

_TABLE_OF = {"m": "member_extraction_results", "d": "dos_extraction_results",
             "b": "blank_junk_classification", "pc": "page_classification",
             "q": "ocr_quality_results", "f": "imaging_final"}
_JSONB_READ = re.compile(r"to_jsonb\((\w+)\) (->>?) '(\w+)'")
_VIEW_HAS = re.compile(r"to_jsonb\(v_accuracy_page\) \? '(\w+)'")


def _columns(cur, table: str) -> set[str]:
    cur.execute("SELECT column_name FROM information_schema.columns "
                "WHERE table_name = %s AND table_schema = ANY(current_schemas(false))", (table,))
    return {str(r[0]) for r in cur.fetchall()}


def resolve_reads(sql_text: str, columns: dict[str, set[str]]) -> str:
    """``to_jsonb(x) ->> 'col'`` -> ``x.col::text`` (``-> 'col'`` -> ``to_jsonb(x.col)``), or a typed
    NULL where ``x`` has no such column; ``to_jsonb(v_accuracy_page) ? 'col'`` -> TRUE / FALSE."""
    def one(m: re.Match) -> str:
        alias, op, col = m.groups()
        have = columns.get(alias)
        if have is None:
            return m.group(0)
        if col not in have:
            return "NULL::text" if op == "->>" else "NULL::jsonb"
        ref = col if alias == "v_accuracy_page" else f"{alias}.{col}"
        return f"({ref})::text" if op == "->>" else f"to_jsonb({ref})"

    out = _JSONB_READ.sub(one, sql_text)
    have = columns.get("v_accuracy_page")
    if have is not None:
        out = _VIEW_HAS.sub(lambda m: "TRUE" if m.group(1) in have else "FALSE", out)
    return out
_ready_lock = threading.Lock()

logger = logging.getLogger("review_ui.accuracy")

_CODEABLE = {
    "codeable": "Codable",
    "non_codeable": "Non-Codable",
    "discharge_summary": "Discharge",
    "discharge_frequency": "Discharge",
    "not_sure": "Not Sure",
}

# Kept in step with the statement at the bottom of schema/schema.sql.
_VIEW = """
CREATE OR REPLACE VIEW v_accuracy_page AS
SELECT
    g.chart_name,
    g.page_number,
    g.source_page_id,
    c.updated_at AS chart_updated_at,
    g.member_name,
    g.member_dob,
    g.member_id,
    g.dos_from AS gt_dos_from,
    g.dos_to AS gt_dos_to,
    g.encounter_type,
    g.page_type AS gt_page_type,
    g.codeable AS gt_codeable,
    g.blank_page,
    g.junk_page,
    g.is_invoice,
    g.page_sequence,
    g.rotation,
    g.is_visible,
    g.rendering_provider,
    g.provider_signature,
    pl.page_name,
    -- Extracted = Extracted (LLM assist) when llm_assist ran (2026-12-05), else the raw value.
    (CASE WHEN to_jsonb(m) ->> 'llm_method' IS NOT NULL THEN to_jsonb(m) ->> 'llm_name'
          ELSE m.extracted_name END)::VARCHAR(255)            AS extracted_name,
    (CASE WHEN to_jsonb(m) ->> 'llm_method' IS NOT NULL THEN (to_jsonb(m) ->> 'llm_dob')::date
          ELSE m.extracted_dob END)                           AS extracted_dob,
    m.extracted_member_id,
    (CASE WHEN to_jsonb(d) ->> 'llm_method' IS NOT NULL THEN (to_jsonb(d) ->> 'llm_dos_from')::date
          ELSE d.date_of_service_from END)                    AS date_of_service_from,
    (CASE WHEN to_jsonb(d) ->> 'llm_method' IS NOT NULL THEN (to_jsonb(d) ->> 'llm_dos_to')::date
          ELSE d.date_of_service_to END)                      AS date_of_service_to,
    -- Extracted = the LLM's blank / junk verdict when it answered (2026-12-08), else the stage's.
    (CASE WHEN to_jsonb(b) ->> 'llm_method' = 'llm' THEN to_jsonb(b) ->> 'llm_blank_junk_flag'
          ELSE b.blank_junk_flag END)::VARCHAR(20)            AS blank_junk_flag,
    (CASE WHEN to_jsonb(b) ->> 'llm_method' = 'llm' THEN to_jsonb(b) ->> 'llm_junk_subtype'
          ELSE b.junk_subtype END)::VARCHAR(50)               AS junk_subtype,
    -- "Page Type (Sub-type)", the shape review-ui shows; a pre-taxonomy row
    -- already holds that string in page_subtype.
    -- Extracted page type = the LLM's when it answered (2026-12-08, user), else the stage's.
    (CASE WHEN (CASE WHEN to_jsonb(pc) ->> 'llm_method' = 'llm' THEN to_jsonb(pc) ->> 'llm_page_type' ELSE pc.page_type END) IS NOT NULL AND (CASE WHEN to_jsonb(pc) ->> 'llm_method' = 'llm' THEN to_jsonb(pc) ->> 'llm_page_type' ELSE pc.page_type END) <> (CASE WHEN to_jsonb(pc) ->> 'llm_method' = 'llm' THEN to_jsonb(pc) ->> 'llm_page_subtype' ELSE pc.page_subtype END)
          THEN (CASE WHEN to_jsonb(pc) ->> 'llm_method' = 'llm' THEN to_jsonb(pc) ->> 'llm_page_type' ELSE pc.page_type END) || ' (' || (CASE WHEN to_jsonb(pc) ->> 'llm_method' = 'llm' THEN to_jsonb(pc) ->> 'llm_page_subtype' ELSE pc.page_subtype END) || ')'
          ELSE COALESCE((CASE WHEN to_jsonb(pc) ->> 'llm_method' = 'llm' THEN to_jsonb(pc) ->> 'llm_page_subtype' ELSE pc.page_subtype END), (CASE WHEN to_jsonb(pc) ->> 'llm_method' = 'llm' THEN to_jsonb(pc) ->> 'llm_page_type' ELSE pc.page_type END)) END)::VARCHAR(200) AS page_subtype,
    (CASE WHEN to_jsonb(pc) ->> 'llm_method' = 'llm' THEN to_jsonb(pc) ->> 'llm_classification_category'
          ELSE pc.classification_category END)::VARCHAR(20)  AS classification_category,
    (
        SELECT mm.external_member_id
          FROM manifest_member_list mm
         WHERE mm.record_id = g.chart_name
         ORDER BY mm.id
         LIMIT 1
    ) AS external_member_id,
    (
        EXISTS (SELECT 1 FROM member_extraction_results mx WHERE mx.chart_id = c.id)
        OR EXISTS (SELECT 1 FROM member_verification_summary vx WHERE vx.chart_id = c.id)
    ) AS member_known,
    EXISTS (SELECT 1 FROM dos_extraction_results dx WHERE dx.chart_id = c.id) AS dos_known,
    EXISTS (SELECT 1 FROM blank_junk_classification bx WHERE bx.chart_id = c.id) AS junk_known,
    EXISTS (SELECT 1 FROM page_classification px WHERE px.chart_id = c.id) AS codeable_known,
    g.updated_at AS ground_truth_updated_at,
    q.orientation_angle,
    EXISTS (SELECT 1 FROM ocr_quality_results qx WHERE qx.chart_id = c.id) AS rotation_known,
    f.page_type AS final_page_type,
    f.page_subtype AS final_page_subtype,
    f.classification_category AS final_category,
    f.dos_from AS final_dos_from,
    f.dos_to AS final_dos_to,
    g.provider_credentials AS gt_provider_credentials,
    -- The signature rows' provider and credentials, as the page view shows them.
    f.provider_name AS final_provider_name,
    to_jsonb(f) ->> 'provider_credentials' AS final_provider_credentials,
    to_jsonb(f) -> 'signers' AS final_signers,
    to_jsonb(f) ->> 'provider_version' AS final_provider_version,
    -- Provider Signature accuracy: did the pipeline find a signature ('true' / 'false';
    -- NULL on a database whose imaging_final has no such column).
    to_jsonb(f) ->> 'signature_present' AS final_signature_present,
    -- Is Visible from the page-tag model (NULL = not measured), for Visibility Match %.
    q.is_visible AS algo_is_visible,
    -- The reviewer's Is Duplicate (Yes / Partial / No), for Duplicate accuracy (2026-11-13).
    g.is_duplicate AS gt_is_duplicate,
    -- Each metric's Final confidence, for the page / chart confidence level (2026-11-19, user;
    -- NULL on a database whose imaging_final has no such column).
    to_jsonb(f) -> 'confidences' AS final_confidences,
    -- Stage 1's measured confidences (orientation ...), for the Orientation confidence.
    q.quality_detail -> 'confidences' AS measured_confidences,
    -- The page classifier's model / keyword agreement (2026-11-24, user): Agreement view.
    jsonb_build_object('tier', pc.axes #>> '{leaf,agreement,tier}', 'leaf', pc.axes #>> '{leaf,leaf}',
                       'model_source', pc.axes #>> '{leaf,model_source}',
                       'model_top', pc.axes #> '{leaf,model_top}', 'keyword_top', pc.axes #> '{leaf,keyword_top}')
        AS classification_agreement,
    -- Readability (2026-11-28, schema/migrations/2026-11-28.sql): the same two columns at the
    -- end as schema.sql's view, read through to_jsonb so a database without them still works.
    -- A replaced view must keep every column it had: without these the replace failed
    -- ("cannot drop columns from view") once the migration had added them (2026-11-29).
    to_jsonb(q) -> 'is_readable'                              AS algo_is_readable,
    to_jsonb(f) ->> 'readability_rule'                        AS final_readability_rule,
    -- Extracted without the LLM assist (2026-12-05): review-ui's "No LLM" switch.
    m.extracted_name                                          AS raw_extracted_name,
    m.extracted_dob                                           AS raw_extracted_dob,
    d.date_of_service_from                                    AS raw_date_of_service_from,
    d.date_of_service_to                                      AS raw_date_of_service_to,
    -- 2026-12-08: blank / junk without the LLM assist (the stage's own verdict).
    b.blank_junk_flag                                         AS raw_blank_junk_flag,
    b.junk_subtype                                            AS raw_junk_subtype,
    -- the page type as the classifier left it (2026-12-08), for No LLM
    (CASE WHEN pc.page_type IS NOT NULL AND pc.page_type <> pc.page_subtype
          THEN pc.page_type || ' (' || pc.page_subtype || ')'
          ELSE COALESCE(pc.page_subtype, pc.page_type) END)::VARCHAR(200) AS raw_page_subtype,
    pc.classification_category                                AS raw_classification_category
FROM page_ground_truth g
LEFT JOIN chart_list c
       ON c.chart_name = g.chart_name
LEFT JOIN LATERAL (
    SELECT p.id, p.page_name
      FROM page_list p
     WHERE p.chart_id = c.id
       AND (
            p.page_name = g.source_page_id
         OR split_part(p.page_name, '.', 1) = g.page_number::text
       )
     ORDER BY (p.page_name IS NOT DISTINCT FROM g.source_page_id) DESC, p.id
     LIMIT 1
) pl ON TRUE
LEFT JOIN member_extraction_results m ON m.page_id = pl.id
LEFT JOIN dos_extraction_results d ON d.page_id = pl.id
-- The table, not v_page_blank_junk_final: its llm_* columns (2026-12-08) are not in the view.
LEFT JOIN blank_junk_classification b ON b.page_id = pl.id AND b.is_final
LEFT JOIN page_classification pc ON pc.page_id = pl.id
LEFT JOIN ocr_quality_results q ON q.page_id = pl.id
LEFT JOIN imaging_final f ON f.page_id = pl.id
"""

_SELECT_TEMPLATE = """
SELECT chart_name, page_number, source_page_id,
       member_name, member_dob, member_id,
       gt_dos_from, gt_dos_to, encounter_type, gt_page_type, gt_codeable,
       blank_page, junk_page, is_invoice, page_sequence, rotation,
       is_visible, rendering_provider, provider_signature,
       page_name, {extracted}, extracted_member_id,
       {dates},
       {blank_junk}, {page_type},
       external_member_id, member_known, dos_known, junk_known, codeable_known,
       ground_truth_updated_at,
       orientation_angle, rotation_known,
       final_page_type, final_page_subtype, final_category, final_dos_from, final_dos_to,
       gt_provider_credentials, final_provider_name, final_provider_credentials, final_signers,
       final_provider_version, final_signature_present, algo_is_visible, gt_is_duplicate,
       final_confidences, measured_confidences, classification_agreement,
       to_jsonb(v_accuracy_page) -> 'algo_is_readable', to_jsonb(v_accuracy_page) ->> 'final_readability_rule'
  FROM v_accuracy_page
 WHERE chart_name = ANY(%s)
 ORDER BY chart_name, page_number
"""


# Extracted: LLM (the view's extracted_* columns) or No LLM (its raw_* columns, 2026-12-05); a
# view from before 2026-12-05 has no raw_* columns and serves its extracted_* ones.
_RAW = "(to_jsonb(v_accuracy_page) ->> '{column}')"
_SELECT = _SELECT_TEMPLATE.format(extracted="extracted_name, extracted_dob",
                                  dates="date_of_service_from, date_of_service_to",
                                  blank_junk="blank_junk_flag, junk_subtype",
                                  page_type="page_subtype, classification_category")
_SELECT_RAW = _SELECT_TEMPLATE.format(
    # 2026-12-14: every column named as in _SELECT, so the Final (LLM) overlay finds them (unnamed, Postgres
    # called them all "case" and the overlay missed the Blank / Junk flag).
    # 2026-12-08: the page type as the classifier left it (a view from before then serves the LLM's).
    page_type=(f"(CASE WHEN to_jsonb(v_accuracy_page) ? 'raw_page_subtype' "
               f"THEN {_RAW.format(column='raw_page_subtype')} ELSE page_subtype END) AS page_subtype, "
               f"(CASE WHEN to_jsonb(v_accuracy_page) ? 'raw_classification_category' "
               f"THEN {_RAW.format(column='raw_classification_category')} ELSE classification_category END) AS classification_category"),
    # 2026-12-08: blank / junk as the stage left it (a view from before then serves the LLM's).
    blank_junk=(f"(CASE WHEN to_jsonb(v_accuracy_page) ? 'raw_blank_junk_flag' "
                f"THEN {_RAW.format(column='raw_blank_junk_flag')} ELSE blank_junk_flag END) AS blank_junk_flag, "
                f"(CASE WHEN to_jsonb(v_accuracy_page) ? 'raw_junk_subtype' "
                f"THEN {_RAW.format(column='raw_junk_subtype')} ELSE junk_subtype END) AS junk_subtype"),
    extracted=(f"(CASE WHEN to_jsonb(v_accuracy_page) ? 'raw_extracted_name' THEN {_RAW.format(column='raw_extracted_name')} "
               "ELSE extracted_name END) AS extracted_name, "
               f"(CASE WHEN to_jsonb(v_accuracy_page) ? 'raw_extracted_dob' THEN {_RAW.format(column='raw_extracted_dob')}::date "
               "ELSE extracted_dob END) AS extracted_dob"),
    dates=(f"(CASE WHEN to_jsonb(v_accuracy_page) ? 'raw_date_of_service_from' "
           f"THEN {_RAW.format(column='raw_date_of_service_from')}::date ELSE date_of_service_from END) AS date_of_service_from, "
           f"(CASE WHEN to_jsonb(v_accuracy_page) ? 'raw_date_of_service_to' "
           f"THEN {_RAW.format(column='raw_date_of_service_to')}::date ELSE date_of_service_to END) AS date_of_service_to"))


# 2026-12-04 (user: the Confidence Analysis must score a page as the page view does): what the
# page view's overlay (store/rows.py) adds that v_accuracy_page lacks -- the stage confidences
# (Blank / Junk, the Extracted page type, codability and DOS) and the Final review fields
# (short_page: never Very High).
_PAGE_CONFIDENCE_INPUTS = """
SELECT c.chart_name, p.page_name, (CASE WHEN /*LLM*/TRUE AND to_jsonb(b) ->> 'llm_method' = 'llm' THEN (to_jsonb(b) ->> 'llm_blank_junk_flag') ELSE b.blank_junk_flag END), (CASE WHEN /*LLM*/TRUE AND to_jsonb(b) ->> 'llm_method' = 'llm' THEN (to_jsonb(b) ->> 'llm_junk_subtype') ELSE b.junk_subtype END),
       (CASE WHEN /*LLM*/TRUE AND to_jsonb(b) ->> 'llm_method' = 'llm' THEN (to_jsonb(b) ->> 'llm_confidence')::numeric ELSE b.confidence END),
       -- 2026-12-10 (user: the top's confidence and the analysis' must agree): page type and DOS
       -- confidence as the page view reads them (repository.py): the LLM's where it answered.
       (CASE WHEN /*LLM*/TRUE AND to_jsonb(pc) ->> 'llm_method' = 'llm'
             THEN (to_jsonb(pc) ->> 'llm_confidence')::numeric ELSE pc.confidence END),
       to_jsonb(pc) -> 'axes' ->> 'codeability_confidence',
       (CASE WHEN /*LLM*/TRUE AND to_jsonb(d) ->> 'llm_method' IN ('llm', 'not_found', 'rejected')
             THEN (to_jsonb(d) ->> 'llm_confidence')::numeric ELSE d.confidence END),
       to_jsonb(f) -> 'review_fields',
       -- 2026-12-09 (user): Final's member and encounter type, as the page view reads them
       -- (finalView scores member / encounter / provider on these, never the extraction's).
       f.page_id IS NOT NULL, to_jsonb(f) ->> 'member_name', to_jsonb(f) ->> 'member_dob',
       to_jsonb(f) ->> 'member_id', to_jsonb(f) ->> 'encounter_type',
       to_jsonb(f) ->> 'provider_confidence',
       -- 2026-12-13 (user: "Check for all the metrics"): the specialty (page type's partial match) and the
       -- member match (Final (LLM)'s two-people No), as the page view reads them.
       to_jsonb(f) ->> 'specialty', to_jsonb(f) ->> 'member_match',
       -- 2026-12-14 (user: "If 2 names - Yes and No - it should match with GT = No as in frontend"): the page's
       -- other names, so the summary sees the second person as the page view does.
       to_jsonb(m) -> 'other_names',
       -- 2026-12-14 (user): the Algo. sequence, for the Confidence Analysis' Page Sequencing tab.
       s.seq
  FROM chart_list c
  JOIN page_list p ON p.chart_id = c.id
  LEFT JOIN member_extraction_results m ON m.page_id = p.id
  LEFT JOIN blank_junk_classification b ON b.page_id = p.id AND b.is_final
  LEFT JOIN page_classification pc ON pc.page_id = p.id
  LEFT JOIN dos_extraction_results d ON d.page_id = p.id
  LEFT JOIN imaging_final f ON f.page_id = p.id
  LEFT JOIN page_sequencing_results s ON s.page_id = p.id
 WHERE c.chart_name = ANY(%s)
"""


# Final (LLM), the second call (2026-12-13, user: "have like 2 calls - one for final and one with LLM"):
# the report runs on Final (the view, as fast as Final), then this reads imaging_final_llm alone for the
# same charts and its values replace Final's on every page it has a row for (a page without one keeps
# Final, as final_source does). The reads are resolved like the view's (a missing column is NULL).
# Each column: (the report column it replaces, the read).
_LLM_FINAL_COLUMNS = (
    ("final_page_type", "to_jsonb(f) ->> 'page_type'"),
    ("final_page_subtype", "to_jsonb(f) ->> 'page_subtype'"),
    ("final_category", "to_jsonb(f) ->> 'classification_category'"),
    ("final_dos_from", "(to_jsonb(f) ->> 'dos_from')::date"),
    ("final_dos_to", "(to_jsonb(f) ->> 'dos_to')::date"),
    ("final_provider_name", "to_jsonb(f) ->> 'provider_name'"),
    ("final_provider_credentials", "to_jsonb(f) ->> 'provider_credentials'"),
    ("final_signers", "to_jsonb(f) -> 'signers'"),
    ("final_provider_version", "to_jsonb(f) ->> 'provider_version'"),
    ("final_signature_present", "to_jsonb(f) ->> 'signature_present'"),
    ("final_confidences", "to_jsonb(f) -> 'confidences'"),
    # 2026-12-20 (user: "why is the rotation LLM's answer not shown?"): Final (LLM)'s turn; kept when it has none.
    ("orientation_angle", "to_jsonb(f) ->> 'orientation_angle'"),
    # 2026-12-13 (user: "The app still shows them as wrong in summary"): a page the LLM made Main again (or
    # Blank / Junk) is scored on Final (LLM)'s verdict, as the page shows it. Kept when Final (LLM) has none.
    ("blank_junk_flag", "to_jsonb(f) ->> 'blank_junk_flag'"),
    # The LLM's readability (Final (LLM)); kept when it has none.
    ("algo_is_readable", "to_jsonb(f) ->> 'is_readable'"),
    ("final_readability_rule", "to_jsonb(f) ->> 'readability_rule'"),
)
# The confidence inputs' Final cells (_PAGE_CONFIDENCE_INPUTS from review_fields on), in order.
_LLM_INPUT_COLUMNS = (
    "to_jsonb(f) -> 'review_fields'", "TRUE", "to_jsonb(f) ->> 'member_name'",
    "to_jsonb(f) ->> 'member_dob'", "to_jsonb(f) ->> 'member_id'", "to_jsonb(f) ->> 'encounter_type'",
    "to_jsonb(f) ->> 'provider_confidence'", "to_jsonb(f) ->> 'specialty'", "to_jsonb(f) ->> 'member_match'",
    # The other people Final (LLM) found, else the extraction's -- an empty list from Final (LLM) falls back too
    # (2026-12-14, user: 65247852_55368231 pages 3 / 13 / 26 scored Yes, Page Details showed the second patient).
    # 2026-12-15 (user: "If i send 2 and it has 1 - it should do that"): once the LLM answered the member, its list
    # stands, empty too; the fallback is only for a page the LLM did not answer.
    "CASE WHEN to_jsonb(f) -> 'llm_detail' -> 'member' ->> 'method' IN ('llm', 'not_found', 'non_codable') "
    "THEN COALESCE(to_jsonb(f) -> 'llm_detail' -> 'member' -> 'other_names', '[]'::jsonb) "
    "ELSE to_jsonb(m) -> 'other_names' END",
)
_INPUT_FINAL_AT = 8
_LLM_FINAL = (
    "SELECT c.chart_name, p.page_name, "
    + ", ".join([read for _name, read in _LLM_FINAL_COLUMNS] + list(_LLM_INPUT_COLUMNS))
    + """
  FROM imaging_final_llm f
  JOIN chart_list c ON c.id = f.chart_id
  JOIN page_list p ON p.id = f.page_id
  LEFT JOIN member_extraction_results m ON m.page_id = f.page_id
 WHERE c.chart_name = ANY(%s)
"""
)


def _llm_final(cur, names: list[str], columns: set[str], source: str = "") -> dict[tuple[str, str], tuple]:
    """(chart, page) -> the page's imaging_final_llm values (_LLM_FINAL_COLUMNS, then the inputs').
    ``source``: Client's (final_source, 2026-12-16) -- Final with the LLM's DOS and Blank / Junk -- read in
    place of imaging_final_llm."""
    statement = _LLM_FINAL
    if source:
        from app.services import final_source

        statement = statement.replace("FROM imaging_final_llm f", f"FROM {final_source._page_source(source, None)} f")
    cur.execute(resolve_reads(statement, {"f": columns}), (names,))
    return {(str(row[0]), str(row[1])): tuple(row[2:]) for row in cur.fetchall()}


def _with_llm_final(rows: list[tuple], names: list[str], llm: dict[tuple[str, str], tuple]) -> list[tuple]:
    """The report rows with each page's Final cells from Final (LLM) where it has a row.
    ``names``: the report's column names (the last one is final_readability_rule, unnamed there)."""
    at = {name: i for i, name in enumerate(names)}
    at["final_readability_rule"] = len(names) - 1
    at.setdefault("algo_is_readable", len(names) - 2)
    slots = [at.get(name) for name, _read in _LLM_FINAL_COLUMNS]
    out = []
    for row in rows:
        hit = llm.get((str(row[0]), str(row[19])))
        if hit is None:
            out.append(row)
            continue
        cells = list(row)
        for (name, _read), slot, value in zip(_LLM_FINAL_COLUMNS, slots, hit):
            if slot is None or (name in ("blank_junk_flag", "algo_is_readable", "orientation_angle") and value in (None, "")):
                continue
            cells[slot] = value
        # 2026-12-13 (user: "Non Codable not match"): a page Final (LLM) calls Blank / Junk is Non-Codable (older
        # runs left its category as Final's).
        flag_at = at.get("blank_junk_flag")
        if flag_at is not None and str(cells[flag_at] or "").strip().lower() in ("blank", "junk") and "final_category" in at:
            cells[at["final_category"]] = "non_codeable"
        out.append(tuple(cells))
    return out


def _inputs_with_llm_final(rows: list[tuple], llm: dict[tuple[str, str], tuple]) -> list[tuple]:
    """The confidence inputs with the Final cells from Final (LLM) where the page has a row."""
    skip = len(_LLM_FINAL_COLUMNS)
    out = []
    for row in rows:
        hit = llm.get((str(row[0]), str(row[1])))
        # The cells after Final's (the Algo. sequence) are the page's own; Final (LLM) has none.
        tail = tuple(row[_INPUT_FINAL_AT + len(_LLM_INPUT_COLUMNS):])
        out.append(row if hit is None else tuple(row[:_INPUT_FINAL_AT]) + tuple(hit[skip:]) + tail)
    return out

def _match_text(value: object) -> str | None:
    """imaging_final_llm.member_match as the page view shows it: Yes / No, else None."""
    text = str(value).strip().lower() if value is not None else ""
    return "Yes" if text in ("true", "t", "1") else "No" if text in ("false", "f", "0") else None


def _encounter_display(value: object) -> str | None:
    """imaging_final.encounter_type's code as review-ui shows it (store/rows.py _ENCOUNTER_DISPLAY)."""
    from app.store.rows import _ENCOUNTER_DISPLAY

    key = str(value or "").strip().lower()
    return (_ENCOUNTER_DISPLAY.get(key, _text(value)) or None) if key else None


def _confidence_inputs(rows: list[tuple]) -> dict[tuple[str, str], dict[str, object]]:
    """(chart, page) -> the page view's stage confidences and review fields, set as store/rows.py
    sets them: Blank / Junk's on every page (also the page type's on a Blank / Junk page); the
    classification's page type and codability and the DOS only on a page not Blank / Junk (an
    Invoice junk page keeps its DOS)."""
    out: dict[tuple[str, str], dict[str, object]] = {}
    for chart, page, flag, subtype, bj_conf, pt_conf, cod_conf, dos_conf, review, *final in rows:
        has_final, member_name, member_dob, member_id, encounter_type, provider_conf, specialty, member_match, others, seq = (
            list(final) + [None] * 10)[:10]
        flag_text = str(flag or "").strip().lower()
        junk = flag_text in ("blank", "junk")
        invoice = flag_text == "junk" and str(subtype or "") == "Invoice"
        values: dict[str, object] = {}
        if bj_conf is not None:
            values["blankJunkConfidence"] = float(bj_conf)
            values["pageTypeConfidence"] = float(bj_conf)
        if not junk:
            if pt_conf is not None:
                values["pageTypeConfidence"] = float(pt_conf)
            cod = _float(cod_conf)
            if cod is not None:
                values["codabilityConfidence"] = cod
        if dos_conf is not None and (not junk or invoice):
            values["dosConfidence"] = float(dos_conf)
        if isinstance(review, list):
            values["reviewFields"] = [str(k) for k in review]
        if has_final:
            values.update(hasFinal=True, finalMemberName=_text(member_name),
                          finalMemberDob=(str(member_dob)[:10] if member_dob else None),
                          finalMemberId=_text(member_id), finalEncounterType=_encounter_display(encounter_type),
                          finalProviderSignatureConfidence=_float(provider_conf),
                          finalSpecialty=_text(specialty), finalMemberMatch=_match_text(member_match))
        from app.store.rows import person_names

        names = person_names(others)
        if names:
            values["memberOtherNames"] = names
        if seq is not None:
            values["actualSequence"] = int(seq)
        out[(str(chart), str(page))] = values
    return out


# Duplicate page -> the page it duplicates, so a duplicate scores with its original's
# Blank/Junk tag (as review-ui shows it). Also the Partials (2026-11-13, user): a 100% text
# match a hard block kept a normal page ("Copy of N" before), for Duplicate accuracy.
_DUPLICATES = """
SELECT c.chart_name, p.page_name, orig.page_name, b.blank_junk_flag = 'duplicate'
  FROM v_page_blank_junk_final b
  JOIN chart_list c ON c.id = b.chart_id
  JOIN page_list p ON p.id = b.page_id
  JOIN page_list orig ON orig.id = b.duplicate_of_page_id
 WHERE c.chart_name = ANY(%s)
   AND (b.blank_junk_flag = 'duplicate'
        OR (b.blank_junk_flag IN ('not_blank_junk', 'junk')
            AND b.reason LIKE '%%duplicate_content_of_page_id:%%'))
"""


# Position in a _SELECT row of each ground-truth cell, by page_ground_truth column.
_GT_CELLS = {
    "member_name": 3, "member_dob": 4, "member_id": 5, "dos_from": 6, "dos_to": 7,
    "encounter_type": 8, "page_type": 9, "codeable": 10, "blank_page": 11,
    "junk_page": 12, "is_invoice": 13, "page_sequence": 14, "rotation": 15,
    "is_visible": 16, "rendering_provider": 17, "provider_signature": 18,
    "provider_credentials": 42, "is_duplicate": 49,
}
_GT_UPDATED_AT = 34


def _with_bulk_labels(rows: list[tuple], bulk: dict) -> list[tuple]:
    """Rows whose ground truth is the page's latest bulk upload. A page with
    no bulk upload drops out: it has only manual labels."""
    out: list[tuple] = []
    for row in rows:
        hit = bulk.get((str(row[0]), int(row[1])))
        if hit is None:
            continue
        labels, loaded_at = hit
        cells = list(row)
        for column, index in _GT_CELLS.items():
            value = labels.get(column)
            cells[index] = None if value is None else str(value)
        cells[_GT_UPDATED_AT] = loaded_at
        out.append(tuple(cells))
    return out


def _ensure(conn, database_url: str, db_schema: str) -> None:
    key = (database_url, db_schema)
    if key in _ready:
        return
    with _ready_lock:
        if key in _ready:
            return
        from app.services.db import quick_ddl

        with conn.cursor() as cur:
            _table_columns[key] = {alias: _columns(cur, table) for alias, table in _TABLE_OF.items()}
        view = resolve_reads(_VIEW, _table_columns[key])
        _views[key] = view
        # 2026-12-22 (user: "reviewui is causing db to be stuck on deployment"): the replace used to run inside the
        # report's own transaction, holding an exclusive lock on the view until the report finished -- a deployment's
        # migrate.sql queued behind it and every query behind that. Now: a 3 s lock timeout, committed at once; a
        # view the database already has (newer, or locked) is kept when it fails.
        quick_ddl(conn, "accuracy_snapshot drop", lambda cur: cur.execute("DROP TABLE IF EXISTS accuracy_snapshot"))
        quick_ddl(conn, "v_accuracy_page replace", lambda cur: cur.execute(view))
        _ready.add(key)


# A chart still running has half-written results; it joins the report once done.
_RUNNING = frozenset({"IN_PROGRESS", "IMAGING_IN_PROGRESS"})


def _eligible(settings: Settings) -> list[FolderSummary]:
    """Charts with ground truth that are not running. Local Mode also needs the chart's
    folder in the workspace; Production Mode takes chart_list alone. Each carries its run,
    batch and chart metadata (Source / Measure / Retrieval) for the filters."""
    production = settings.is_production_mode
    data_root = settings.resolved_data_root
    root = data_root if isinstance(data_root, Path) else Path(data_root)
    listed = build_folder_list(
        database_url=settings.database_url,
        db_schema=settings.db_schema,
        data_root=None if production else root,
        full_local_rows=None,
        params=FolderListParams(sort="filename", sort_dir="asc"),
        metadata_dir=None if production else settings.resolved_metadata_root,
    )
    # 2026-12-17 (user): Spanish charts were left out here; since 2026-12-18 (user: "an Option for language in the
    # Chart column") every chart comes with its language and the Accuracy View filters (Spanish off by default).
    return [
        folder
        for folder in listed.items
        if folder.ground_truth_available
        and (production or folder.on_disk)
        and folder.ocr_status not in _RUNNING
    ]


def _languages(settings: Settings) -> dict[str, str]:
    """Each chart's chart_list.language (2026-12-18, user); none when it cannot be read -- a filter, never a reason
    to fail the report."""
    try:
        return chart_languages(settings.database_url, settings.db_schema)
    except Exception:  # noqa: BLE001
        return {}


def _text(value: object) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _labels(value: str | None) -> list[str]:
    """A ground-truth cell can name several page types, split by ``;`` or ``|``."""
    return [part.strip() for part in re.split(r"[;|]", value or "") if part.strip()]


def _predicted(composed: str | None) -> list[str]:
    """Every name in a composed page type, outermost first:
    ``"Progress Note (Office Visit)"`` -> ``["Progress Note", "Office Visit"]``;
    ``"Lab Report/Result (Radiology) (CT Scan Report)"`` -> the three levels."""
    text = (composed or "").strip()
    head = re.split(r"\s*\(", text, maxsplit=1)[0].strip()
    inner = [part.strip() for part in re.findall(r"\(([^()]+)\)", text)]
    return [name for name in [head, *inner] if name]


def _page_type_semantic(gt_page_type: str | None, encounter_type: str | None,
                        composed: str | None) -> float | None:
    """Best semantic similarity between the ground-truth page type (the
    Encounter Type column, else Page Type) and the predicted type / sub-type."""
    expected = _labels(_text(encounter_type) or _text(gt_page_type))
    actual = _predicted(_text(composed))
    if not expected or not actual:
        return None
    return semantic.best_similarity(expected, actual)


def _signed(value: object) -> str | None:
    """imaging_final.signature_present as Yes / No; None when the database has no value."""
    if value is None:
        return None
    if isinstance(value, bool):
        return "Yes" if value else "No"
    folded = str(value).strip().lower()
    if folded in ("true", "t", "1", "yes"):
        return "Yes"
    if folded in ("false", "f", "0", "no"):
        return "No"
    return None


def _float(value: object) -> float | None:
    try:
        return None if value is None else float(value)
    except (TypeError, ValueError):
        return None


def _confidences(value: object) -> dict[str, float] | None:
    """imaging_final.confidences as {metric: number}, or None."""
    if isinstance(value, str):
        import json

        try:
            value = json.loads(value)
        except ValueError:
            return None
    if not isinstance(value, dict):
        return None
    out = {str(k): float(v) for k, v in value.items() if isinstance(v, (int, float)) and not isinstance(v, bool)}
    return out or None


def _page(row: tuple, extra: tuple = ()) -> ImagingPageResult:
    (
        _chart, page_number, source_page_id,
        member_name, member_dob, member_id,
        gt_dos_from, gt_dos_to, encounter_type, gt_page_type, gt_codeable,
        blank_page, junk_page, is_invoice, page_sequence, rotation,
        is_visible, rendering_provider, provider_signature,
        page_name, extracted_name, extracted_dob, extracted_member_id,
        dos_from, dos_to,
        blank_flag, junk_subtype, page_subtype, category,
        _manifest_id, _member_known, _dos_known, _junk_known, _codeable_known,
    ) = row
    file_name = _text(page_name) or _text(source_page_id) or f"{page_number}.jpg"
    blank, _dup, junk_type = _blank_junk_ui(
        _text(blank_flag), _text(junk_subtype)
    )
    subtype = _text(page_subtype)
    page_type = display_page_type(subtype) if subtype else junk_type
    key = _text(category) or ""
    is_codeable = _CODEABLE.get(key, key or None) if key or subtype else None
    if (_text(blank_flag) or "").strip().lower() in ("blank", "junk"):
        # 2026-12-10 (user: the page's confidence on top and in the analysis must match): a Blank /
        # Junk page has no codability of its own, as the page view (store/rows.py skips its
        # classification) -- else a differing Final codability capped it at 90% here only.
        is_codeable = None
    (
        orientation, _rotation_known,
        final_type, final_subtype, final_category, final_from, final_to,
        gt_provider_credentials, final_provider, final_credentials, final_signers, final_version,
        final_signed, algo_visible, gt_duplicate, final_confidences, measured_confidences,
        classification_agreement, algo_readable, readability_rule,
    ) = (tuple(extra) + (None,) * 20)[:20]
    final_key = _text(final_category) or ""
    people = signer_fields(final_signers, _text(final_provider), final_credentials, final_version)
    provider_name, provider_credentials = people.get("providerName"), people.get("providerCredentials")
    return ImagingPageResult(
        pageNumber=int(page_number),
        fileName=file_name,
        memberName=_text(extracted_name),
        memberDob=_fmt_date(extracted_dob),
        memberId=_text(extracted_member_id),
        dosFrom=_fmt_date(dos_from),
        dosTo=_fmt_date(dos_to),
        blankOrJunk=blank,
        pageType=page_type,
        isCodeable=is_codeable,
        pageTypeSemantic=_page_type_semantic(gt_page_type, encounter_type, page_subtype),
        orientationAngle=_float(orientation),
        finalPageType=compose_page_type(_text(final_type), _text(final_subtype)) or None,
        finalCodeable=_CODEABLE.get(final_key, final_key or None) if final_key else None,
        # 2026-12-04 (user): a Final DOS imaging_final left empty is Not Found.
        finalDosFrom=_fmt_date(final_from) or ("Not Found" if final_confidences is not None else None),
        finalDosTo=_fmt_date(final_to) if final_from else ("Not Found" if final_confidences is not None else None),
        providerName=provider_name or None,
        providerCredentials=provider_credentials or None,
        providerSignature=_signed(final_signed),
        # 2026-12-09: the same Final provider in the final* fields finalView scores.
        finalProviderName=provider_name or None,
        finalProviderCredentials=provider_credentials or None,
        finalProviderSigners=people.get("providerSigners") or None,
        finalProviderSignature=_signed(final_signed),
        isVisible=None if algo_visible is None else algo_visible in (True, "true", "t", "1"),
        isReadable=None if algo_readable is None else algo_readable in (True, "true", "t", "1"),
        readabilityRule=_text(readability_rule),
        finalConfidences=_confidences(final_confidences),
        measuredConfidences=_confidences(measured_confidences),
        classificationTier=agreement_tier(classification_agreement),
        groundTruth=PageGroundTruth(
            pageNumber=int(page_number),
            sourcePageId=_text(source_page_id),
            memberName=_text(member_name),
            memberDob=_text(member_dob),
            memberId=_text(member_id),
            dosFrom=_text(gt_dos_from),
            dosTo=_text(gt_dos_to),
            encounterType=_text(encounter_type),
            pageType=_text(gt_page_type),
            codeable=spell_codeable(_text(gt_codeable)),
            blankPage=_text(blank_page),
            junkPage=_text(junk_page),
            isInvoice=_text(is_invoice),
            pageSequence=_text(page_sequence),
            rotation=_text(rotation),
            isVisible=_text(is_visible),
            renderingProvider=_text(rendering_provider),
            providerSignature=_text(provider_signature),
            providerCredentials=_text(gt_provider_credentials),
            isDuplicate=_text(gt_duplicate),
        ),
    )


# A built report is reused for this long, so reopening the page (or Back from
# a chart) does not re-query Postgres. A ground-truth save here clears it at
# once; a pipeline run elsewhere shows up within the window, or on Refresh. Older than this, it is still shown
# while a new one is built in the background (2026-12-31).
REPORT_TTL_SEC = 60.0

_reports: dict[tuple[str, str, str], tuple[float, AccuracyReportResponse]] = {}
_reports_lock = threading.Lock()


_versions: dict[tuple, object] = {}

# What a report is built from changes when one of these tables does: a run writes Final, a reviewer saves ground truth.
_DATA_VERSION_SQL = (
    "SELECT (SELECT max(updated_at) FROM imaging_final), (SELECT max(updated_at) FROM imaging_final_llm), "
    "(SELECT max(updated_at) FROM page_ground_truth), (SELECT max(updated_at) FROM page_ground_truth_entry), "
    "(SELECT max(updated_at) FROM chart_ground_truth), (SELECT count(*) FROM chart_list)"
)


def _data_version(settings: Settings) -> object:
    """A stamp of the data under the report (latest run / Final / ground-truth change, chart count); None when it
    cannot be read (the report then falls back to its time-to-live)."""
    try:
        if not database_url_usable(settings.database_url):
            return None
        with connection(settings.database_url, settings.db_schema) as conn:
            with conn.cursor() as cur:
                cur.execute(_DATA_VERSION_SQL)
                return tuple(str(v) for v in cur.fetchone() or ())
    except Exception as exc:  # noqa: BLE001 -- the time-to-live still applies
        logger.debug("accuracy data version not read: %s", exc)
        return None


def clear_report_cache() -> None:
    with _reports_lock:
        _reports.clear()
        _versions.clear()


def load_report(
    settings: Settings, source: GroundTruthSource = "latest", fresh: bool = False,
    basis: str = "final", with_document: bool = True,
) -> AccuracyReportResponse:
    """The report, from the cache when it is under REPORT_TTL_SEC old and
    ``fresh`` is not asked for. On Cosmos (2026-11-08) it is built chart by chart from the
    same imaging document the chart view reads (_build_report_cosmos)."""
    from app.core.config import get_settings
    from app.services import backend

    # The deployment's DB_BACKEND, or the admin's Postgres / Cosmos switch (2026-11-15).
    on_cosmos = backend.reads_cosmos() if settings is get_settings() else getattr(settings, "db_backend", "postgres") == "cosmos"
    from app.services import extracted_mode

    # Extracted: LLM or No LLM (2026-12-05) builds its own report.
    from app.services import final_source

    from app.services import tag_archive
    from app.services import deployment_choice

    key = ("cosmos" if on_cosmos else settings.database_url, settings.db_schema, source, extracted_mode.mode(),
           final_source.mode(), tag_archive.showing(), deployment_choice.key(), basis)
    asked = time.monotonic()

    # 2027-01-01 (user: "I am having to signout and sign in to refresh"): a cached report is reused only while the data
    # under it is unchanged (a chart re-run or a ground-truth save since it was built rebuilds it before answering).
    version = None if on_cosmos else _data_version(settings)

    def build() -> AccuracyReportResponse:
        built_on = version
        report = (_build_report_cosmos(settings, source, basis) if on_cosmos
                  else _scored_postgres(_build_report(settings, source), basis))
        with _reports_lock:
            _reports[key] = (time.monotonic(), report)
            _versions[key] = built_on
        return report

    if not fresh:
        with _reports_lock:
            cached = _reports.get(key)
            if cached and version is not None and _versions.get(key) != version:
                cached = None
        if cached and asked - cached[0] < REPORT_TTL_SEC:
            return _slim(cached[1], with_document)
        # 2026-12-31 (user: "taking a little longer"; ~70 s for 1,600 charts): an older report is shown at once and
        # rebuilt in the background (one rebuild per key at a time); the next open gets the new one. Refresh (fresh)
        # still waits for a new build.
        if cached:
            _rebuild_in_background(key, build)
            return _slim(cached[1], with_document)
    # One build at a time per key: a second request (React StrictMode fires the
    # screen's fetch twice in dev) waits and takes the report built meanwhile.
    with _build_lock(key):
        with _reports_lock:
            cached = _reports.get(key)
        if cached and cached[0] >= asked:
            return _slim(cached[1], with_document)
        return _slim(build(), with_document)


_rebuilding: set[tuple] = set()


def _rebuild_in_background(key: tuple, build) -> None:
    """Run ``build`` on a thread unless one is already running for ``key``; the request's context (the Final /
    Extracted / deployment choices read from context variables) goes with it."""
    import contextvars

    with _reports_lock:
        if key in _rebuilding:
            return
        _rebuilding.add(key)
    context = contextvars.copy_context()

    def run() -> None:
        try:
            with _build_lock(key):
                context.run(build)
        except Exception as exc:  # noqa: BLE001 -- the old report stays; the next open tries again
            logger.warning("accuracy report background rebuild failed: %s", exc)
        finally:
            with _reports_lock:
                _rebuilding.discard(key)

    threading.Thread(target=run, name="accuracy-rebuild", daemon=True).start()


def _slim(report: AccuracyReportResponse, with_document: bool) -> AccuracyReportResponse:
    """Without the documents (2026-12-27: the browser shows the backend's scores; QA scoring still asks for them)."""
    if with_document:
        return report
    return report.model_copy(update={"charts": [
        c.model_copy(update={"document": None, "confidencePages": None}) if c.scored is not None else c
        for c in report.charts]})


def _scored_postgres(report: AccuracyReportResponse, basis: str) -> AccuracyReportResponse:
    """Each chart scored by services/accuracy_scoring (the frontend's scoreChart, ported)."""
    from app.services.accuracy_scoring import report_input, score_chart

    charts = []
    for chart in report.charts:
        scored = None
        if chart.document is not None:
            try:
                scored = score_chart(report_input(chart.document.model_dump(mode="json")), chart_id=chart.chartId,
                                     chart_name=chart.chartName, mode=basis,
                                     confidence_pages=[p.model_dump(mode="json") for p in chart.confidencePages or []])
            except Exception as exc:  # noqa: BLE001 -- the browser scores this chart instead
                logger.warning("accuracy scoring failed for %s: %s", chart.chartName, exc)
        charts.append(chart.model_copy(update={"scored": scored}))
    return report.model_copy(update={"charts": charts})


_build_locks: dict[tuple, threading.Lock] = {}


def _build_lock(key: tuple) -> threading.Lock:
    with _reports_lock:
        return _build_locks.setdefault(key, threading.Lock())


# Each chart's manifest member: its first row, as the external_member_id column of _SELECT.
_MANIFEST_MEMBERS = """
SELECT DISTINCT ON (mm.record_id) mm.record_id, mm.member_name, mm.member_dob,
       to_jsonb(mm) ->> 'measure', to_jsonb(mm) ->> 'service_note'
  FROM manifest_member_list mm
 WHERE mm.record_id = ANY(%s)
 ORDER BY mm.record_id, mm.id
"""

# 2026-12-17 (user; Service Year): each page's continuity document, so a page with no date takes its encounter's.
_DOCUMENTS = """
SELECT c.chart_name, p.page_name, (to_jsonb(k) ->> 'document_seq')::int
  FROM page_continuity_results k
  JOIN page_list p ON p.id = k.page_id
  JOIN chart_list c ON c.id = p.chart_id
 WHERE c.chart_name = ANY(%s)
"""


def _iso(value: object) -> str | None:
    if value is None:
        return None
    if hasattr(value, "isoformat"):
        return value.isoformat()[:10]
    text = str(value).strip()
    return text or None


def _build_report(settings: Settings, source: GroundTruthSource) -> AccuracyReportResponse:
    from app.services import extracted_mode

    if not database_url_usable(settings.database_url):
        raise RuntimeError("database is not configured")
    eligible = _eligible(settings)
    languages = _languages(settings)
    if not eligible:
        return AccuracyReportResponse(charts=[])
    names = [folder.id for folder in eligible]
    with connection(settings.database_url, settings.db_schema) as conn:
        _ensure(conn, settings.database_url, settings.db_schema)
        with conn.cursor() as cur:
            from app.services import final_source

            # Final (LLM) is a second call (_llm_final) over the Final report, never the view
            # rebuilt on imaging_final_llm (2026-12-13, user: that was slow; Final was fine).
            ready = final_source.table_ready(cur, settings.database_url) if final_source.llm() else False
            # The view's columns, so the select names them instead of reading each row through to_jsonb.
            col_key = (settings.database_url, settings.db_schema, False)
            if col_key not in _view_columns:
                cur.execute("SELECT * FROM v_accuracy_page LIMIT 0")
                _view_columns[col_key] = frozenset(d.name for d in cur.description)
            select = resolve_reads(_SELECT if extracted_mode.llm() else _SELECT_RAW,
                                   {"v_accuracy_page": set(_view_columns[col_key])})
            cur.execute(select, (names,))
            rows = cur.fetchall()
            report_columns = [d.name for d in cur.description]
            llm_final: dict[tuple[str, str], tuple] = {}
            if ready:
                if final_source.client():
                    llm_final = _llm_final(cur, names, _columns(cur, "imaging_final"), source=ready)
                else:
                    llm_final = _llm_final(cur, names, _columns(cur, "imaging_final_llm"))
                rows = _with_llm_final(rows, report_columns, llm_final)
            cur.execute(_DUPLICATES, (names,))
            duplicates = {(str(chart), str(page)): (str(original), bool(full))
                          for chart, page, original, full in cur.fetchall()}
            # The manifest member of each chart: member accuracy scores a name or DOB as
            # found only when it is this member's (2026-10-27, user).
            cur.execute(_MANIFEST_MEMBERS, (names,))
            notes: dict[str, tuple[str | None, str | None]] = {}
            members = {}
            for chart, name, dob, measure, note in cur.fetchall():
                members[str(chart)] = (_text(name), _iso(dob))
                notes[str(chart)] = (_text(measure), _text(note))
            documents: dict[tuple[str, str], int | None] = {}
            try:
                cur.execute("SAVEPOINT accuracy_documents")
                cur.execute(_DOCUMENTS, (names,))
                documents = {(str(chart), str(page)): seq for chart, page, seq in cur.fetchall()}
                cur.execute("RELEASE SAVEPOINT accuracy_documents")
            except Exception:  # an older database without continuity: no documents
                cur.execute("ROLLBACK TO SAVEPOINT accuracy_documents")
            inputs = resolve_reads(extracted_mode.sql(_PAGE_CONFIDENCE_INPUTS),
                                   _table_columns.get((settings.database_url, settings.db_schema), {}))
            cur.execute(inputs, (names,))
            confidence_inputs = _confidence_inputs(_inputs_with_llm_final(cur.fetchall(), llm_final))
        from app.services.chart_confidence import view_pages

        every_page = view_pages(settings.database_url, settings.db_schema, names)
        if source == "bulk_upload":
            rows = _with_bulk_labels(
                rows, latest_bulk_labels(conn, settings.database_url, names, settings.db_schema)
            )
    pages: dict[str, list[ImagingPageResult]] = {}
    sections: dict[str, ImagingSectionsProcessed] = {}
    manifests: dict[str, str | None] = {}
    verified: dict[str, datetime | None] = {}
    for row in rows:
        chart_name = str(row[0])
        page = _page(row[:34], row[35:])
        extra = confidence_inputs.get((chart_name, str(row[19])))
        if extra:
            page = page.model_copy(update=extra)
        seq = documents.get((chart_name, page.fileName))
        if seq is not None:
            page = page.model_copy(update={"documentSeq": seq})
        hit = duplicates.get((chart_name, page.fileName))
        if hit and hit[1]:
            page = page.model_copy(update={"isDuplicate": True, "duplicateOf": hit[0]})
        elif hit:
            # 2026-12-21 (user: "I dont want any partial to appear any more"): a Copy of N reads plain No.
            pass
        pages.setdefault(chart_name, []).append(page)
        sections[chart_name] = ImagingSectionsProcessed(
            member=bool(row[30]),
            dos=bool(row[31]),
            junk=bool(row[32]),
            codeable=bool(row[33]),
            rotation=bool(row[36]),
        )
        manifests[chart_name] = _text(row[29])
        moment = row[34]
        previous = verified.get(chart_name)
        if isinstance(moment, datetime) and (previous is None or moment > previous):
            verified[chart_name] = moment
    for chart_name, chart_pages in pages.items():
        # Provider credentials come with the row (imaging_final.provider_name), as the page
        # view shows them: no staging, no signature CSV.
        pages[chart_name] = inherit_duplicate_blank_junk(chart_pages)
    charts = [
        AccuracyChartPayload(
            chartId=folder.id,
            chartName=folder.name,
            lastUpdatedAt=folder.last_updated_at,
            lastVerifiedAt=verified.get(folder.id),
            runId=folder.run_id,
            batchId=folder.batch_id,
            projectScope=folder.project_scope,
            sourceName=folder.source_name,
            measure=folder.measure,
            rrMethod=folder.rr_method,
            tags=list(folder.tags),
            chartCluster=folder.chart_cluster,
            language=languages.get(folder.name),
            document=ImagingDocumentResponse(
                folder_id=folder.id,
                manifest=with_service_window(ImagingManifestDetails(
                    member=members.get(folder.id, (None, None))[0],
                    dob=members.get(folder.id, (None, None))[1],
                    memberId=manifests.get(folder.id),
                    measure=notes.get(folder.id, (None, None))[0],
                    serviceNote=notes.get(folder.id, (None, None))[1],
                )),
                pages=pages.get(folder.id, []),
                sectionsProcessed=sections.get(folder.id, ImagingSectionsProcessed()),
            ),
            confidencePages=_other_pages(every_page.get(folder.id, []), pages.get(folder.id, [])),
        )
        for folder in eligible
    ]
    return AccuracyReportResponse(charts=charts)


def _other_pages(every: list[dict], scored: list[ImagingPageResult]) -> list[ImagingPageResult]:
    """The chart's pages the report has no ground-truth row for (2026-12-10, user): the chart
    confidence counts every page, as the chart view's bar."""
    have = {page.fileName.lower() for page in scored}
    return [ImagingPageResult(**page) for page in every if str(page.get("fileName") or "").lower() not in have]


def _build_report_cosmos(settings: Settings, source: GroundTruthSource, basis: str = "final") -> AccuracyReportResponse:
    """The report on Cosmos, from each eligible chart's precomputed summary
    (store/cosmos/summaries.py: the chart view's imaging document with its ground truth, rebuilt
    only when the chart, its ground truth or its manifest changed). ``bulk_upload``: each page's
    latest spreadsheet load instead; a page with none has no ground truth."""
    from app.services import backend
    from app.store.cosmos import summaries

    review = backend.cosmos()
    eligible = _eligible(settings)
    languages = _languages(settings)
    found = summaries.current(review, [folder.id for folder in eligible])
    charts = []
    for folder in eligible:
        summary = found.get(folder.id)
        if summary is None:
            continue
        document = summaries.document(summary)
        if source == "bulk_upload":
            bulk = summaries.bulk_truth(summary)
            from app.services.ground_truth import _page_id

            document = document.model_copy(update={"pages": [
                page.model_copy(update={"groundTruth": bulk.get(_page_id(page.fileName))})
                for page in document.pages]})
        verified = summary.get("last_verified_at")
        try:
            from app.services import final_source
            from app.store.cosmos import scores

            scored = scores.scored(review, summary, document.model_dump(mode="json"), ground_truth=source,
                                   basis=basis, final=final_source.mode())
        except Exception as exc:  # noqa: BLE001 -- the browser scores this chart instead
            logger.warning("accuracy scoring failed for %s: %s", folder.name, exc)
            scored = None
        charts.append(AccuracyChartPayload(
            chartId=folder.id,
            chartName=folder.name,
            lastUpdatedAt=folder.last_updated_at,
            lastVerifiedAt=datetime.fromisoformat(str(verified).replace("Z", "+00:00")) if verified else None,
            runId=folder.run_id,
            batchId=folder.batch_id,
            projectScope=folder.project_scope,
            sourceName=folder.source_name,
            measure=folder.measure,
            rrMethod=folder.rr_method,
            tags=list(folder.tags),
            chartCluster=folder.chart_cluster,
            language=languages.get(folder.name),
            document=document,
            scored=scored,
        ))
    return AccuracyReportResponse(charts=charts)
