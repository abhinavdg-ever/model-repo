"""The accuracy report."""

import logging
from fastapi import APIRouter, Depends, HTTPException, Query
from app.core.config import Settings, get_settings
from app.core.schemas import AccuracyReportResponse
from app.services.backend import NotOnCosmos, store_usable
from app.services.chart_run_batch import database_url_usable
from app.services.accuracy_cache import load_report
from app.services.ground_truth import GroundTruthSource
from app.routers.deps import _admin_with_db, current_user
from pydantic import BaseModel, Field

logger = logging.getLogger("review_ui.api")
router = APIRouter()


@router.get("/accuracy", response_model=AccuracyReportResponse)
def get_accuracy(
    ground_truth: GroundTruthSource = Query(
        default="latest",
        description="latest = newest value from any source; bulk_upload = each page's latest spreadsheet load, manual edits hidden.",
    ),
    refresh: bool = Query(default=False, description="Rebuild instead of reusing the last minute's report."),
    settings: Settings = Depends(get_settings),
) -> AccuracyReportResponse:
    """Saved scores. A chart whose results changed comes back unscored, with a slim document.
    Reused for up to a minute (see accuracy_cache.REPORT_TTL_SEC) unless ``refresh``."""
    if not store_usable(settings, database_url_usable):
        raise HTTPException(status_code=503, detail="Database is not configured")
    try:
        report = load_report(settings, ground_truth, fresh=refresh)
        return report.model_copy(update={"calibration": _calibration(settings, refresh)})
    except NotOnCosmos as exc:
        raise HTTPException(status_code=501, detail=exc.detail) from exc
    except Exception as exc:
        logger.warning("accuracy report failed: %s", exc)
        raise HTTPException(status_code=502, detail="Could not load accuracy") from exc




def _calibration(settings: Settings, fresh: bool = False) -> dict:
    """The Page Type / Codability confidence curves; {} without a store (raw values). Postgres, or
    Cosmos on DB_BACKEND=cosmos (2026-11-25)."""
    from app.services import confidence_calibration
    from app.services.backend import store_usable

    if not store_usable(settings, database_url_usable):
        return {}
    return confidence_calibration.load(settings.database_url, settings.db_schema, fresh=fresh)


@router.get("/accuracy/calibration")
def get_calibration(settings: Settings = Depends(get_settings)) -> dict:
    """feature -> knots [[raw, accuracy], ...] (2026-11-24, user: higher bands more accurate)."""
    return {"features": _calibration(settings)}


class CalibrationEntry(BaseModel):
    knots: list[list[float]] = Field(default_factory=list)
    pages: int = 0


class CalibrationRequest(BaseModel):
    features: dict[str, CalibrationEntry]


@router.put("/accuracy/calibration")
def put_calibration(body: CalibrationRequest, user=Depends(current_user),
                    settings: Settings = Depends(get_settings)) -> dict:
    """An admin stores the curves the Confidence Analysis fitted; empty knots clear a feature."""
    from app.services import confidence_calibration
    from app.services.accuracy_cache import clear_report_cache

    admin = _admin_with_db(user, settings, "calibrate confidence", "Calibration is kept")
    try:
        table = confidence_calibration.save(settings.database_url, settings.db_schema,
                                            {k: v.model_dump() for k, v in body.features.items()}, admin.id)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    clear_report_cache()
    logger.info("confidence calibration saved by %s: %s", admin.username, sorted(body.features))
    return {"features": table}


# --- the Accuracy View's download as an .xlsx (2026-11-19, user: page level and chart level,
# one tab each). The browser sends the tables it built; this only lays them out.

from typing import Any as _Any  # noqa: E402

from fastapi.responses import StreamingResponse  # noqa: E402
from pydantic import BaseModel, Field  # noqa: E402

XLSX_MAX_ROWS = 200_000


class XlsxSheet(BaseModel):
    name: str = Field(max_length=31)
    header: list[str]
    rows: list[list[_Any]]
    # 2026-12-14 (user: Confidence Report, "clusters as collapsible"): each row's outline level; a level-1 row is
    # grouped under the level-0 row above it and starts collapsed.
    outline: list[int] | None = None
    # Each header cell's fill ("#dbeafe"; "" none) -- the Confidence Report's column groups.
    header_colors: list[str] | None = None
    # Each column's light fill on the data rows ("#eff6ff"; "" none).
    body_colors: list[str] | None = None


class XlsxRequest(BaseModel):
    # One tab per chart tag in the Confidence Report (2026-12-14): up to 30.
    sheets: list[XlsxSheet] = Field(min_length=1, max_length=30)


