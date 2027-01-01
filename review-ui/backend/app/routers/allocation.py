"""Allocation (2027-01-01, user): Admins and Leads assign charts to reviewers from one .xlsx;
every reviewer's Start opens the next chart in their queue (app/services/allocation.py)."""

import logging
from typing import Any

from fastapi import APIRouter, Depends, File, HTTPException, Query, UploadFile
from fastapi.responses import Response
from pydantic import BaseModel

from app.core.config import Settings, get_settings
from app.routers.deps import current_user
from app.services import allocation
from app.services.auth import SignedInUser
from app.services.backend import store_usable
from app.services.chart_run_batch import database_url_usable

logger = logging.getLogger("review_ui.api")
router = APIRouter()

ALLOCATORS = ("admin", "lead")
MAX_UPLOAD_BYTES = 5 * 1024 * 1024
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


class AllocationRow(BaseModel):
    row: int
    record: str = ""
    user: str = ""
    action: str = ""
    result: str = ""
    message: str = ""


class AllocationResult(BaseModel):
    rows: list[AllocationRow]
    applied: bool


class NextRecord(BaseModel):
    chart: str | None = None
    remaining: int = 0


def _allocator(user: SignedInUser | None, settings: Settings) -> SignedInUser:
    if user is None:
        raise HTTPException(status_code=401, detail="Sign in again to allocate records")
    if user.role not in ALLOCATORS:
        raise HTTPException(status_code=403, detail="Only an Admin or a Lead can allocate records")
    if not store_usable(settings, database_url_usable):
        raise HTTPException(status_code=503, detail="Allocations are kept in the database, which is not configured")
    return user


async def _rows(upload: UploadFile) -> list[dict[str, Any]]:
    if not upload or not upload.filename:
        raise HTTPException(status_code=400, detail="Choose the .xlsx file to upload")
    if not upload.filename.lower().endswith(".xlsx"):
        raise HTTPException(status_code=400, detail="Upload an .xlsx file (download the template)")
    data = await upload.read()
    if len(data) > MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail="The file is over 5 MB")
    try:
        return allocation.read_rows(data)
    except allocation.AllocationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


def _run(rows: list[dict[str, Any]], apply: bool, settings: Settings) -> AllocationResult:
    try:
        out = allocation.process(rows, apply=apply, database_url=settings.database_url, db_schema=settings.db_schema)
    except Exception as exc:
        logger.warning("allocation %s failed: %s", "apply" if apply else "preview", exc)
        raise HTTPException(status_code=502, detail="Could not read or save the allocations") from exc
    return AllocationResult(rows=[AllocationRow(**r) for r in out], applied=apply)


@router.get("/allocation/template")
def allocation_template(
    settings: Settings = Depends(get_settings), user: SignedInUser | None = Depends(current_user)
) -> Response:
    _allocator(user, settings)
    return Response(allocation.template_bytes(), media_type=XLSX,
                    headers={"Content-Disposition": 'attachment; filename="allocation_template.xlsx"'})


@router.post("/allocation/preview", response_model=AllocationResult)
async def allocation_preview(
    file: UploadFile = File(...),
    settings: Settings = Depends(get_settings),
    user: SignedInUser | None = Depends(current_user),
) -> AllocationResult:
    """What each row would do; nothing changes."""
    _allocator(user, settings)
    return _run(await _rows(file), False, settings)


@router.post("/allocation/apply", response_model=AllocationResult)
async def allocation_apply(
    file: UploadFile = File(...),
    settings: Settings = Depends(get_settings),
    user: SignedInUser | None = Depends(current_user),
) -> AllocationResult:
    """Carry out every row that can be; each row's result."""
    who = _allocator(user, settings)
    result = _run(await _rows(file), True, settings)
    changed = sum(1 for r in result.rows if r.result in ("Allocated", "Deallocated"))
    logger.info("allocation applied by %s: %d row(s), %d changed", who.username, len(result.rows), changed)
    return result


@router.post("/allocation/results")
def allocation_results(
    body: AllocationResult,
    settings: Settings = Depends(get_settings),
    user: SignedInUser | None = Depends(current_user),
) -> Response:
    """The results (or preview) as an .xlsx to download."""
    _allocator(user, settings)
    data = allocation.results_bytes([r.model_dump() for r in body.rows])
    return Response(data, media_type=XLSX,
                    headers={"Content-Disposition": 'attachment; filename="allocation_results.xlsx"'})


@router.get("/allocation/next", response_model=NextRecord)
def allocation_next(
    skip: list[str] | None = Query(None, description="Charts to pass over (the one open now)"),
    settings: Settings = Depends(get_settings),
    user: SignedInUser | None = Depends(current_user),
) -> NextRecord:
    """The signed-in user's next record (Start): started first, then the longest allocated."""
    if user is None:
        raise HTTPException(status_code=401, detail="Sign in again to start reviewing")
    if user.id is None or not store_usable(settings, database_url_usable):
        return NextRecord()
    try:
        charts = allocation.queue(int(user.id), settings.database_url, settings.db_schema)
    except Exception as exc:
        logger.warning("allocation queue failed: %s", exc)
        raise HTTPException(status_code=502, detail="Could not read your allocated records") from exc
    passed = set(skip or [])
    charts = [c for c in charts if c not in passed]
    return NextRecord(chart=charts[0] if charts else None, remaining=len(charts))
