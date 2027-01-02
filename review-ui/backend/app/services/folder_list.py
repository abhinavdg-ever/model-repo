"""Paginated / filtered folder listing for the landing page.

Prefer ``chart_list`` summaries when ``DATABASE_URL`` is usable so Local Mode
does not walk every chart's pages/ocr/imaging tree on each request. Disk is
only used for charts missing from Postgres (light page count) or when no DB
is configured (full local scan as before).
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Literal, Optional, Sequence

# Every stage after Final OCR 2 is an imaging stage (the postgres adapter's set).
from app.store.postgres.repository import IMAGING_STAGES as _IMAGING_STAGES
from app.core.schemas import FolderSummary, OcrRunStatus
from app.services import backend
from app.services.chart_run_batch import (
    db_lookup_enabled,
    database_url_usable,
    with_run_batch_default,
)
from app.services.chart_metadata import chart_metadata_map
from app.services.chart_tags import chart_tags_map

# The metadata filters' option for a chart with no value.
BLANK_OPTION = "(Blank)"
from app.services.chart_review import reviewed_charts
from app.services.ground_truth import charts_with_ground_truth, ground_truth_page_counts
from app.services.db import connection


logger = logging.getLogger("review_ui.folder_list")

SortKey = Literal["filename", "pages", "updated"]
SortDir = Literal["asc", "desc"]

# Every image type core-pipeline downloads (config.IMAGE_SUFFIXES).
IMAGE_RE = re.compile(
    r"\.(jpe?g|jpe|jfif|png|webp|gif|bmp|dib|tiff?|jp2|j2k|pbm|pgm|ppm|pnm)$", re.IGNORECASE
)

# chart_list.status (+ current_stage) → landing pill. Mirrors postgres adapter.
_CHART_STATUS_TO_OCR: dict[str, str] = {
    "received": "QUEUED",
    "downloading": "IN_PROGRESS",
    "processing": "IN_PROGRESS",
    "completed": "IMAGING_COMPLETED",
    "failed": "FAILED",
    "needs_review": "IMAGING_COMPLETED",
    "rejected": "IMAGING_COMPLETED",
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


# 2026-12-26 (user: "show at the end of few stages (Stage 1/4).. dont show till 17.. some logical split"): the
# pipeline's stages in four phases, shown while a chart runs as "Stage 2/4 · Extraction".
RUN_PHASES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("Images & OCR", ("download", "rotation", "ocr_quality", "ocr_prelim", "ocr_final1", "ocr_final2",
                      "section_headers")),
    ("Extraction", ("kv_extract", "blank_junk", "member_verify", "page_subtype", "dos_extract")),
    ("Documents", ("llm_page_type", "llm_assist", "page_sequencing", "continuity", "duplicates", "encounter_type")),
    ("Final", ("imaging_final", "llm_final", "llm_encounter", "member_decision")),
)


def run_phase(status: str | None, current_stage: str | None) -> str | None:
    """'Stage k/4 · <phase>' for a chart that is running (status downloading / processing), else None. A chart still
    downloading is in phase 1; an unknown stage shows no phase."""
    key = str(status or "").lower()
    if key not in {"downloading", "processing"}:
        return None
    stage = "download" if key == "downloading" and not current_stage else str(current_stage or "").lower()
    for k, (label, stages) in enumerate(RUN_PHASES, start=1):
        if stage in stages:
            return f"Stage {k}/{len(RUN_PHASES)} · {label}"
    return None


def display_status(f: FolderSummary) -> str:
    """The landing Status: REVIEW_COMPLETED / REVIEW_IN_PROGRESS for a finished chart under review, else its run status."""
    if f.ocr_status == "IMAGING_COMPLETED":
        if f.reviewed:
            return "REVIEW_COMPLETED"
        if f.ground_truth_pages > 0:
            return "REVIEW_IN_PROGRESS"
    return f.ocr_status


def ocr_status_for(status: str | None, current_stage: str | None) -> OcrRunStatus:
    key = str(status or "").lower()
    mapped = _CHART_STATUS_TO_OCR.get(key, "QUEUED")
    if key == "processing" and str(current_stage or "").lower() in _IMAGING_STAGES:
        return "IMAGING_IN_PROGRESS"  # type: ignore[return-value]
    return mapped  # type: ignore[return-value]


# The History columns' own values (2026-11-05, user: filters on those columns).
REVIEWED_OPTIONS = ["Yes", "No"]
TRUTH_OPTIONS = ["Yes", "No"]


def reviewed_label(f: FolderSummary) -> str:
    """Marked Reviewed in History (chart_review) or not."""
    return REVIEWED_OPTIONS[0] if f.reviewed else REVIEWED_OPTIONS[1]


def truth_label(f: FolderSummary) -> str:
    """Has any ground truth saved or not."""
    return TRUTH_OPTIONS[0] if f.ground_truth_available else TRUTH_OPTIONS[1]


@dataclass
class FolderListParams:
    q: str = ""
    status: list[str] = field(default_factory=list)
    run: list[str] = field(default_factory=list)
    batch: list[str] = field(default_factory=list)
    source: list[str] = field(default_factory=list)
    measure: list[str] = field(default_factory=list)
    retrieval: list[str] = field(default_factory=list)
    scope: list[str] = field(default_factory=list)
    # 2026-11-07 (user): charts with any of these tags ("(Blank)": charts with none).
    tag: list[str] = field(default_factory=list)
    # 2026-11-15 (user): chart_list.chart_cluster ("(Blank)": charts not clustered).
    cluster: list[str] = field(default_factory=list)
    # 2026-11-05 (user): Reviewed / Not Reviewed and With / No Ground Truth.
    reviewed: list[str] = field(default_factory=list)
    truth: list[str] = field(default_factory=list)
    # Only charts last run at or after this moment (None = any time).
    run_after: Optional[datetime] = None
    # 2026-12-30 (user: the Last Run At calendar's To day): and at or before this (None = till now).
    run_before: Optional[datetime] = None
    # 2026-11-25 (user): the Pages column (page_count, inclusive) and the Confidence column:
    # levels (High / Medium / Low, "(Blank)" = not scored) and a % range on the shown value.
    pages_min: Optional[int] = None
    pages_max: Optional[int] = None
    confidence: list[str] = field(default_factory=list)
    confidence_min: Optional[int] = None
    confidence_max: Optional[int] = None
    # 2026-11-25 (user): the QA Ground Truth column (Yes / No), shown to the testing user.
    qa: list[str] = field(default_factory=list)
    # 2026-12-20 (user: "remove spanish toggle in chart dropdown"): leave out charts whose chart_list.language is spanish.
    remove_spanish: bool = False
    # 2026-12-21 (user: "same as that of Accuracy View"): the Chart column's Language filter (language_label).
    language: list[str] = field(default_factory=list)
    # 2027-01-01 (user: "Reviewers see only theirs"): only charts allocated to this user (None = all).
    assigned_user_id: Optional[int] = None
    sort: SortKey = "updated"
    sort_dir: SortDir = "desc"
    limit: Optional[int] = None  # None / <=0 → return all matching
    offset: int = 0


def language_label(value: Optional[str]) -> str:
    """chart_list.language as the filter shows it (Accuracy View's languageOf): "spanish" -> "Spanish"; none = English."""
    v = (value or "").strip().lower()
    return v[:1].upper() + v[1:] if v else "English"


@dataclass
class FolderListResult:
    items: list[FolderSummary]
    total: int
    page_count_sum: int
    ocr_processed_sum: int
    # Of the filtered charts, the Imaging Completed ones: how many, their pages, and how
    # many of those have ground truth (the landing summary).
    imaging_completed_charts: int
    imaging_completed_pages: int
    ground_truth_charts: int
    run_options: list[str]
    batch_options: list[str]
    source_options: list[str]
    scope_options: list[str]
    measure_options: list[str]
    retrieval_options: list[str]
    limit: Optional[int]
    offset: int
    reviewed_options: list[str] = field(default_factory=list)
    truth_options: list[str] = field(default_factory=list)
    tag_options: list[str] = field(default_factory=list)
    cluster_options: list[str] = field(default_factory=list)
    language_options: list[str] = field(default_factory=list)


def quick_page_count(folder_dir: Path) -> int:
    """Count image files under pages/ (or folder root) without OCR/imaging I/O."""
    pages = folder_dir / "pages"
    root = pages if pages.is_dir() else folder_dir
    if not root.is_dir():
        return 0
    n = 0
    try:
        for p in root.iterdir():
            if p.is_file() and IMAGE_RE.search(p.name) and not p.name.startswith("."):
                n += 1
    except OSError:
        return 0
    return n


def fetch_chart_summaries_from_db(
    database_url: str,
    *,
    db_schema: str = "public",
) -> list[FolderSummary]:
    """Landing rows from ``chart_list`` only (no disk walk).

    Includes ``source='local'`` charts. Empty manifest rows stay out.
    """
    if not db_lookup_enabled(database_url, db_schema):
        return []
    try:
        with connection(database_url, db_schema) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT chart_name, page_count, status, updated_at,
                           current_stage, run_id, batch_id,
                           -- 2026-11-15: read through to_jsonb, so a database before
                           -- migrations/2026-11-15.sql answers no cluster instead of failing.
                           to_jsonb(chart_list) ->> 'chart_cluster'
                      FROM chart_list
                     WHERE source <> 'manifest' OR page_count > 0
                     ORDER BY updated_at DESC NULLS LAST, id DESC
                    """
                )
                rows = cur.fetchall()
    except Exception as exc:
        logger.warning("chart_list summary lookup failed: %s", exc)
        return []

    out: list[FolderSummary] = []
    for row in rows:
        summary = chart_summary(*row)
        if summary is not None:
            out.append(summary)
    return out


def chart_summary(
    chart_name, page_count, status, updated_at, current_stage, run_id, batch_id, chart_cluster=None
) -> FolderSummary | None:
    """One landing row from a chart_list row's columns (None when it has no name). The
    Cosmos repository builds its rows here too."""
    name = str(chart_name or "").strip()
    if not name:
        return None
    page_n = int(page_count or 0)
    status_ui = ocr_status_for(status, current_stage)
    # Approximate progress columns from chart status (no per-page disk scan).
    imaging_n = page_n if status_ui == "IMAGING_COMPLETED" else 0
    ocr_n = (
        page_n
        if status_ui
        in {"COMPLETED", "IMAGING_COMPLETED", "IMAGING_IN_PROGRESS", "IN_PROGRESS"}
        else 0
    )
    stored_run, stored_batch = with_run_batch_default(
        str(run_id) if run_id else None,
        str(batch_id) if batch_id else None,
    )
    return FolderSummary(
        id=name,
        name=name,
        page_count=page_n,
        ocr_processed=ocr_n,
        imaging_processed=imaging_n,
        ocr_status=status_ui,
        run_phase=run_phase(status, current_stage),
        last_updated_at=updated_at,
        run_id=stored_run,
        batch_id=stored_batch,
        chart_cluster=(str(chart_cluster).strip() or None) if chart_cluster else None,
    )


def quick_disk_status(folder_dir: Path) -> str:
    """A workspace's status from what is on disk, without reading it: the final CSV means
    imaging finished; other imaging CSVs, imaging in progress; OCR files, OCR done.
    (A chart with no chart_list row -- a test-mode run -- has no other status, and
    QUEUED charts are hidden from the list.)"""
    imaging = folder_dir / "imaging"
    try:
        if (imaging / f"{folder_dir.name}_final.csv").is_file():
            return "IMAGING_COMPLETED"
        if imaging.is_dir() and any(p.suffix == ".csv" for p in imaging.iterdir()):
            return "IMAGING_IN_PROGRESS"
        ocr = folder_dir / "ocr"
        if ocr.is_dir() and any(not p.name.startswith(".") for p in ocr.iterdir()):
            return "COMPLETED"
    except OSError:
        pass
    return "QUEUED"


def list_disk_folder_names_light(data_root: Path) -> list[FolderSummary]:
    """Chart dirs on disk with a cheap page count — no OCR/imaging scan."""
    if not data_root.is_dir():
        return []
    out: list[FolderSummary] = []
    try:
        entries = sorted(data_root.iterdir(), key=lambda p: p.name.lower())
    except OSError:
        return []
    for entry in entries:
        if not entry.is_dir() or entry.name.startswith("."):
            continue
        mtime = None
        try:
            mtime = datetime.fromtimestamp(entry.stat().st_mtime).astimezone()
        except OSError:
            pass
        disk_run, disk_batch = with_run_batch_default(None, None)
        out.append(
            FolderSummary(
                id=entry.name,
                name=entry.name,
                page_count=quick_page_count(entry),
                ocr_processed=0,
                imaging_processed=0,
                ocr_status=quick_disk_status(entry),  # type: ignore[arg-type]
                last_updated_at=mtime,
                run_id=disk_run,
                batch_id=disk_batch,
                on_disk=True,
            )
        )
    return out


def merge_db_and_disk(
    db_rows: Sequence[FolderSummary],
    disk_rows: Sequence[FolderSummary],
) -> list[FolderSummary]:
    """DB wins for known charts; disk-only charts appended."""
    by_id: dict[str, FolderSummary] = {f.id: f for f in db_rows}
    for d in disk_rows:
        if d.id in by_id:
            existing = by_id[d.id]
            if existing.page_count <= 0 and d.page_count > 0:
                existing.page_count = d.page_count
            if existing.last_updated_at is None and d.last_updated_at is not None:
                existing.last_updated_at = d.last_updated_at
            continue
        by_id[d.id] = d
    return list(by_id.values())


def _sort_key_value(f: FolderSummary, sort: SortKey):
    if sort == "filename":
        return (f.name or "").casefold()
    if sort == "pages":
        return f.page_count or 0
    # updated. All aware, so a chart with no timestamp (oldest) sorts beside one with an offset.
    ts = f.last_updated_at
    if ts is None:
        return datetime.min.replace(tzinfo=timezone.utc)
    return _aware(ts)


def _aware(ts: datetime) -> datetime:
    """A timestamp comparable with any other: a naive one (file mtime) is local time."""
    return ts if ts.tzinfo is not None else ts.astimezone()


ChartConfidenceFn = Callable[[list[str]], dict[str, dict]]

CONFIDENCE_LEVELS = {"high": "High", "medium": "Medium", "low": "Low"}
_CONFIDENCE_CHUNK = 500


def confidence_filter_on(params: FolderListParams) -> bool:
    return bool([s for s in params.confidence if s]) or params.confidence_min is not None \
        or params.confidence_max is not None


def passes_confidence(conf: Optional[dict], params: FolderListParams) -> bool:
    """The History Confidence column's filter on one chart's {level, value}: the level among the
    wanted ones ("(Blank)": no level), and the shown percent (rounded) within the range."""
    level = CONFIDENCE_LEVELS.get(str((conf or {}).get("level") or "").lower())
    wanted = {s for s in params.confidence if s}
    if wanted and (level or BLANK_OPTION) not in wanted:
        return False
    if params.confidence_min is None and params.confidence_max is None:
        return True
    value = (conf or {}).get("value")
    if value is None:
        return False
    percent = round(float(value) * 100)
    if params.confidence_min is not None and percent < params.confidence_min:
        return False
    return params.confidence_max is None or percent <= params.confidence_max


def filter_sort_page(
    rows: Sequence[FolderSummary],
    params: FolderListParams,
    chart_confidence: Optional[ChartConfidenceFn] = None,
) -> FolderListResult:
    """Apply q/status/run/batch/run-after filters, sort, then paginate.

    Run facets come from the full set. Batch facets are empty until a run is
    selected, then only batches that appear on charts in those run(s).
    """
    # Review UI never lists Queued charts — drop them before facets/filters.
    active = [f for f in rows if f.ocr_status != "QUEUED"]
    if params.assigned_user_id is not None:
        active = [f for f in active if f.assigned_to_id == params.assigned_user_id]
    # 2026-12-16 (user): charts with an archived tag are hidden, unless an admin shows archived (tag_archive).
    from app.services import tag_archive

    if not tag_archive.showing():
        from app.core.config import get_settings

        settings = get_settings()
        hidden = tag_archive.archived(settings.database_url, settings.db_schema)
        if hidden:
            active = [f for f in active if not tag_archive.hides(f.tags or [], hidden)]

    run_options = sorted(
        {f.run_id for f in active if f.run_id},
        key=lambda s: s.casefold(),
    )

    q = (params.q or "").strip().casefold()
    status_set = {s for s in params.status if s}
    run_set = {s for s in params.run if s}
    batch_set = {s for s in params.batch if s}
    # Scope / Source / Measure / Retrieval: options from every listed chart, not locked to
    # another filter.
    metadata_filters = [
        ("project_scope", {s for s in params.scope if s}),
        ("source_name", {s for s in params.source if s}),
        ("measure", {s for s in params.measure if s}),
        ("rr_method", {s for s in params.retrieval if s}),
        ("chart_cluster", {s for s in params.cluster if s}),
    ]
    # A chart with no value (none in the database or the CSVs) is offered as "(Blank)".
    metadata_options = {
        attr: sorted({getattr(f, attr) for f in active if getattr(f, attr)}, key=lambda s: s.casefold())
        + ([BLANK_OPTION] if any(not getattr(f, attr) for f in active) else [])
        for attr, _ in metadata_filters
    }
    run_after = _aware(params.run_after) if params.run_after else None
    run_before = _aware(params.run_before) if params.run_before else None
    # Tags (2026-11-07, user): a chart has any number; it passes with any one wanted.
    tag_set = {s for s in params.tag if s and not s.startswith("!")}
    tag_out = {s[1:] for s in params.tag if s.startswith("!") and len(s) > 1}
    tag_options = sorted({t for f in active for t in f.tags}, key=lambda s: s.casefold()) + (
        [BLANK_OPTION] if any(not f.tags for f in active) else []
    )

    language_set = {s for s in params.language if s}
    language_options = sorted({language_label(f.language) for f in active}, key=lambda s: s.casefold())

    # Batch options are locked to selected run(s).
    # Reviewed / Ground Truth (2026-11-05, user): two fixed options each.
    reviewed_set = {s for s in params.reviewed if s}
    truth_set = {s for s in params.truth if s}
    qa_set = {s for s in params.qa if s}

    if run_set:
        batch_options = sorted(
            {
                f.batch_id
                for f in active
                if f.batch_id and f.run_id in run_set
            },
            key=lambda s: s.casefold(),
        )
    else:
        batch_options = []

    filtered: list[FolderSummary] = []
    for f in active:
        # 2026-12-16 (user): a finished chart's Status is its review -- Review Completed (marked Reviewed), Review In
        # Progress (some pages with ground truth), else Imaging Completed -- and the Status filter reads the same.
        shown_status = display_status(f)
        if q and q not in (f.name or "").casefold():
            continue
        if status_set and shown_status not in status_set:
            continue
        if run_set and (f.run_id is None or f.run_id not in run_set):
            continue
        if batch_set and (f.batch_id is None or f.batch_id not in batch_set):
            continue
        if run_after and (f.last_updated_at is None or _aware(f.last_updated_at) < run_after):
            continue
        if run_before and (f.last_updated_at is None or _aware(f.last_updated_at) > run_before):
            continue
        if any(wanted and (getattr(f, attr) or BLANK_OPTION) not in wanted for attr, wanted in metadata_filters):
            continue
        # 2026-12-30 (user: "exclude"): "!tag" leaves out charts carrying it.
        if tag_out and set(f.tags or [BLANK_OPTION]) & tag_out:
            continue
        if tag_set and not (set(f.tags or [BLANK_OPTION]) & tag_set):
            continue
        if reviewed_set and reviewed_label(f) not in reviewed_set:
            continue
        if truth_set and truth_label(f) not in truth_set:
            continue
        if qa_set and (TRUTH_OPTIONS[0] if f.qa_ground_truth_available else TRUTH_OPTIONS[1]) not in qa_set:
            continue
        if params.remove_spanish and (f.language or "").lower() == "spanish":
            continue
        if language_set and language_label(f.language) not in language_set:
            continue
        if params.pages_min is not None and (f.page_count or 0) < params.pages_min:
            continue
        if params.pages_max is not None and (f.page_count or 0) > params.pages_max:
            continue
        filtered.append(f)

    # Confidence last: it reads every remaining chart's pages, so only when asked for.
    if chart_confidence is not None and confidence_filter_on(params) and filtered:
        names = [f.id for f in filtered]
        found: dict[str, dict] = {}
        for start in range(0, len(names), _CONFIDENCE_CHUNK):
            found.update(chart_confidence(names[start:start + _CONFIDENCE_CHUNK]))
        filtered = [f for f in filtered if passes_confidence(found.get(f.id), params)]

    reverse = params.sort_dir == "desc"
    filtered.sort(
        key=lambda f: _sort_key_value(f, params.sort),
        reverse=reverse,
    )

    total = len(filtered)
    page_count_sum = sum(f.page_count or 0 for f in filtered)
    ocr_processed_sum = sum(f.ocr_processed or 0 for f in filtered)
    done = [f for f in filtered if f.ocr_status == "IMAGING_COMPLETED"]

    offset = max(0, int(params.offset or 0))
    limit = params.limit
    if limit is None or int(limit) <= 0:
        items = filtered[offset:] if offset else filtered
        eff_limit: Optional[int] = None
    else:
        lim = int(limit)
        items = filtered[offset : offset + lim]
        eff_limit = lim

    return FolderListResult(
        items=items,
        total=total,
        page_count_sum=page_count_sum,
        ocr_processed_sum=ocr_processed_sum,
        imaging_completed_charts=len(done),
        imaging_completed_pages=sum(f.page_count or 0 for f in done),
        ground_truth_charts=sum(1 for f in done if f.ground_truth_available),
        run_options=run_options,
        batch_options=batch_options,
        scope_options=metadata_options["project_scope"],
        source_options=metadata_options["source_name"],
        measure_options=metadata_options["measure"],
        retrieval_options=metadata_options["rr_method"],
        reviewed_options=REVIEWED_OPTIONS,
        truth_options=TRUTH_OPTIONS,
        tag_options=tag_options,
        cluster_options=metadata_options["chart_cluster"],
        language_options=language_options,
        limit=eff_limit,
        offset=offset,
    )


def build_folder_list(
    *,
    database_url: str | None,
    db_schema: str = "public",
    data_root: Path | None,
    full_local_rows: Sequence[FolderSummary] | None,
    params: FolderListParams,
    metadata_dir: Path | None = None,
) -> FolderListResult:
    """Compose landing list: DB summaries preferred; light disk or full local fallback.
    On Cosmos: the chart documents (CosmosFolderRepository.list_folders), with ground truth,
    Reviewed marks, tags and manifest metadata from their containers -- a handful of
    cross-partition queries, none over page documents."""
    if backend.reads_cosmos():
        return _cosmos_folder_list(params, metadata_dir)
    usable = bool(database_url and database_url_usable(database_url))
    metadata = chart_metadata_map(
        database_url if usable else None, db_schema=db_schema, metadata_dir=metadata_dir
    )

    def with_metadata(rows: Sequence[FolderSummary]) -> list[FolderSummary]:
        return [
            row.model_copy(update=metadata[row.name]) if row.name in metadata else row
            for row in rows
        ]

    if usable:
        db_rows = fetch_chart_summaries_from_db(database_url, db_schema=db_schema)
        disk_rows: list[FolderSummary] = []
        if data_root is not None:
            disk_rows = list_disk_folder_names_light(data_root)
        merged = merge_db_and_disk(db_rows, disk_rows)
        have = charts_with_ground_truth(database_url, db_schema)
        gt_pages = ground_truth_page_counts(database_url, db_schema)
        from app.services.qa_ground_truth import charts_with_qa

        have_qa = charts_with_qa(database_url, db_schema)
        try:
            reviewed = reviewed_charts(database_url, db_schema)
        except Exception as exc:
            logger.warning("chart_review lookup failed: %s", exc)
            reviewed = {}
        assigned = _allocation_fields(database_url, db_schema)
        on_disk = {row.id for row in disk_rows}
        merged = [
            row.model_copy(update={
                "ground_truth_available": row.name in have,
            "ground_truth_pages": gt_pages.get(row.name, 0),
                "qa_ground_truth_available": row.name in have_qa,
                "on_disk": row.id in on_disk,
                **_review_fields(reviewed.get(row.name)),
                **assigned.get(row.name, {}),
            })
            for row in merged
        ]
        try:
            tags = chart_tags_map(database_url, db_schema)
        except Exception as exc:
            logger.warning("chart_tag lookup failed: %s", exc)
            tags = {}
        merged = [row.model_copy(update={"tags": tags[row.name]}) if row.name in tags else row for row in merged]
        try:
            from app.services.chart_tags import chart_languages

            languages = chart_languages(database_url, db_schema)
        except Exception as exc:
            logger.warning("chart language lookup failed: %s", exc)
            languages = {}
        merged = [row.model_copy(update={"language": languages[row.name]}) if row.name in languages else row
                  for row in merged]
        return filter_sort_page(with_metadata(merged), params, _chart_confidence(database_url, db_schema))

    # No DB — use caller-provided full local scan (existing behaviour).
    rows = list(full_local_rows or [])
    if not rows and data_root is not None:
        rows = list_disk_folder_names_light(data_root)
    return filter_sort_page(with_metadata(rows), params)


def _cosmos_folder_list(params: FolderListParams, metadata_dir: Path | None) -> FolderListResult:
    store = backend.cosmos()
    metadata = chart_metadata_map(None, metadata_dir=metadata_dir)
    try:
        rows = store.repo.list_folders()
    except Exception as exc:
        logger.warning("Cosmos chart list failed: %s", exc)
        rows = []
    # 2027-01-02 (user: History stuck after every chart's ground truth was copied): the listed charts' counts only,
    # one query -- ground truth for charts not run yet is never read.
    gt_pages = ground_truth_page_counts(None, charts=[row.name for row in rows])
    have = set(gt_pages)
    from app.services.qa_ground_truth import charts_with_qa

    have_qa = charts_with_qa("", "public")
    try:
        reviewed = reviewed_charts(None)
    except Exception as exc:
        logger.warning("chart_review lookup failed: %s", exc)
        reviewed = {}
    try:
        tags = chart_tags_map(None)
    except Exception as exc:
        logger.warning("chart_tag lookup failed: %s", exc)
        tags = {}
    assigned = _allocation_fields(None, "public")
    rows = [
        row.model_copy(update={
            "ground_truth_available": row.name in have,
            "ground_truth_pages": gt_pages.get(row.name, 0),
            "qa_ground_truth_available": row.name in have_qa,
            "on_disk": False,
            **_review_fields(reviewed.get(row.name)),
            **assigned.get(row.name, {}),
            **({"tags": tags[row.name]} if row.name in tags else {}),
            **metadata.get(row.name, {}),
        })
        for row in rows
    ]
    return filter_sort_page(rows, params, _chart_confidence(None, "public"))


def _chart_confidence(database_url: Optional[str], db_schema: str) -> ChartConfidenceFn:
    """Chart confidence by name for the Confidence filter, as /folders-confidence reads it."""
    def read(names: list[str]) -> dict[str, dict]:
        from app.services import chart_confidence

        if backend.reads_cosmos():
            return chart_confidence.for_charts_cosmos(names)
        return chart_confidence.for_charts_postgres(database_url, db_schema, names)
    return read


def _allocation_fields(database_url: str | None, db_schema: str) -> dict[str, dict]:
    """Chart name -> FolderSummary's assigned_to / assigned_to_id (2027-01-01, Allocation)."""
    try:
        from app.services.allocation import allocations, people

        given = allocations(database_url or "", db_schema)
        if not given:
            return {}
        everyone = people(database_url or "", db_schema)
    except Exception as exc:  # noqa: BLE001 - History still lists the charts
        logger.warning("chart_allocation lookup failed: %s", exc)
        return {}
    out = {}
    for chart, a in given.items():
        person = everyone.get(a.user_id)
        out[chart] = {"assigned_to": person.shown if person else f"user {a.user_id}", "assigned_to_id": a.user_id}
    return out


def _review_fields(review) -> dict:
    """FolderSummary's reviewed / reviewed_by / reviewed_at from a ChartReview."""
    if review is None:
        return {}
    return {
        "reviewed": True,
        "reviewed_by": review.reviewedBy,
        "reviewed_by_id": review.reviewedById,
        # model_copy(update=...) skips validation: a str here made pydantic warn on every
        # History response (PydanticSerializationUnexpectedValue, 2026-11-05).
        "reviewed_at": _as_datetime(review.reviewedAt),
    }


def _as_datetime(value):
    """An ISO string (or datetime) as a datetime; None when it is neither."""
    if value is None or isinstance(value, datetime):
        return value
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