def write_xlsx(sheets: list[XlsxSheet], out: _Any) -> None:
    """The sheets as one workbook written to ``out``: a bold, frozen header row, filters, column
    widths from the content (at most 60). A cell like "85%" is written as the number 0.85 shown as
    a percent. Write-only (2026-11-29, user: the download streams): rows go out as they are laid
    out, not held as cell objects."""
    import re

    from openpyxl import Workbook
    from openpyxl.cell import WriteOnlyCell
    from openpyxl.styles import Font
    from openpyxl.utils import get_column_letter

    pct = re.compile(r"^-?\d+(?:\.\d+)?%$")
    bold = Font(bold=True)
    if any(sheet.outline for sheet in sheets):
        _write_outlined(sheets, out)
        return
    book = Workbook(write_only=True)
    for sheet in sheets:
        ws = book.create_sheet(re.sub(r"[\[\]:*?/\\]", " ", sheet.name)[:31] or "Sheet")
        rows = sheet.rows[:XLSX_MAX_ROWS]
        for i, title in enumerate(sheet.header, start=1):
            longest = max([len(str(title))] + [len(str(r[i - 1])) for r in rows[:500] if len(r) >= i])
            ws.column_dimensions[get_column_letter(i)].width = min(60, max(8, longest + 2))
        ws.freeze_panes = "A2"
        if sheet.header:
            ws.auto_filter.ref = f"A1:{get_column_letter(len(sheet.header))}{len(rows) + 1}"
        header = []
        for title in sheet.header:
            cell = WriteOnlyCell(ws, value=title)
            cell.font = bold
            header.append(cell)
        ws.append(header)
        for row in rows:
            out_row: list[_Any] = []
            for value in row:
                if isinstance(value, str) and pct.match(value):
                    cell = WriteOnlyCell(ws, value=float(value[:-1]) / 100)
                    cell.number_format = "0%"
                    out_row.append(cell)
                else:
                    out_row.append(value)
            ws.append(out_row)
    book.save(out)


def _write_outlined(sheets: list[XlsxSheet], out: _Any) -> None:
    """write_xlsx for small sheets with row groups (the Confidence Report): an ordinary workbook, since a
    write-only one cannot set row outline levels. A level-0 row is bold; level-1 rows are grouped under it,
    hidden, expanded with + (summary row above)."""
    import re

    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill
    from openpyxl.utils import get_column_letter

    pct = re.compile(r"^-?\d+(?:\.\d+)?%$")
    bold = Font(bold=True)
    # An accuracy cell's colour, as on screen: 90%+ green, 75%+ amber, else red.
    shade = [(0.90, "166534"), (0.75, "B45309"), (0.0, "B91C1C")]
    book = Workbook()
    book.remove(book.active)
    for sheet in sheets:
        ws = book.create_sheet(re.sub(r"[\[\]:*?/\\]", " ", sheet.name)[:31] or "Sheet")
        ws.sheet_properties.outlinePr.summaryBelow = False
        rows = sheet.rows[:XLSX_MAX_ROWS]
        levels = list(sheet.outline or []) + [0] * max(0, len(rows) - len(sheet.outline or []))
        ws.append(sheet.header)
        colors = sheet.header_colors or []
        for i, cell in enumerate(ws[1]):
            cell.font = bold
            color = (colors[i] if i < len(colors) else "").lstrip("#").upper()
            if color:
                cell.fill = PatternFill("solid", start_color=color, end_color=color)
        for r, row in enumerate(rows, start=2):
            for c, value in enumerate(row, start=1):
                cell = ws.cell(row=r, column=c)
                is_pct = isinstance(value, str) and pct.match(value)
                if is_pct:
                    cell.value = float(value[:-1]) / 100
                    cell.number_format = "0%"
                else:
                    cell.value = value
                color = next((c for at, c in shade if is_pct and cell.value >= at), None) if colors else None
                # a grouped (cluster) row: smaller (2026-12-14, user)
                cell.font = Font(bold=not levels[r - 2], color=color, size=9 if levels[r - 2] else None)
                tint = ((sheet.body_colors or [])[c - 1] if c - 1 < len(sheet.body_colors or []) else "").lstrip("#").upper()
                if tint:
                    cell.fill = PatternFill("solid", start_color=tint, end_color=tint)
            if levels[r - 2]:
                ws.row_dimensions[r].outlineLevel = levels[r - 2]
                ws.row_dimensions[r].hidden = True
        for i, title in enumerate(sheet.header, start=1):
            longest = max([len(str(title))] + [len(str(r[i - 1])) for r in rows[:500] if len(r) >= i])
            ws.column_dimensions[get_column_letter(i)].width = min(60, max(8, longest + 2))
        ws.freeze_panes = "A2"
    book.save(out)


def build_xlsx(sheets: list[XlsxSheet]) -> bytes:
    """write_xlsx into memory (tests, small tables)."""
    import io

    out = io.BytesIO()
    write_xlsx(sheets, out)
    return out.getvalue()


XLSX_CHUNK = 256 * 1024


@router.post("/accuracy/xlsx")
def accuracy_xlsx(body: XlsxRequest) -> StreamingResponse:
    """The Accuracy View's tables as an .xlsx, one sheet each (Pages, Charts). Streamed in chunks
    with its Content-Length, so the browser shows how much has arrived (2026-11-29, user)."""
    import tempfile

    spool = tempfile.SpooledTemporaryFile(max_size=16 * 1024 * 1024)
    try:
        write_xlsx(body.sheets, spool)
        size = spool.tell()
        spool.seek(0)
    except Exception:
        spool.close()
        raise

    def chunks():
        try:
            while True:
                block = spool.read(XLSX_CHUNK)
                if not block:
                    break
                yield block
        finally:
            spool.close()

    return StreamingResponse(
        chunks(),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": 'attachment; filename="accuracy.xlsx"', "Content-Length": str(size)},
    )
