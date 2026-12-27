"""Postgres helpers for core-pipeline (schema v7).

Three things changed from the v6 helper module:

* **A connection pool.** v6 opened a fresh connection per page per stage; a
  400-page chart cost ~3000 TCP+auth round trips. ``connect()`` now leases from
  a pool and the stages hold one lease for a batch of pages.
* **page_stage_status.** The 11 ``page_list.*_status`` columns are gone. Stage
  progress is rows keyed ``(page_id, stage_name, pass_no)``, so a stage that
  runs twice is representable and adding a stage is an INSERT into
  ``pipeline_stage``, not a CHECK-constraint migration.
* **Real upserts.** ``upsert_chart`` (and the manifest upsert, now in db-utilities) were
  SELECT-then-UPDATE, which raced. They are ``ON CONFLICT`` now, against the
  unique indexes v7 adds.
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import logging
import os
import threading
from typing import Any, Iterator, Optional, Sequence

from common.config import DATABASE_URL

from common.db.backend import StoreBackend  # noqa: E402
from common.db.memory_store import (  # noqa: E402
    MemoryStore,
    disable_skip_db_write,
    enable_skip_db_write,
    get_memory_store,
    is_skip_db_write,
    test_chart_name,
    source_record_id,
)

logger = logging.getLogger(__name__)

# Re-export for callers (cli / runner / api).
__all_memory__ = (
    "MemoryStore",
    "disable_skip_db_write",
    "enable_skip_db_write",
    "get_memory_store",
    "is_skip_db_write",
    "test_chart_name",
    "source_record_id",
)


def _mem(conn: Any) -> bool:
    """True for any non-Postgres backend (MemoryStore today, Cosmos next): see db/backend.py."""
    return isinstance(conn, StoreBackend)


# Writes that run inside their own savepoint (2026-11-04, user: one bad page must not sink a
# chart). A failed write rolls back only itself, so the caller can record the page's error
# and go on with the same connection; without it Postgres refuses every later statement of
# the transaction ("current transaction is aborted").
_WRITE_PREFIXES = ("upsert_", "insert_", "set_", "mark_", "revise_", "delete_", "clear_", "replace_", "record_")
_SAVEPOINT = "page_write"


def _mirror(name: str, conn: Any, args: tuple, kwargs: dict, result: Any) -> None:
    """DB_BACKEND=both: copy a Postgres write to Cosmos (common/db/cosmos_store.MirrorStore)."""
    from common.config import DB_BACKEND

    if DB_BACKEND == "both":
        from common.db.cosmos_store import mirror_write

        mirror_write(name, conn, args, kwargs, result)


def _dispatch(fn):
    """Route to MemoryStore.<same name> when conn is the in-memory backend; run a Postgres
    write inside its own savepoint."""
    import functools

    is_write = fn.__name__.startswith(_WRITE_PREFIXES)

    @functools.wraps(fn)
    def wrapper(conn, *args, **kwargs):
        if _mem(conn):
            method = getattr(conn, fn.__name__)
            return method(*args, **kwargs)
        if not is_write or not hasattr(conn, "execute"):
            result = fn(conn, *args, **kwargs)
            _mirror(fn.__name__, conn, args, kwargs, result)
            return result
        conn.execute(f"SAVEPOINT {_SAVEPOINT}")
        try:
            result = fn(conn, *args, **kwargs)
        except Exception:
            conn.execute(f"ROLLBACK TO SAVEPOINT {_SAVEPOINT}")
            conn.execute(f"RELEASE SAVEPOINT {_SAVEPOINT}")
            raise
        conn.execute(f"RELEASE SAVEPOINT {_SAVEPOINT}")
        _mirror(fn.__name__, conn, args, kwargs, result)
        return result

    return wrapper


DB_POOL_MIN = int(os.environ.get("DB_POOL_MIN") or "1")
# Default sized for BATCH_WORKERS=4 × STAGE_WORKERS=4 + headroom. A batch that
# violates workers × STAGE_WORKERS + headroom ≤ DB_POOL_MAX is rejected at the
# API rather than discovered as a PoolTimeout under load.
DB_POOL_MAX = int(os.environ.get("DB_POOL_MAX") or "20")

_pool: Any = None
_pool_lock = threading.Lock()


def _psycopg():
    try:
        import psycopg
        from psycopg.rows import dict_row
    except ImportError as exc:  # pragma: no cover - dependency guard
        raise RuntimeError(
            "psycopg is required. Install with: pip install 'psycopg[binary]'"
        ) from exc
    return psycopg, dict_row


def _get_pool() -> Any:
    """Lazily build the connection pool; None when psycopg_pool is absent."""
    global _pool
    if _pool is not None:
        return _pool
    with _pool_lock:
        if _pool is not None:
            return _pool
        try:
            from psycopg.rows import dict_row
            from psycopg_pool import ConnectionPool
        except ImportError:
            logger.info(
                "psycopg_pool not installed; falling back to per-call connections. "
                "Install with: pip install 'psycopg_pool>=3.2'"
            )
            _pool = False
            return _pool
        _pool = ConnectionPool(
            DATABASE_URL,
            min_size=DB_POOL_MIN,
            max_size=DB_POOL_MAX,
            kwargs={"row_factory": dict_row},
            open=True,
        )
        return _pool


def close_pool() -> None:
    """Close the pool. Call on process shutdown."""
    global _pool
    with _pool_lock:
        if _pool:
            _pool.close()
        _pool = None


@contextlib.contextmanager
def connect() -> Iterator[Any]:
    """Lease a connection. Commits on clean exit, rolls back on exception.

    When ``--skip-db-write`` / ``SKIP_DB_WRITE`` is active, yields the process
    MemoryStore and never opens Postgres.
    """
    if is_skip_db_write():
        yield get_memory_store()
        return
    from common.config import DB_BACKEND_ACTIVE

    if DB_BACKEND_ACTIVE == "cosmos":
        from common.db.cosmos_store import get_cosmos_store

        yield get_cosmos_store()
        return

    pool = _get_pool()
    if pool:
        with pool.connection() as conn:
            # psycopg_pool commits on clean block exit and rolls back on error.
            yield conn
        return

    psycopg, dict_row = _psycopg()
    conn = psycopg.connect(DATABASE_URL, row_factory=dict_row)
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# Page quality placeholder
# ---------------------------------------------------------------------------
# There is no longer a quality placeholder. The ocr_quality stage writes a
# measured grade from quality_analyzer (0–10 → quality_score in [0,1]) plus
# quality_detail JSONB. See modules/image_preprocess/quality_analyzer.py.


def sha256_text(text: Optional[str]) -> str:
    return hashlib.sha256((text or "").encode("utf-8", "replace")).hexdigest()


def sha256_file(path: Any, chunk: int = 1 << 20) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        while True:
            block = fh.read(chunk)
            if not block:
                break
            digest.update(block)
    return digest.hexdigest()


# ---------------------------------------------------------------------------
# Stage registry
# ---------------------------------------------------------------------------

PAGE_STAGE_STATUSES = ("pending", "processing", "completed", "failed", "skipped")
DONE_STATUSES = frozenset({"completed", "skipped"})


@_dispatch
def list_stages(conn: Any, *, phase1_only: bool = True) -> list[dict[str, Any]]:
    """Ordered pipeline stages, straight out of the pipeline_stage table."""
    sql = "SELECT * FROM pipeline_stage"
    if phase1_only:
        sql += " WHERE is_phase1"
    sql += " ORDER BY seq"
    return list(conn.execute(sql).fetchall())


# ---------------------------------------------------------------------------
# chart_list / page_list
# ---------------------------------------------------------------------------


@_dispatch
def upsert_chart(
    conn: Any,
    *,
    chart_name: str,
    page_count: Optional[int] = None,
    status: Optional[str] = None,
    current_stage: Optional[str] = None,
    current_pass: Optional[int] = None,
    source: Optional[str] = None,
    blob_container: Optional[str] = None,
    blob_path: Optional[str] = None,
    output_path: Optional[str] = None,
    run_id: Optional[str] = None,
    batch_id: Optional[str] = None,
) -> dict[str, Any]:
    """Insert or update one chart. Atomic on the UNIQUE (chart_name) index.

    `source` never downgrades: a chart first seen by the manifest sweeper and
    later actually ingested becomes 'blob'/'local' and stays there.

    A call that changes nothing (a bulk run re-registering a chart it already has)
    does not write the row, so updated_at, which review-ui shows as Last Run At,
    keeps the chart's last real change instead of the time the batch was queued.
    """
    new = {
        "page_count": "COALESCE(EXCLUDED.page_count, chart_list.page_count)",
        "status": "COALESCE(%(status)s, chart_list.status)",
        "current_stage": "COALESCE(EXCLUDED.current_stage, chart_list.current_stage)",
        "current_pass": "COALESCE(EXCLUDED.current_pass, chart_list.current_pass)",
        "source": """CASE
                        WHEN chart_list.source = 'manifest' AND EXCLUDED.source <> 'manifest'
                        THEN EXCLUDED.source
                        WHEN chart_list.source = 'manifest' THEN chart_list.source
                        ELSE COALESCE(%(source)s, chart_list.source)
                     END""",
        "blob_container": "COALESCE(EXCLUDED.blob_container, chart_list.blob_container)",
        "blob_path": "COALESCE(EXCLUDED.blob_path, chart_list.blob_path)",
        "output_path": "COALESCE(EXCLUDED.output_path, chart_list.output_path)",
        "run_id": "COALESCE(EXCLUDED.run_id, chart_list.run_id)",
        "batch_id": "COALESCE(EXCLUDED.batch_id, chart_list.batch_id)",
    }
    columns = ", ".join(f"chart_list.{c}" for c in new)
    row = conn.execute(
        f"""
        INSERT INTO chart_list (
            chart_name, page_count, status, current_stage, current_pass,
            source, blob_container, blob_path, output_path, run_id, batch_id
        ) VALUES (
            %(chart_name)s, %(page_count)s, COALESCE(%(status)s, 'received'), %(current_stage)s,
            %(current_pass)s, COALESCE(%(source)s, 'blob'), %(blob_container)s, %(blob_path)s,
            %(output_path)s, %(run_id)s, %(batch_id)s
        )
        ON CONFLICT (chart_name) DO UPDATE SET
            {", ".join(f"{c} = {e}" for c, e in new.items())}
        WHERE ({columns}) IS DISTINCT FROM ({", ".join(new.values())})
        RETURNING *
        """,
        {
            "chart_name": chart_name, "page_count": page_count, "status": status,
            "current_stage": current_stage, "current_pass": current_pass, "source": source,
            "blob_container": blob_container, "blob_path": blob_path, "output_path": output_path,
            "run_id": run_id, "batch_id": batch_id,
        },
    ).fetchone()
    if row is None:
        # Nothing changed, so nothing was written: return the row as it is.
        row = conn.execute(
            "SELECT * FROM chart_list WHERE chart_name = %s", (chart_name,)
        ).fetchone()
    return row


@_dispatch
def set_chart_output_path(conn: Any, chart_id: int, output_path: str) -> None:
    conn.execute(
        "UPDATE chart_list SET output_path = %s WHERE id = %s",
        (output_path, chart_id),
    )


@_dispatch
def set_chart_status(
    conn: Any,
    chart_id: int,
    status: str,
    *,
    current_stage: Optional[str] = None,
    current_pass: Optional[int] = None,
) -> None:
    conn.execute(
        """
        UPDATE chart_list
           SET status = %s, current_stage = %s, current_pass = %s
         WHERE id = %s
        """,
        (status, current_stage, current_pass, chart_id),
    )


@_dispatch
def set_chart_quality(conn: Any, chart_id: int, *, chart_quality: Optional[float],
                      chart_quality_detail: Optional[dict[str, Any]]) -> None:
    """Chart quality (2026-12-06, user; Overview stage 13), written by imaging_final: readable pages /
    pages with a readability answer, and every No with its reason. A database not migrated yet
    (no column) is left alone."""
    if not _has_column(conn, "chart_list", "chart_quality"):
        return
    conn.execute(
        "UPDATE chart_list SET chart_quality = %s, chart_quality_detail = %s::jsonb WHERE id = %s",
        (chart_quality, json.dumps(chart_quality_detail, default=str) if chart_quality_detail is not None else None,
         chart_id),
    )


@_dispatch
def get_chart(conn: Any, chart_id: int) -> Optional[dict[str, Any]]:
    return conn.execute(
        "SELECT * FROM chart_list WHERE id = %s", (chart_id,)
    ).fetchone()


@_dispatch
def get_chart_by_name(conn: Any, chart_name: str) -> Optional[dict[str, Any]]:
    return conn.execute(
        "SELECT * FROM chart_list WHERE chart_name = %s", (chart_name,)
    ).fetchone()


@_dispatch
def upsert_pages(
    conn: Any,
    chart_id: int,
    pages: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """pages: [{page_name, page_number, image_sha256?, file_size_bytes?}, ...]

    New rows default to ``use_corrected=false`` and ``image_path=pages/<name>``.
    On conflict those two columns are left alone so a resume does not wipe
    values written by the quality stage.
    """
    if not pages:
        return []
    for page in pages:
        page_name = page["page_name"]
        image_path = page.get("image_path") or f"pages/{page_name}"
        use_corrected = bool(page.get("use_corrected", False))
        conn.execute(
            """
            INSERT INTO page_list (
                chart_id, page_name, page_number, image_sha256, file_size_bytes,
                use_corrected, image_path
            ) VALUES (%s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (chart_id, page_name) DO UPDATE SET
                page_number     = EXCLUDED.page_number,
                image_sha256    = COALESCE(EXCLUDED.image_sha256, page_list.image_sha256),
                file_size_bytes = COALESCE(EXCLUDED.file_size_bytes, page_list.file_size_bytes),
                image_path      = COALESCE(page_list.image_path, EXCLUDED.image_path)
            """,
            (
                chart_id,
                page_name,
                page.get("page_number"),
                page.get("image_sha256"),
                page.get("file_size_bytes"),
                use_corrected,
                image_path,
            ),
        )
    return list_pages(conn, chart_id)


@_dispatch
def set_languages(conn: Any, chart_id: int, *, chart_language: str, page_languages: dict[int, str],
                  page_shares: Optional[dict[int, float]] = None, chart_share: Optional[float] = None) -> None:
    """chart_list.language and page_list.language (2026-12-19, user: "can spanish check be run during the
    pipeline and updates?"), written by the section_headers stage once every OCR engine has read the chart.
    A database not migrated yet (schema/migrations/2026-12-17.sql) is left alone."""
    if _has_column(conn, "chart_list", "language"):
        conn.execute("UPDATE chart_list SET language = %s WHERE id = %s", (chart_language, chart_id))
    if chart_share is not None and _has_column(conn, "chart_list", "spanish_share"):
        conn.execute("UPDATE chart_list SET spanish_share = %s WHERE id = %s", (round(float(chart_share), 4), chart_id))
    if page_languages and _has_column(conn, "page_list", "language"):
        with conn.cursor() as cur:
            cur.executemany("UPDATE page_list SET language = %s WHERE id = %s AND chart_id = %s",
                            [(lang, page_id, chart_id) for page_id, lang in page_languages.items()])
    if page_shares and _has_column(conn, "page_list", "spanish_share"):
        with conn.cursor() as cur:
            cur.executemany("UPDATE page_list SET spanish_share = %s WHERE id = %s AND chart_id = %s",
                            [(round(float(share), 4), page_id, chart_id) for page_id, share in page_shares.items()])


@_dispatch
def upsert_chart_sequencing(conn: Any, chart_id: int, *, chart_name: Optional[str], method: Optional[str],
                            confidence: Optional[float], min_confidence: Optional[float],
                            p_out_of_order: Optional[float], pages_moved: Optional[int],
                            main_pages: Optional[int]) -> None:
    """chart_sequencing_results (2026-12-19, user: "Chart level sequencing ... another table please"): the
    page_sequencing stage's chart summary, one row per chart. A database not migrated yet
    (migrations/2026-12-19.sql) is left alone."""
    # 2026-12-20 (VM log: "stage page_sequencing:1 failed ...: 0"): rows are dicts here, so the answer is read by its
    # name (fetchone()[0] raised KeyError 0 after every page had been written).
    found = conn.execute("SELECT to_regclass('chart_sequencing_results') IS NOT NULL AS present").fetchone()
    if not (found.get("present") if isinstance(found, dict) else (found or [None])[0]):
        return
    conn.execute(
        """
        INSERT INTO chart_sequencing_results
            (chart_id, chart_name, sequence_method, confidence, min_confidence, p_out_of_order, pages_moved,
             main_pages)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
        ON CONFLICT (chart_id) DO UPDATE SET
            chart_name = EXCLUDED.chart_name, sequence_method = EXCLUDED.sequence_method,
            confidence = EXCLUDED.confidence, min_confidence = EXCLUDED.min_confidence,
            p_out_of_order = EXCLUDED.p_out_of_order, pages_moved = EXCLUDED.pages_moved,
            main_pages = EXCLUDED.main_pages
        """,
        (chart_id, chart_name, method, confidence, min_confidence, p_out_of_order, pages_moved, main_pages),
    )


@_dispatch
def set_page_image_source(
    conn: Any,
    page_id: int,
    *,
    use_corrected: bool,
    image_path: str,
) -> None:
    """Record which workspace image stages should read for this page."""
    conn.execute(
        """
        UPDATE page_list
           SET use_corrected = %s,
               image_path    = %s
         WHERE id = %s
        """,
        (bool(use_corrected), image_path, page_id),
    )


@_dispatch
def list_pages(conn: Any, chart_id: int) -> list[dict[str, Any]]:
    return list(
        conn.execute(
            """
            SELECT * FROM page_list
            WHERE chart_id = %s
            ORDER BY page_number NULLS LAST, page_name
            """,
            (chart_id,),
        ).fetchall()
    )


# ---------------------------------------------------------------------------
# page_stage_status — per-page, per-stage, per-pass progress
# ---------------------------------------------------------------------------


@_dispatch
def init_page_stages(
    conn: Any,
    chart_id: int,
    *,
    stages: Optional[Sequence[tuple[str, int]]] = None,
) -> int:
    """Seed 'pending' rows for every (page, stage, pass). Idempotent."""
    if stages is None:
        stages = [(s["stage_name"], s["pass_no"]) for s in list_stages(conn)]
    count = 0
    for stage_name, pass_no in stages:
        result = conn.execute(
            """
            INSERT INTO page_stage_status (chart_id, page_id, stage_name, pass_no, status)
            SELECT %s, p.id, %s, %s, 'pending'
              FROM page_list p
             WHERE p.chart_id = %s
            ON CONFLICT (page_id, stage_name, pass_no) DO NOTHING
            """,
            (chart_id, stage_name, pass_no, chart_id),
        )
        count += getattr(result, "rowcount", 0) or 0
    return count


@_dispatch
def set_page_stage(
    conn: Any,
    *,
    chart_id: int,
    page_id: int,
    stage_name: str,
    status: str,
    pass_no: int = 1,
    error_message: Optional[str] = None,
    skip_reason: Optional[str] = None,
) -> None:
    if status not in PAGE_STAGE_STATUSES:
        raise ValueError(f"Invalid page stage status: {status}")
    conn.execute(
        """
        INSERT INTO page_stage_status (
            chart_id, page_id, stage_name, pass_no, status, attempt,
            error_message, skip_reason, started_at, completed_at
        ) VALUES (
            %s, %s, %s, %s, %s,
            CASE WHEN %s = 'processing' THEN 1 ELSE 0 END,
            %s, %s,
            CASE WHEN %s = 'processing' THEN now() END,
            CASE WHEN %s IN ('completed','failed','skipped') THEN now() END
        )
        ON CONFLICT (page_id, stage_name, pass_no) DO UPDATE SET
            status        = EXCLUDED.status,
            attempt       = page_stage_status.attempt
                            + CASE WHEN EXCLUDED.status = 'processing' THEN 1 ELSE 0 END,
            error_message = EXCLUDED.error_message,
            skip_reason   = EXCLUDED.skip_reason,
            started_at    = CASE WHEN EXCLUDED.status = 'processing'
                                 THEN now() ELSE page_stage_status.started_at END,
            completed_at  = CASE WHEN EXCLUDED.status IN ('completed','failed','skipped')
                                 THEN now() ELSE page_stage_status.completed_at END
        """,
        (
            chart_id, page_id, stage_name, pass_no, status,
            status,
            error_message, skip_reason,
            status, status,
        ),
    )


@_dispatch
def set_pages_stage(
    conn: Any,
    *,
    chart_id: int,
    page_ids: Sequence[int],
    stage_name: str,
    status: str,
    pass_no: int = 1,
    skip_reason: Optional[str] = None,
) -> None:
    """Bulk form of set_page_stage — one statement for a whole page set."""
    if not page_ids:
        return
    if status not in PAGE_STAGE_STATUSES:
        raise ValueError(f"Invalid page stage status: {status}")
    conn.execute(
        """
        INSERT INTO page_stage_status (
            chart_id, page_id, stage_name, pass_no, status, skip_reason, completed_at
        )
        SELECT %s, unnest(%s::bigint[]), %s, %s, %s, %s,
               CASE WHEN %s IN ('completed','failed','skipped') THEN now() END
        ON CONFLICT (page_id, stage_name, pass_no) DO UPDATE SET
            status       = EXCLUDED.status,
            skip_reason  = EXCLUDED.skip_reason,
            completed_at = CASE WHEN EXCLUDED.status IN ('completed','failed','skipped')
                                THEN now() ELSE page_stage_status.completed_at END
        """,
        (chart_id, list(page_ids), stage_name, pass_no, status, skip_reason, status),
    )


@_dispatch
def get_stage_status_map(
    conn: Any, chart_id: int, stage_name: str, pass_no: int = 1
) -> dict[int, str]:
    rows = conn.execute(
        """
        SELECT page_id, status FROM page_stage_status
         WHERE chart_id = %s AND stage_name = %s AND pass_no = %s
        """,
        (chart_id, stage_name, pass_no),
    ).fetchall()
    return {r["page_id"]: r["status"] for r in rows}


@_dispatch
def pages_needing_stage(
    conn: Any,
    chart_id: int,
    stage_name: str,
    pass_no: int = 1,
    *,
    force: bool = False,
) -> set[int]:
    """Page ids this stage still has to do.

    This is what makes a re-run resumable: pages already `completed` or
    `skipped` are not redone, so a crash on page 400 of 500 does not re-bill
    Azure Document Intelligence for the first 399. `force=True` reprocesses
    everything (the /run?force=true resume path).
    """
    if force:
        rows = conn.execute(
            "SELECT id FROM page_list WHERE chart_id = %s", (chart_id,)
        ).fetchall()
        return {r["id"] for r in rows}
    rows = conn.execute(
        """
        SELECT p.id
          FROM page_list p
          LEFT JOIN page_stage_status s
                 ON s.page_id = p.id AND s.stage_name = %s AND s.pass_no = %s
         WHERE p.chart_id = %s
           AND (s.status IS NULL OR s.status NOT IN ('completed','skipped'))
        """,
        (stage_name, pass_no, chart_id),
    ).fetchall()
    return {r["id"] for r in rows}


@_dispatch
def reset_stage(conn: Any, chart_id: int, stage_name: str, pass_no: int = 1) -> None:
    """Put a stage back to pending for every page (targeted re-run)."""
    conn.execute(
        """
        UPDATE page_stage_status
           SET status = 'pending', error_message = NULL, skip_reason = NULL,
               completed_at = NULL
         WHERE chart_id = %s AND stage_name = %s AND pass_no = %s
        """,
        (chart_id, stage_name, pass_no),
    )


@_dispatch
def reset_pages_stage(
    conn: Any,
    chart_id: int,
    page_ids: Sequence[int],
    stage_name: str,
    pass_no: int = 1,
) -> int:
    """Put selected pages back to pending for one stage (gate-delta reopen)."""
    if not page_ids:
        return 0
    result = conn.execute(
        """
        INSERT INTO page_stage_status (
            chart_id, page_id, stage_name, pass_no, status,
            error_message, skip_reason, completed_at
        )
        SELECT %s, unnest(%s::bigint[]), %s, %s, 'pending', NULL, NULL, NULL
        ON CONFLICT (page_id, stage_name, pass_no) DO UPDATE SET
            status        = 'pending',
            error_message = NULL,
            skip_reason   = NULL,
            completed_at  = NULL
        """,
        (chart_id, list(page_ids), stage_name, pass_no),
    )
    return getattr(result, "rowcount", 0) or 0


@_dispatch
def clear_stuck_processing(conn: Any, chart_id: int) -> int:
    """Turn abandoned ``processing`` page rows back to ``pending`` (resume).

    A killed worker / timeout can leave pages stuck in ``processing``; resume
    must treat them as still todo. ``pages_needing_stage`` already includes
    them; this cleans the status so the UI does not show a forever-running page.
    """
    result = conn.execute(
        """
        UPDATE page_stage_status
           SET status = 'pending', error_message = NULL, skip_reason = NULL,
               completed_at = NULL
         WHERE chart_id = %s AND status = 'processing'
        """,
        (chart_id,),
    )
    return getattr(result, "rowcount", 0) or 0


# ---------------------------------------------------------------------------
# pipeline_jobs
# ---------------------------------------------------------------------------


@_dispatch
def create_job(
    conn: Any,
    *,
    chart_id: Optional[int],
    stage_name: str,
    status: str = "queued",
    pass_no: int = 1,
    queue_name: str = "default",
    worker_id: Optional[str] = None,
    pages_total: Optional[int] = None,
) -> int:
    return conn.execute(
        """
        INSERT INTO pipeline_jobs (
            chart_id, stage_name, pass_no, status, queue_name, worker_id, pages_total
        ) VALUES (%s, %s, %s, %s, %s, %s, %s)
        RETURNING id
        """,
        (chart_id, stage_name, pass_no, status, queue_name, worker_id, pages_total),
    ).fetchone()["id"]


@_dispatch
def update_job(
    conn: Any,
    job_id: int,
    *,
    status: Optional[str] = None,
    error_message: Optional[str] = None,
    started: bool = False,
    completed: bool = False,
    chart_id: Optional[int] = None,
    pages_total: Optional[int] = None,
    pages_done: Optional[int] = None,
    pages_failed: Optional[int] = None,
    pages_skipped: Optional[int] = None,
    worker_id: Optional[str] = None,
) -> None:
    sets: list[str] = []
    args: list[Any] = []
    if status:
        sets.append("status = %s")
        args.append(status)
    if error_message is not None:
        sets.append("error_message = %s")
        args.append(error_message)
    if chart_id is not None:
        sets.append("chart_id = %s")
        args.append(chart_id)
    if worker_id is not None:
        sets.append("worker_id = %s")
        args.append(worker_id[:100])
    for column, value in (
        ("pages_total", pages_total),
        ("pages_done", pages_done),
        ("pages_failed", pages_failed),
        ("pages_skipped", pages_skipped),
    ):
        if value is not None:
            sets.append(f"{column} = %s")
            args.append(value)
    if started:
        sets.append("started_at = now()")
        sets.append("heartbeat_at = now()")
    if completed:
        sets.append("completed_at = now()")
    if not sets:
        return
    args.append(job_id)
    conn.execute(
        f"UPDATE pipeline_jobs SET {', '.join(sets)} WHERE id = %s",
        args,
    )


@_dispatch
def heartbeat_job(conn: Any, job_id: int, *, lease_seconds: int = 300) -> None:
    conn.execute(
        """
        UPDATE pipeline_jobs
           SET heartbeat_at = now(),
               lease_expires_at = now() + make_interval(secs => %s)
         WHERE id = %s
        """,
        (lease_seconds, job_id),
    )


# ---------------------------------------------------------------------------
# OCR + quality
# ---------------------------------------------------------------------------


@_dispatch
def upsert_ocr_result(
    conn: Any,
    *,
    chart_id: int,
    page_id: int,
    ocr_type: str,
    raw_text: Optional[str],
) -> None:
    conn.execute(
        """
        INSERT INTO ocr_results (chart_id, page_id, ocr_type, raw_text, char_count, text_sha256)
        VALUES (%s, %s, %s, %s, %s, %s)
        ON CONFLICT (page_id, ocr_type) DO UPDATE SET
            raw_text    = EXCLUDED.raw_text,
            char_count  = EXCLUDED.char_count,
            text_sha256 = EXCLUDED.text_sha256,
            updated_at  = now()
        """,
        (
            chart_id, page_id, ocr_type, raw_text,
            len(raw_text or ""), sha256_text(raw_text),
        ),
    )


@_dispatch
def get_ocr_texts(conn: Any, chart_id: int, ocr_type: str) -> dict[int, str]:
    """All page text for one engine in one query — no per-page file re-parsing."""
    rows = conn.execute(
        """
        SELECT page_id, raw_text FROM ocr_results
         WHERE chart_id = %s AND ocr_type = %s
        """,
        (chart_id, ocr_type),
    ).fetchall()
    return {r["page_id"]: (r["raw_text"] or "") for r in rows}


def get_ocr_contents(conn: Any, chart_id: int, ocr_type: str) -> dict[int, str]:
    """get_ocr_texts with each page's text taken out of its JSON (2026-12-26, memory): {page_id: text}. The
    Docling / Doc Intel rows hold the whole page (document, words, polygons), 10-20x the text; a stage that
    only reads the text keeps this instead. Rows are unwrapped one at a time. Same keys as get_ocr_texts;
    each value is an OcrContent, which unwrap_ocr_content / best_page_text read as they read the row."""
    from apps.worker.stages._support import OcrContent, unwrap_ocr_content

    return {page_id: OcrContent(unwrap_ocr_content(raw))
            for page_id, raw in iter_ocr_texts(conn, chart_id, ocr_type)}


@_dispatch
def iter_ocr_texts(conn: Any, chart_id: int, ocr_type: str) -> Iterator[tuple[int, str]]:
    """(page_id, raw_text) for one engine; each row becomes a Python string only as it is reached."""
    cur = conn.execute(
        "SELECT page_id, raw_text FROM ocr_results WHERE chart_id = %s AND ocr_type = %s",
        (chart_id, ocr_type),
    )
    for row in cur:
        yield row["page_id"], (row["raw_text"] or "")


@_dispatch
def get_ocr_text(conn: Any, chart_id: int, page_id: int, ocr_type: str) -> Optional[str]:
    """One page's text for one engine (2026-12-26: was get_ocr_texts(...).get(page_id), the whole chart
    per page). None when the page has none."""
    row = conn.execute(
        "SELECT raw_text FROM ocr_results WHERE chart_id = %s AND page_id = %s AND ocr_type = %s",
        (chart_id, page_id, ocr_type),
    ).fetchone()
    return None if row is None else (row["raw_text"] or "")


@_dispatch
def upsert_quality(
    conn: Any,
    *,
    chart_id: int,
    page_id: int,
    printed_or_handwritten: Optional[str],
    orientation_angle: Optional[float] = None,
    tilt_angle: Optional[float] = None,
    mirrored: Optional[bool] = None,
    rotation_applied: bool = False,
    hw_method: Optional[str] = None,
    hw_confidence: Optional[float] = None,
    quality_tag: Optional[str] = None,
    quality_score: Optional[float] = None,
    quality_detail: Optional[dict[str, Any]] = None,
    input_dpi: Optional[float] = None,
    document_type: Optional[str] = None,
    handwritten_probability: Optional[float] = None,
    is_visible: Optional[bool] = None,
    handwritten_area_pct: Optional[float] = None,
    review_required: Optional[bool] = None,
) -> None:
    """Upsert one page's quality / HW / page-type / rotation row."""
    import json

    detail = quality_detail if quality_detail is not None else {}
    conn.execute(
        """
        INSERT INTO ocr_quality_results (
            chart_id, page_id, quality_tag, quality_score, quality_detail,
            input_dpi, printed_or_handwritten, hw_method, hw_confidence,
            document_type, handwritten_probability, is_visible,
            handwritten_area_pct, review_required,
            orientation_angle, tilt_angle, mirrored, rotation_applied
        ) VALUES (
            %s, %s, %s, %s, %s::jsonb, %s, %s, %s, %s,
            %s, %s, %s, %s, %s,
            %s, %s, %s, %s
        )
        ON CONFLICT (page_id) DO UPDATE SET
            quality_tag             = EXCLUDED.quality_tag,
            quality_score           = EXCLUDED.quality_score,
            quality_detail          = EXCLUDED.quality_detail,
            input_dpi               = EXCLUDED.input_dpi,
            printed_or_handwritten  = EXCLUDED.printed_or_handwritten,
            hw_method               = EXCLUDED.hw_method,
            hw_confidence           = EXCLUDED.hw_confidence,
            document_type           = EXCLUDED.document_type,
            handwritten_probability = EXCLUDED.handwritten_probability,
            is_visible              = EXCLUDED.is_visible,
            handwritten_area_pct    = EXCLUDED.handwritten_area_pct,
            review_required         = EXCLUDED.review_required,
            orientation_angle       = EXCLUDED.orientation_angle,
            tilt_angle              = EXCLUDED.tilt_angle,
            mirrored                = EXCLUDED.mirrored,
            rotation_applied        = EXCLUDED.rotation_applied,
            updated_at              = now()
        """,
        (
            chart_id, page_id, quality_tag, quality_score,
            json.dumps(detail, default=str),
            input_dpi,
            printed_or_handwritten, hw_method, hw_confidence,
            document_type, handwritten_probability, is_visible,
            handwritten_area_pct, review_required,
            orientation_angle, tilt_angle, mirrored, rotation_applied,
        ),
    )


@_dispatch
def set_rotation(
    conn: Any,
    *,
    chart_id: int,
    page_id: int,
    orientation_angle: float,
    tilt_angle: float,
    mirrored: bool,
    rotation_applied: bool,
    confidences: dict[str, float],
    detail: dict[str, Any],
) -> None:
    """The rotation stage's row (2026-12-06, user; Overview stage 2): the turn, flip and tilt, their
    confidences merged into ``quality_detail.confidences`` and the decision into
    ``quality_detail.rotation``. Every other column (the quality stage's) is left alone."""
    import json

    conn.execute(
        """
        INSERT INTO ocr_quality_results (
            chart_id, page_id, orientation_angle, tilt_angle, mirrored, rotation_applied, quality_detail
        ) VALUES (%s, %s, %s, %s, %s, %s, jsonb_build_object('confidences', %s::jsonb, 'rotation', %s::jsonb))
        ON CONFLICT (page_id) DO UPDATE SET
            orientation_angle = EXCLUDED.orientation_angle,
            tilt_angle        = EXCLUDED.tilt_angle,
            mirrored          = EXCLUDED.mirrored,
            rotation_applied  = EXCLUDED.rotation_applied,
            quality_detail    = ocr_quality_results.quality_detail
                                || jsonb_build_object(
                                    'confidences',
                                    coalesce(ocr_quality_results.quality_detail -> 'confidences', '{}'::jsonb)
                                    || (EXCLUDED.quality_detail -> 'confidences'),
                                    'rotation', EXCLUDED.quality_detail -> 'rotation'),
            updated_at        = now()
        """,
        (chart_id, page_id, orientation_angle, tilt_angle, mirrored, rotation_applied,
         json.dumps(confidences, default=str), json.dumps(detail, default=str)),
    )


@_dispatch
def get_quality_map(conn: Any, chart_id: int) -> dict[int, dict[str, Any]]:
    rows = conn.execute(
        "SELECT * FROM ocr_quality_results WHERE chart_id = %s", (chart_id,)
    ).fetchall()
    return {r["page_id"]: r for r in rows}


@_dispatch
def set_quality_tag(
    conn: Any,
    *,
    page_id: int,
    quality_tag: Optional[str],
    quality_detail: dict[str, Any],
    review_required: Optional[bool],
    is_readable: Optional[bool] = None,
    readability: Optional[dict[str, Any]] = None,
    quality_score: Optional[float] = None,
) -> None:
    """Re-grade one page after stage 1 (the Docling / Tesseract overlap check). ``quality_score``
    (2026-12-06, user): the score capped into the new grade's band, when given. ``is_readable``
    (2026-11-28, user): written when the column exists (migrations/2026-11-28.sql); ``readability``
    (Readability v2): readability_score / _confidence / _rule / _review_required, each when its
    column exists."""
    import json

    conn.execute(
        """
        UPDATE ocr_quality_results
           SET quality_tag = %s, quality_detail = %s::jsonb, review_required = %s,
               updated_at = now()
         WHERE page_id = %s
        """,
        (quality_tag, json.dumps(quality_detail, default=str), review_required, page_id),
    )
    if quality_score is not None:
        conn.execute("UPDATE ocr_quality_results SET quality_score = %s WHERE page_id = %s", (quality_score, page_id))
    if is_readable is not None and _has_column(conn, "ocr_quality_results", "is_readable"):
        conn.execute("UPDATE ocr_quality_results SET is_readable = %s WHERE page_id = %s", (is_readable, page_id))
    for column, value in (readability or {}).items():
        if column in READABILITY_COLUMNS and _has_column(conn, "ocr_quality_results", column):
            conn.execute(f"UPDATE ocr_quality_results SET {column} = %s WHERE page_id = %s", (value, page_id))


READABILITY_COLUMNS = ("readability_score", "readability_confidence", "readability_rule", "readability_review_required")


_COLUMNS_PRESENT: dict[tuple[str, str], bool] = {}


def _has_column(conn: Any, table: str, column: str) -> bool:
    """Whether the table has the column (a database not migrated yet keeps working). Read once."""
    key = (table, column)
    if key not in _COLUMNS_PRESENT:
        row = conn.execute(
            "SELECT 1 FROM information_schema.columns WHERE table_name = %s AND column_name = %s "
            "AND table_schema = current_schema()", (table, column)).fetchone()
        _COLUMNS_PRESENT[key] = row is not None
        if row is None:
            logger.warning("%s.%s missing: not written until schema/migrations/2026-11-28.sql is applied", table, column)
    return _COLUMNS_PRESENT[key]


# Page decisions read document_type. Printed and visual pages are read as
# printed text; every other type (handwritten, form, blank, uncertain) skips
# the Tesseract blank/junk pass and is judged on final OCR.
PRINTED_TYPES = frozenset({"printed", "visual"})
# A row written before document_type existed falls back to the old label.
# HW stage methods for a page with no ink: an empty sheet, or faint marks only.
NO_INK_HW_METHODS = frozenset({"blank_page", "faint_marks_only"})

_PAGE_TYPE_SQL = """lower(coalesce(
    document_type,
    CASE lower(printed_or_handwritten) WHEN 'mixed' THEN 'form'
         ELSE printed_or_handwritten END,
    ''))"""


def page_type(quality_row: Optional[dict[str, Any]]) -> str:
    """The page's document_type, lowercase; '' when it was never classified."""
    if not quality_row:
        return ""
    doc = str(quality_row.get("document_type") or "").strip().lower()
    if doc:
        return doc
    legacy = str(quality_row.get("printed_or_handwritten") or "").strip().lower()
    return "form" if legacy == "mixed" else legacy


def is_printed_type(document_type: str) -> bool:
    return document_type in PRINTED_TYPES


@_dispatch
def handwritten_page_ids(conn: Any, chart_id: int) -> set[int]:
    rows = conn.execute(
        f"""
        SELECT page_id FROM ocr_quality_results
         WHERE chart_id = %s AND {_PAGE_TYPE_SQL} = 'handwritten'
        """,
        (chart_id,),
    ).fetchall()
    return {r["page_id"] for r in rows}


@_dispatch
def non_printed_page_ids(conn: Any, chart_id: int) -> set[int]:
    """Pages whose OCR text alone is not trusted (modules/ocr/routing.text_unsure): Printed Low,
    Mixed, Handwritten, Form, Visual, Uncertain. The duplicate check compares their images too.
    Not a page the HW stage found no ink on, nor one typed Blank."""
    from modules.ocr.routing import text_unsure

    rows = conn.execute(
        "SELECT * FROM ocr_quality_results WHERE chart_id = %s", (chart_id,)
    ).fetchall()
    return {r["page_id"] for r in rows if text_unsure(r)}


@_dispatch
def low_quality_page_ids(conn: Any, chart_id: int) -> set[int]:
    """Pages with measured quality_tag = low — skip blank/junk pass 1."""
    rows = conn.execute(
        """
        SELECT page_id FROM ocr_quality_results
         WHERE chart_id = %s AND lower(coalesce(quality_tag, '')) = 'low'
        """,
        (chart_id,),
    ).fetchall()
    return {r["page_id"] for r in rows}


@_dispatch
def high_quality_printed_page_ids(conn: Any, chart_id: int) -> set[int]:
    """High-quality printed pages — Azure final2 is skipped (final1 is enough). Visual
    pages are not skipped (2026-10-21): only printed + high."""
    rows = conn.execute(
        f"""
        SELECT page_id FROM ocr_quality_results
         WHERE chart_id = %s
           AND lower(coalesce(quality_tag, '')) = 'high'
           AND {_PAGE_TYPE_SQL} = 'printed'
        """,
        (chart_id,),
    ).fetchall()
    return {r["page_id"] for r in rows}


def page_blocks_prelim(
    quality_row: Optional[dict[str, Any]],
) -> bool:
    """True when prelim text must not be used (any non-printed type, or low quality)."""
    if not quality_row:
        return False
    kind = page_type(quality_row)
    tag = str(quality_row.get("quality_tag") or "").strip().lower()
    if kind and not is_printed_type(kind):
        return True
    if tag == "low":
        return True
    return False


# ---------------------------------------------------------------------------
# blank / junk / duplicate
# ---------------------------------------------------------------------------


# 2026-12-12 (user: blank / junk stuck on an ALTER TABLE): ``ALTER TABLE ... ADD COLUMN IF NOT EXISTS``
# takes an ACCESS EXCLUSIVE lock even when the column is there, so it waited behind any open read of
# the table (another chart in the same worker, review-ui) and every later query queued behind it. Now
# the catalog is read first (no table lock); the ALTER runs only when a column is really missing, and
# gives up after 5 s (logged) instead of blocking the chart.
def _ensure_columns(conn: Any, table: str, columns: Sequence[str], ddl: Sequence[str]) -> None:
    # Rows are dicts (dict_row) on a pooled connection, tuples on a plain one (2026-12-13: r[0] on a
    # dict raised KeyError and the blank / junk write never started).
    present = {(r["column_name"] if isinstance(r, dict) else r[0]) for r in conn.execute(
        "SELECT column_name FROM information_schema.columns "
        "WHERE table_schema = current_schema() AND table_name = %s", (table,)).fetchall()}
    if all(c in present for c in columns):
        return
    try:
        conn.execute("SAVEPOINT ensure_columns")
        conn.execute("SET LOCAL lock_timeout = '5s'")
        for statement in ddl:
            conn.execute(statement)
        conn.execute("RELEASE SAVEPOINT ensure_columns")
    except Exception as exc:  # noqa: BLE001 - a missing optional column must not stop the chart
        conn.execute("ROLLBACK TO SAVEPOINT ensure_columns")
        logger.warning("%s: columns not added (%s); run schema/migrate.sql", table, type(exc).__name__)


# Databases created before duplicate_confidence (2026-10-22) gain it on the first write.
_ADD_MATCH_SCORES = (  # 2026-12-22 (migrations/2026-12-22.sql)
    "ALTER TABLE blank_junk_classification ADD COLUMN IF NOT EXISTS page_match_score NUMERIC(5,4), "
    "ADD COLUMN IF NOT EXISTS encounter_match_score NUMERIC(5,4)"
)
_ADD_DUPLICATE_CONFIDENCE = (
    "ALTER TABLE blank_junk_classification "
    "ADD COLUMN IF NOT EXISTS duplicate_confidence NUMERIC(5,4)"
)
_duplicate_confidence_ready = False


def _blank_junk_columns_ready(conn: Any) -> None:
    global _duplicate_confidence_ready
    if not _duplicate_confidence_ready:
        _ensure_columns(conn, "blank_junk_classification", ("duplicate_confidence",), (_ADD_DUPLICATE_CONFIDENCE,))
        _ensure_columns(conn, "blank_junk_classification", ("page_match_score", "encounter_match_score"),
                        (_ADD_MATCH_SCORES,))
        _duplicate_confidence_ready = True


@_dispatch
def upsert_blank_junk(
    conn: Any,
    *,
    chart_id: int,
    page_id: int,
    blank_junk_flag: str,
    pass_no: int,
    ocr_source: str,
    junk_subtype: Optional[str] = None,
    duplicate_of_page_id: Optional[int] = None,
    confidence: Optional[float] = None,
    reason: Optional[str] = None,
    is_final: bool = False,
    duplicate_confidence: Optional[float] = None,
    page_match_score: Optional[float] = None,
    encounter_match_score: Optional[float] = None,
) -> None:
    """Write one pass's verdict. `is_final` is set separately by mark_final()
    so that exactly one row per page carries it. ``duplicate_confidence`` is the
    page's highest duplicate similarity (None when it was never compared)."""
    _blank_junk_columns_ready(conn)
    conn.execute(
        """
        INSERT INTO blank_junk_classification (
            chart_id, page_id, pass_no, blank_junk_flag, junk_subtype,
            duplicate_of_page_id, ocr_source, confidence, reason, is_final,
            duplicate_confidence, page_match_score, encounter_match_score
        ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        ON CONFLICT (page_id, pass_no) DO UPDATE SET
            blank_junk_flag      = EXCLUDED.blank_junk_flag,
            junk_subtype         = EXCLUDED.junk_subtype,
            duplicate_of_page_id = EXCLUDED.duplicate_of_page_id,
            ocr_source           = EXCLUDED.ocr_source,
            confidence           = EXCLUDED.confidence,
            reason               = EXCLUDED.reason,
            duplicate_confidence = EXCLUDED.duplicate_confidence,
            page_match_score     = EXCLUDED.page_match_score,
            encounter_match_score = EXCLUDED.encounter_match_score,
            updated_at           = now()
        """,
        (
            chart_id, page_id, pass_no, blank_junk_flag, junk_subtype,
            duplicate_of_page_id, ocr_source, confidence, reason, is_final,
            duplicate_confidence, page_match_score, encounter_match_score,
        ),
    )


@_dispatch
def delete_blank_junk(
    conn: Any,
    chart_id: int,
    pass_no: int,
    page_ids: Sequence[int],
) -> None:
    """Drop this pass's verdicts for pages the pass is skipping.

    A leftover row from an earlier run is still the highest pass, so
    ``mark_blank_junk_final`` would keep it over the verdict that should stand.
    """
    if not page_ids:
        return
    conn.execute(
        """
        DELETE FROM blank_junk_classification
         WHERE chart_id = %s
           AND pass_no = %s
           AND page_id IN (SELECT unnest(%s::bigint[]))
        """,
        (chart_id, pass_no, list(page_ids)),
    )


@_dispatch
def mark_blank_junk_final(conn: Any, chart_id: int) -> None:
    """Stamp the highest pass per page as the final verdict.

    Runs in two statements because a partial unique index on (page_id) WHERE
    is_final rejects a moment where two rows for one page are both final.
    """
    conn.execute(
        "UPDATE blank_junk_classification SET is_final = FALSE WHERE chart_id = %s",
        (chart_id,),
    )
    conn.execute(
        """
        UPDATE blank_junk_classification SET is_final = TRUE
         WHERE id IN (
             SELECT DISTINCT ON (page_id) id
               FROM blank_junk_classification
              WHERE chart_id = %s
              ORDER BY page_id, pass_no DESC, updated_at DESC NULLS LAST, id DESC
         )
        """,
        (chart_id,),
    )


@_dispatch
def get_blank_junk_reasons(conn: Any, chart_id: int, *, pass_no: int) -> dict[int, str]:
    """page_id -> one pass's verdict reason (blank_junk_classification.reason)."""
    rows = conn.execute(
        """
        SELECT page_id, reason FROM blank_junk_classification
         WHERE chart_id = %s AND pass_no = %s
        """,
        (chart_id, pass_no),
    ).fetchall()
    return {r["page_id"]: r["reason"] or "" for r in rows}


@_dispatch
def get_blank_junk_flags(
    conn: Any,
    chart_id: int,
    *,
    pass_no: Optional[int] = None,
    final_only: bool = False,
) -> dict[int, str]:
    if final_only:
        return {
            pid: row["blank_junk_flag"]
            for pid, row in get_blank_junk_final(conn, chart_id).items()
        }
    if pass_no is not None:
        rows = conn.execute(
            """
            SELECT page_id, blank_junk_flag FROM blank_junk_classification
             WHERE chart_id = %s AND pass_no = %s
            """,
            (chart_id, pass_no),
        ).fetchall()
    else:
        rows = conn.execute(
            """
            SELECT DISTINCT ON (page_id) page_id, blank_junk_flag
              FROM blank_junk_classification
             WHERE chart_id = %s
             ORDER BY page_id, pass_no DESC, updated_at DESC NULLS LAST
            """,
            (chart_id,),
        ).fetchall()
    return {r["page_id"]: r["blank_junk_flag"] for r in rows}


@_dispatch
def revise_blank_junk_final(
    conn: Any,
    page_id: int,
    *,
    blank_junk_flag: str,
    duplicate_of_page_id: Optional[int],
    reason: str,
    junk_subtype: Optional[str] = None,
    confidence: Optional[float] = None,
) -> None:
    """Change a page's final blank / junk verdict in place: continuity's duplicate check
    (modules/continuity/duplicates.py) makes a partial duplicate a duplicate, or a
    duplicate a Main page with duplicate content; its short-page check
    (modules/continuity/short_pages.py) makes a Main page Junk / Others.
    ``junk_subtype`` / ``confidence`` change only when given; a page that is no longer
    junk loses its subtype."""
    _blank_junk_columns_ready(conn)
    conn.execute(
        """
        UPDATE blank_junk_classification
           SET blank_junk_flag = %s, duplicate_of_page_id = %s, reason = %s,
               junk_subtype = CASE WHEN %s = 'junk' THEN COALESCE(%s, junk_subtype) END,
               confidence = COALESCE(%s, confidence),
               updated_at = now()
         WHERE page_id = %s AND is_final
        """,
        (blank_junk_flag, duplicate_of_page_id, reason, blank_junk_flag, junk_subtype, confidence, page_id),
    )


@_dispatch
def get_blank_junk_final(conn: Any, chart_id: int) -> dict[int, dict[str, Any]]:
    """The verdict every later stage reads, per page: flag, junk_subtype, confidence, reason.

    2026-12-12 (user): the blank / junk stage's own verdict; the LLM's answer goes to Final (LLM) only
    (imaging_final_llm). ``raw_*`` keys kept for readers (the same values)."""
    rows = conn.execute(
        """
        SELECT page_id, blank_junk_flag, junk_subtype, confidence, duplicate_of_page_id, reason,
               pass_no, ocr_source, to_jsonb(b) ->> 'duplicate_confidence' AS duplicate_confidence
          FROM blank_junk_classification b
         WHERE chart_id = %s AND is_final
        """,
        (chart_id,),
    ).fetchall()
    return {int(r["page_id"]): blank_junk_effective(dict(r)) for r in rows}


def _number(value: Any) -> Optional[float]:
    try:
        return None if value is None else float(value)
    except (TypeError, ValueError):
        return None


def blank_junk_effective(row: dict[str, Any]) -> dict[str, Any]:
    """A blank_junk_classification row as later stages read it (the stage's own verdict)."""
    return {**row, "raw_blank_junk_flag": row.get("blank_junk_flag"), "raw_junk_subtype": row.get("junk_subtype"),
            "raw_confidence": row.get("confidence"), "duplicate_confidence": _number(row.get("duplicate_confidence"))}


# ---------------------------------------------------------------------------
# DOS
# ---------------------------------------------------------------------------


@_dispatch
def upsert_dos(
    conn: Any,
    *,
    chart_id: int,
    page_id: int,
    date_of_service_from: Optional[str],
    date_of_service_to: Optional[str],
    date_of_service_from_doclevel: Optional[str],
    date_of_service_to_doclevel: Optional[str],
    confidence: Optional[float],
    all_dates: Optional[Sequence[dict[str, Any]]] = None,
    extraction_method: Optional[str] = None,
) -> None:
    """One row per page: the single page/document-level pairs plus every date.

    `all_dates` items use the DOS library's key names (dos_from / dos_to); they
    are normalised here to the column names the `dates` array documents, so the
    stored JSON and the surrounding columns share one vocabulary.
    `date_count` is generated by the database from `dates`.
    """
    dates = [
        {
            "seq": seq,
            "date_of_service_from": item.get("dos_from"),
            "date_of_service_to": item.get("dos_to"),
            "source_keyword": item.get("source_keyword"),
            "confidence": item.get("confidence"),
        }
        for seq, item in enumerate(all_dates or [], start=1)
    ]
    conn.execute(
        """
        INSERT INTO dos_extraction_results (
            chart_id, page_id,
            date_of_service_from, date_of_service_to,
            date_of_service_from_doclevel, date_of_service_to_doclevel,
            dates, extraction_method, confidence
        ) VALUES (%s, %s, %s, %s, %s, %s, %s::jsonb, %s, %s)
        ON CONFLICT (page_id) DO UPDATE SET
            date_of_service_from          = EXCLUDED.date_of_service_from,
            date_of_service_to            = EXCLUDED.date_of_service_to,
            date_of_service_from_doclevel = EXCLUDED.date_of_service_from_doclevel,
            date_of_service_to_doclevel   = EXCLUDED.date_of_service_to_doclevel,
            dates                         = EXCLUDED.dates,
            extraction_method             = EXCLUDED.extraction_method,
            confidence                    = EXCLUDED.confidence,
            updated_at                    = now()
        """,
        (
            chart_id, page_id,
            date_of_service_from, date_of_service_to,
            date_of_service_from_doclevel, date_of_service_to_doclevel,
            json.dumps(dates), extraction_method, confidence,
        ),
    )


@_dispatch
def set_readability_llm(conn: Any, *, chart_id: int, page_id: int, value: dict[str, Any]) -> None:
    """A page's Extracted (LLM) readability (2026-12-06, user; modules/llm_assist): the LLM's
    answer for a Q1 page, kept apart from the rules' answer as ``quality_detail.readability_llm``
    ({is_readable, cause, confidence, method, reason, review}). Final reads it where method is llm."""
    conn.execute(
        """
        UPDATE ocr_quality_results
           SET quality_detail = jsonb_set(COALESCE(quality_detail, '{}'::jsonb), '{readability_llm}', %s::jsonb)
         WHERE chart_id = %s AND page_id = %s
        """,
        (json.dumps(value, default=str), chart_id, page_id),
    )


# ---------------------------------------------------------------------------
# Page classification (codeable) + encounter type + page sequencing
# ---------------------------------------------------------------------------


def _confidence_level(confidence: Optional[float]) -> Optional[str]:
    """The confidence's band (modules/confidence.py): high >= 0.80, medium >= 0.50,
    low below (flagged for review)."""
    from modules import confidence as conf

    return conf.level(None if confidence is None else float(confidence))


PAGE_CLASSIFICATION_FIELDS = (
    "page_type", "page_subtype", "model_type", "classification_category",
    "duplicate_flag", "confidence", "confidence_level", "decided_by", "needs_review",
    "bert_model_type", "bert_confidence", "keyword_page_subtype", "keyword_score",
    "keyword_margin", "keyword_title_hit", "axes",
)


@_dispatch
def upsert_page_classification(
    conn: Any,
    *,
    chart_id: int,
    page_id: int,
    page_subtype: Optional[str],
    classification_category: str,
    confidence: Optional[float] = None,
    duplicate_flag: bool = False,
    **fields: Any,
) -> None:
    """One page's classification: taxonomy names, ladder step, raw model outputs."""
    row = {
        "page_type": None, "model_type": None, "decided_by": None, "needs_review": False,
        "bert_model_type": None, "bert_confidence": None, "keyword_page_subtype": None,
        "keyword_score": None, "keyword_margin": None, "keyword_title_hit": None,
        "axes": None,
        **fields,
        "page_subtype": (page_subtype or "")[:200] or None,
        "classification_category": classification_category,
        "duplicate_flag": bool(duplicate_flag),
        "confidence": confidence,
        "confidence_level": _confidence_level(confidence),
    }
    if row["axes"] is not None:
        row["axes"] = json.dumps(row["axes"], default=str)
    values = [row[name] for name in PAGE_CLASSIFICATION_FIELDS]
    conn.execute(
        f"""
        INSERT INTO page_classification (chart_id, page_id, {", ".join(PAGE_CLASSIFICATION_FIELDS)})
        VALUES (%s, %s, {", ".join(["%s"] * len(PAGE_CLASSIFICATION_FIELDS))})
        ON CONFLICT (page_id) DO UPDATE SET
            {", ".join(f"{c} = EXCLUDED.{c}" for c in PAGE_CLASSIFICATION_FIELDS)},
            updated_at = now()
        """,
        (chart_id, page_id, *values),
    )


@_dispatch
def upsert_encounter(
    conn: Any,
    *,
    chart_id: int,
    page_id: int,
    encounter_type: str,
    confidence: Optional[float] = None,
    matched_keyword: Optional[str] = None,
    encounter_seq: Optional[int] = None,
    decided_by: Optional[str] = None,
    reason: Optional[str] = None,
    conflict: bool = False,
    contenders: Sequence[str] = (),
) -> None:
    """One page's encounter type, with the encounter it belongs to and how that
    encounter's setting was decided (the same on every page of the encounter)."""
    global _encounter_columns_ready
    if not _encounter_columns_ready:
        _ensure_columns(conn, "encounter_type_results",
                        ("encounter_seq", "decided_by", "reason", "conflict", "contenders"), (_ADD_ENCOUNTER_COLUMNS,))
        _encounter_columns_ready = True
    conn.execute(
        """
        INSERT INTO encounter_type_results (
            chart_id, page_id, encounter_type, confidence, matched_keyword,
            encounter_seq, decided_by, reason, conflict, contenders
        ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb)
        ON CONFLICT (page_id) DO UPDATE SET
            encounter_type  = EXCLUDED.encounter_type,
            confidence      = EXCLUDED.confidence,
            matched_keyword = EXCLUDED.matched_keyword,
            encounter_seq   = EXCLUDED.encounter_seq,
            decided_by      = EXCLUDED.decided_by,
            reason          = EXCLUDED.reason,
            conflict        = EXCLUDED.conflict,
            contenders      = EXCLUDED.contenders,
            updated_at      = now()
        """,
        (
            chart_id,
            page_id,
            encounter_type,
            confidence,
            (matched_keyword or "")[:200] or None,
            encounter_seq,
            (decided_by or "")[:40] or None,
            reason or None,
            bool(conflict),
            json.dumps(list(contenders or [])),
        ),
    )


# The encounter columns (schema/migrations/2026-10-25.sql), added on first write so a database
# that has not run the file still gets them.
_ADD_ENCOUNTER_COLUMNS = (
    "ALTER TABLE encounter_type_results "
    "ADD COLUMN IF NOT EXISTS encounter_seq INT, "
    "ADD COLUMN IF NOT EXISTS decided_by VARCHAR(40), "
    "ADD COLUMN IF NOT EXISTS reason TEXT, "
    "ADD COLUMN IF NOT EXISTS conflict BOOLEAN NOT NULL DEFAULT FALSE, "
    "ADD COLUMN IF NOT EXISTS contenders JSONB NOT NULL DEFAULT '[]'::jsonb"
)
_encounter_columns_ready = False


@_dispatch
def delete_encounter(conn: Any, chart_id: int, page_ids: Sequence[int]) -> None:
    """Drop encounter rows for pages that are now unresolved.

    Only resolved pages get a row, so a page that had a type on an earlier run
    and has none now would otherwise keep the old answer.
    """
    if not page_ids:
        return
    conn.execute(
        """
        DELETE FROM encounter_type_results
         WHERE chart_id = %s
           AND page_id IN (SELECT unnest(%s::bigint[]))
        """,
        (chart_id, list(page_ids)),
    )


@_dispatch
def upsert_sequencing(
    conn: Any,
    *,
    chart_id: int,
    page_id: int,
    original_page_number: Optional[int],
    seq: Optional[int],
    confidence: Optional[float] = None,
    sequence_method: Optional[str] = None,
    review_flag: bool = False,
) -> None:
    conn.execute(
        """
        INSERT INTO page_sequencing_results (
            chart_id, page_id, original_page_number, seq,
            confidence, sequence_method, review_flag
        ) VALUES (%s, %s, %s, %s, %s, %s, %s)
        ON CONFLICT (page_id) DO UPDATE SET
            original_page_number = EXCLUDED.original_page_number,
            seq                  = EXCLUDED.seq,
            confidence           = EXCLUDED.confidence,
            sequence_method      = EXCLUDED.sequence_method,
            review_flag          = EXCLUDED.review_flag,
            updated_at           = now()
        """,
        (
            chart_id,
            page_id,
            original_page_number,
            seq,
            confidence,
            (sequence_method or "")[:64] or None,
            bool(review_flag),
        ),
    )


@_dispatch
def get_page_types(conn: Any, chart_id: int) -> dict[int, str]:
    """``page_classification.page_subtype`` keyed by page_id."""
    rows = conn.execute(
        "SELECT page_id, page_subtype FROM page_classification WHERE chart_id = %s",
        (chart_id,),
    ).fetchall()
    return {int(row["page_id"]): row["page_subtype"] or "" for row in rows}


PROVIDER_SIGNATURE_COLUMNS = (
    "signature_present", "signature_key", "region", "scale", "sentence", "ner_text",
    "provider_name", "provider_credentials", "signers", "provider_version",
    "signature_date", "confidence", "source",
)
_PROVIDER_SIGNATURE_PRESENT: Optional[tuple[str, ...]] = None


def _table_columns(conn: Any, table: str) -> set[str]:
    rows = conn.execute(
        "SELECT column_name FROM information_schema.columns "
        "WHERE table_name = %s AND table_schema = current_schema()",
        (table,),
    ).fetchall()
    return {str(r["column_name"]) for r in rows}


@_dispatch
def upsert_provider_signature(conn: Any, *, chart_id: int, page_id: int, fields: dict[str, Any]) -> None:
    """One page's provider signature (stage kv_extract; results.signature_fields), the
    same values as <chart>_provider_signature.csv. Writes the columns the table has, so a
    database without the 2026-10-18 columns keeps working."""
    global _PROVIDER_SIGNATURE_PRESENT
    if _PROVIDER_SIGNATURE_PRESENT is None:
        present = _table_columns(conn, "provider_signature_results")
        _PROVIDER_SIGNATURE_PRESENT = tuple(c for c in PROVIDER_SIGNATURE_COLUMNS if c in present)
        missing = [c for c in PROVIDER_SIGNATURE_COLUMNS if c not in present]
        if missing:
            logger.warning(
                "provider_signature_results lacks %s: apply schema/migrations/2026-10-16.sql",
                ", ".join(missing),
            )
    columns = _PROVIDER_SIGNATURE_PRESENT
    row = {**fields, "signature_present": bool(fields.get("signature_present"))}
    values = [
        json.dumps(row.get(c) or [], default=str) if c == "signers" else row.get(c)
        for c in columns
    ]
    conn.execute(
        f"""
        INSERT INTO provider_signature_results (chart_id, page_id, {", ".join(columns)})
        VALUES (%s, %s, {", ".join(["%s"] * len(columns))})
        ON CONFLICT (page_id) DO UPDATE SET
            {", ".join(f"{c} = EXCLUDED.{c}" for c in columns)},
            updated_at = now()
        """,
        (chart_id, page_id, *values),
    )


@_dispatch
def get_provider_signature_map(conn: Any, chart_id: int) -> dict[int, dict[str, Any]]:
    """provider_signature_results by page_id."""
    return _by_page(conn, "SELECT * FROM provider_signature_results WHERE chart_id = %s", chart_id)


@_dispatch
def get_additional_page_details_map(conn: Any, chart_id: int) -> dict[int, dict[str, Any]]:
    """``additional_page_details`` by page_id: the printed page number and section headers
    the key/value stage stored."""
    return _by_page(conn, "SELECT * FROM additional_page_details WHERE chart_id = %s", chart_id)


# Databases created before heading_candidates (2026-10-21) gain it on the first write.
_ADD_HEADING_CANDIDATES = (
    "ALTER TABLE additional_page_details "
    "ADD COLUMN IF NOT EXISTS heading_candidates JSONB NOT NULL DEFAULT '{}'::jsonb, "
    "ADD COLUMN IF NOT EXISTS extraction_fields JSONB NOT NULL DEFAULT '{}'::jsonb"
)
_heading_candidates_ready = False


@_dispatch
def upsert_additional_page_details(
    conn: Any, *, chart_id: int, page_id: int, fields: dict[str, Any]
) -> None:
    """Printed page number, section headers, every heading candidate and every staged
    field for one page (key/value stage)."""
    global _heading_candidates_ready
    if not _heading_candidates_ready:
        _ensure_columns(conn, "additional_page_details", ("heading_candidates", "extraction_fields"),
                        (_ADD_HEADING_CANDIDATES,))
        _heading_candidates_ready = True
    conn.execute(
        """
        INSERT INTO additional_page_details (
            chart_id, page_id, page_number_key, page_number_region,
            page_number_sentence, page_number_value, printed_page_no,
            printed_page_total, confidence, source, section_headers,
            heading_candidates, extraction_fields
        ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s::jsonb, %s::jsonb)
        ON CONFLICT (page_id) DO UPDATE SET
            page_number_key      = EXCLUDED.page_number_key,
            page_number_region   = EXCLUDED.page_number_region,
            page_number_sentence = EXCLUDED.page_number_sentence,
            page_number_value    = EXCLUDED.page_number_value,
            printed_page_no      = EXCLUDED.printed_page_no,
            printed_page_total   = EXCLUDED.printed_page_total,
            confidence           = EXCLUDED.confidence,
            source               = EXCLUDED.source,
            section_headers      = EXCLUDED.section_headers,
            heading_candidates   = EXCLUDED.heading_candidates,
            extraction_fields    = EXCLUDED.extraction_fields,
            updated_at           = now()
        """,
        (
            chart_id,
            page_id,
            (fields.get("page_number_key") or "")[:200] or None,
            (fields.get("page_number_region") or "")[:50] or None,
            fields.get("page_number_sentence") or None,
            fields.get("page_number_value") or None,
            (str(fields.get("printed_page_no") or ""))[:20] or None,
            (str(fields.get("printed_page_total") or ""))[:20] or None,
            fields.get("confidence"),
            (fields.get("source") or "")[:20] or None,
            json.dumps(fields.get("section_headers") or [], default=str),
            json.dumps(fields.get("heading_candidates") or {}, default=str),
            json.dumps(fields.get("extraction_fields") or {}, default=str),
        ),
    )


IMAGING_FINAL_COLUMNS = (
    "member_name",
    "member_dob",
    "member_id",
    "printed_or_handwritten",
    "handwritten_area_pct",
    "is_visible",
    "quality_tag",
    "orientation_angle",
    "tilt_angle",
    "mirrored",
    "blank_junk_flag",
    "is_duplicate",
    "document_seq",
    "page_type",
    "page_subtype",
    "model_type",
    "codability",
    "classification_category",
    "page_type_source",
    "continuation_rule",
    "needs_review",
    "dos_from",
    "dos_to",
    "dos_source",
    "encounter_type",
    "provider_name",
    "signature_present",
    "seq",
    "duplicate_of_page_id",
    # Appended so the Final CSV's columns above keep their places.
    "specialty",
    "provider_credentials",
    "signers",
    "provider_version",
    "provider_confidence",
    # 2026-10-25: each Final value's confidence on the one scale (modules/confidence.py)
    # and the values below the review line.
    "confidences",
    "review_fields",
    # 2026-11-28 (user, Readability v2): appended at the end so the client columns keep their
    # places; the Final CSV takes is_readable and readability_confidence (not the rule).
    "is_readable",
    "readability_confidence",
    "readability_rule",
)

# 2026-12-12 (user): Final (LLM) is its own table, imaging_final_llm -- one row per page with Final's
# columns: a copy of the page's imaging_final row (llm_final makes it), the LLM's values where it
# answered (llm_final, llm_encounter). Extracted = the stage tables, Final = imaging_final.
IMAGING_FINAL_LLM_COLUMNS = (*IMAGING_FINAL_COLUMNS, "member_match", "llm_detail")
_IMAGING_FINAL_LLM_JSON = ("signers", "confidences", "review_fields", "llm_detail")


_IMAGING_FINAL_PRESENT: Optional[tuple[str, ...]] = None
_IMAGING_FINAL_JSON = ("signers", "confidences", "review_fields")


def _imaging_final_columns(conn: Any) -> tuple[str, ...]:
    """IMAGING_FINAL_COLUMNS the table has. A database from before a column was added
    (schema/migrations/2026-10-16.sql not run yet) keeps working without it. Read once."""
    global _IMAGING_FINAL_PRESENT
    if _IMAGING_FINAL_PRESENT is None:
        rows = conn.execute(
            "SELECT column_name FROM information_schema.columns "
            "WHERE table_name = 'imaging_final' AND table_schema = current_schema()"
        ).fetchall()
        present = {str(r["column_name"]) for r in rows}
        missing = [c for c in IMAGING_FINAL_COLUMNS if c not in present]
        if missing:
            logger.warning(
                "imaging_final lacks %s: not written until schema/migrations/2026-10-16.sql is applied",
                ", ".join(missing),
            )
        _IMAGING_FINAL_PRESENT = tuple(c for c in IMAGING_FINAL_COLUMNS if c in present) if present else IMAGING_FINAL_COLUMNS
    return _IMAGING_FINAL_PRESENT


@_dispatch
def get_imaging_final_map(conn: Any, chart_id: int) -> dict[int, dict[str, Any]]:
    """page_id -> the page's imaging_final row (Final values; llm_final and llm_encounter read them)."""
    return _by_page(conn, "SELECT * FROM imaging_final WHERE chart_id = %s", chart_id)


@_dispatch
def replace_imaging_final_llm(conn: Any, chart_id: int) -> int:
    """2026-12-12 (user): the chart's imaging_final_llm = a copy of its imaging_final rows (a page the
    LLM is not asked about keeps Final's values). Returns the rows copied."""
    columns = ", ".join(_imaging_final_columns(conn))
    conn.execute("DELETE FROM imaging_final_llm WHERE chart_id = %s", (chart_id,))
    cur = conn.execute(
        f"INSERT INTO imaging_final_llm (chart_id, page_id, {columns}) "
        f"SELECT chart_id, page_id, {columns} FROM imaging_final WHERE chart_id = %s",
        (chart_id,),
    )
    return int(getattr(cur, "rowcount", 0) or 0)


@_dispatch
def set_final_seq(conn: Any, *, chart_id: int, page_id: int, seq: Optional[int]) -> None:
    """2026-12-12 (user): page sequencing runs last, on Final (LLM) values; its one sequence goes on
    both imaging_final and imaging_final_llm."""
    for table in ("imaging_final", "imaging_final_llm"):
        conn.execute(f"UPDATE {table} SET seq = %s, updated_at = now() WHERE chart_id = %s AND page_id = %s",
                     (seq, chart_id, page_id))


@_dispatch
def get_imaging_final_llm_map(conn: Any, chart_id: int) -> dict[int, dict[str, Any]]:
    """page_id -> the page's imaging_final_llm row (Final (LLM))."""
    return _by_page(conn, "SELECT * FROM imaging_final_llm WHERE chart_id = %s", chart_id)


@_dispatch
def set_imaging_final_llm(conn: Any, *, chart_id: int, page_id: int, values: dict[str, Any]) -> None:
    """A page's Final (LLM) values: only the columns named in ``values`` change (llm_final writes its
    fields, llm_encounter the page type)."""
    columns = [c for c in IMAGING_FINAL_LLM_COLUMNS if c in values]
    if not columns:
        return
    params = [json.dumps(values[c], default=str) if c in _IMAGING_FINAL_LLM_JSON and values[c] is not None
              else values[c] for c in columns]
    conn.execute(
        f"UPDATE imaging_final_llm SET {', '.join(f'{c} = %s' for c in columns)}, updated_at = now() "
        "WHERE chart_id = %s AND page_id = %s",
        (*params, chart_id, page_id),
    )


@_dispatch
def upsert_imaging_final(conn: Any, *, chart_id: int, page_id: int, row: dict[str, Any]) -> None:
    """One page's Final values (``modules.imaging_final``), in the columns the table has."""
    columns = _imaging_final_columns(conn)
    values = [
        json.dumps(row[column], default=str) if column in _IMAGING_FINAL_JSON and row.get(column) is not None
        else row.get(column)
        for column in columns
    ]
    conn.execute(
        f"""
        INSERT INTO imaging_final (
            chart_id, page_id, {", ".join(columns)}
        ) VALUES (%s, %s, {", ".join(["%s"] * len(columns))})
        ON CONFLICT (page_id) DO UPDATE SET
            {", ".join(f"{c} = EXCLUDED.{c}" for c in columns)},
            updated_at = now()
        """,
        (chart_id, page_id, *values),
    )


def _by_page(conn: Any, sql: str, chart_id: int) -> dict[int, dict[str, Any]]:
    rows = conn.execute(sql, (chart_id,)).fetchall()
    return {int(row["page_id"]): dict(row) for row in rows}


@_dispatch
def get_page_classification_map(conn: Any, chart_id: int) -> dict[int, dict[str, Any]]:
    return _by_page(conn, "SELECT * FROM page_classification WHERE chart_id = %s", chart_id)


@_dispatch
def get_member_extraction_map(conn: Any, chart_id: int) -> dict[int, dict[str, Any]]:
    return _by_page(
        conn,
        "SELECT * FROM member_extraction_results WHERE chart_id = %s AND page_id IS NOT NULL",
        chart_id,
    )


@_dispatch
def get_encounter_map(conn: Any, chart_id: int) -> dict[int, dict[str, Any]]:
    return _by_page(conn, "SELECT * FROM encounter_type_results WHERE chart_id = %s", chart_id)


@_dispatch
def get_sequencing_map(conn: Any, chart_id: int) -> dict[int, dict[str, Any]]:
    return _by_page(conn, "SELECT * FROM page_sequencing_results WHERE chart_id = %s", chart_id)


@_dispatch
def get_continuity_map(conn: Any, chart_id: int) -> dict[int, dict[str, Any]]:
    return _by_page(conn, "SELECT * FROM page_continuity_results WHERE chart_id = %s", chart_id)


@_dispatch
def delete_continuity(conn: Any, chart_id: int, page_ids: Sequence[int]) -> None:
    """Drop the continuity rows of pages that no longer have one (2026-12-12: a page the duplicates
    stage, after continuity, made a duplicate joins its original's document and keeps no row)."""
    if not page_ids:
        return
    conn.execute("DELETE FROM page_continuity_results WHERE chart_id = %s AND page_id = ANY(%s)",
                 (chart_id, [int(p) for p in page_ids]))


@_dispatch
def upsert_continuity(conn: Any, *, chart_id: int, page_id: int, row: dict[str, Any]) -> None:
    """One page's document grouping (``continuity.engine.assign``), with its label as shown."""
    global _continuity_label_ready
    if not _continuity_label_ready:
        # 2026-12-05 (user): Progress Note sections (schema/migrations/2026-12-05.sql).
        _ensure_columns(conn, "page_continuity_results",
                        ("label", "pn_section", "is_note_end", "note_end_reason", "note_end_confidence",
                         "is_shared_start"),
                        ("ALTER TABLE page_continuity_results ADD COLUMN IF NOT EXISTS label VARCHAR(60)",
                         *_CONTINUITY_PN_COLUMNS))
        _continuity_label_ready = True
    conn.execute(
        """
        INSERT INTO page_continuity_results (
            chart_id, page_id, document_seq, seq, position, relation, decided_by,
            confidence_level, score, confidence, review_required, link_strength,
            start_confirmed, in_progress_note, evidence, label,
            pn_section, is_note_end, note_end_reason, note_end_confidence, is_shared_start
        ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        ON CONFLICT (page_id) DO UPDATE SET
            document_seq       = EXCLUDED.document_seq,
            seq                = EXCLUDED.seq,
            position           = EXCLUDED.position,
            relation           = EXCLUDED.relation,
            decided_by         = EXCLUDED.decided_by,
            confidence_level   = EXCLUDED.confidence_level,
            score              = EXCLUDED.score,
            confidence         = EXCLUDED.confidence,
            review_required    = EXCLUDED.review_required,
            link_strength      = EXCLUDED.link_strength,
            start_confirmed    = EXCLUDED.start_confirmed,
            in_progress_note   = EXCLUDED.in_progress_note,
            evidence           = EXCLUDED.evidence,
            label              = EXCLUDED.label,
            pn_section         = EXCLUDED.pn_section,
            is_note_end        = EXCLUDED.is_note_end,
            note_end_reason    = EXCLUDED.note_end_reason,
            note_end_confidence = EXCLUDED.note_end_confidence,
            is_shared_start    = EXCLUDED.is_shared_start,
            updated_at         = now()
        """,
        (
            chart_id,
            page_id,
            row.get("document_seq"),
            row.get("seq"),
            row.get("position"),
            row.get("relation") or None,
            row.get("decided_by"),
            row.get("confidence_level") or None,
            row.get("score"),
            row.get("confidence"),
            bool(row.get("review_required")),
            row.get("link_strength"),
            bool(row.get("start_confirmed")),
            bool(row.get("in_progress_note")),
            row.get("evidence") or None,
            (row.get("label") or "")[:60] or None,
            row.get("pn_section") or None,
            bool(row.get("is_note_end")),
            (row.get("note_end_reason") or "")[:40] or None,
            row.get("note_end_confidence"),
            bool(row.get("is_shared_start")),
        ),
    )


_continuity_label_ready = False
# A database the 2026-12-05 migration has not reached yet gets the columns on first write.
_CONTINUITY_PN_COLUMNS = (
    "ALTER TABLE page_continuity_results ADD COLUMN IF NOT EXISTS pn_section VARCHAR(12)",
    "ALTER TABLE page_continuity_results ADD COLUMN IF NOT EXISTS is_note_end BOOLEAN NOT NULL DEFAULT FALSE",
    "ALTER TABLE page_continuity_results ADD COLUMN IF NOT EXISTS note_end_reason VARCHAR(40)",
    "ALTER TABLE page_continuity_results ADD COLUMN IF NOT EXISTS note_end_confidence NUMERIC(5,4)",
    # 2026-12-09 (user): shared pages (schema/migrations/2026-12-09.sql).
    "ALTER TABLE page_continuity_results ADD COLUMN IF NOT EXISTS is_shared_start BOOLEAN NOT NULL DEFAULT FALSE",
)

# ---------------------------------------------------------------------------
# Member extraction + verification
# ---------------------------------------------------------------------------


@_dispatch
def upsert_member_extraction(
    conn: Any,
    *,
    chart_id: int,
    page_id: int,
    extracted_name: Optional[str],
    extracted_dob: Optional[str],
    extracted_member_id: Optional[str],
    detection_source_name: Optional[str],
    detection_source_dob: Optional[str],
    detection_source_member_id: Optional[str],
    ner_key_source_name: Optional[str],
    ner_key_source_dob: Optional[str],
    ner_key_source_member_id: Optional[str],
    page_status: Optional[str],
    page_verified: Optional[bool],
    confidence: Optional[float],
    provided_name: Optional[str],
    provided_dob: Optional[str],
    provided_external_member_id: Optional[str],
    matched_member_list_id: Optional[int],
    other_names: Optional[list[str]] = None,
) -> None:
    """One page's member row. ``other_names``: the people the page names who are not the
    manifest member (2026-10-27), written when the table has the column."""
    conn.execute(
        """
        INSERT INTO member_extraction_results (
            chart_id, page_id,
            extracted_name, extracted_dob, extracted_member_id,
            detection_source_name, detection_source_dob, detection_source_member_id,
            ner_key_source_name, ner_key_source_dob, ner_key_source_member_id,
            page_status, page_verified, confidence,
            provided_name, provided_dob, provided_external_member_id,
            matched_member_list_id
        ) VALUES (
            %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
            %s, %s, %s, %s, %s, %s, %s
        )
        ON CONFLICT (page_id) DO UPDATE SET
            extracted_name             = EXCLUDED.extracted_name,
            extracted_dob              = EXCLUDED.extracted_dob,
            extracted_member_id        = EXCLUDED.extracted_member_id,
            detection_source_name      = EXCLUDED.detection_source_name,
            detection_source_dob       = EXCLUDED.detection_source_dob,
            detection_source_member_id = EXCLUDED.detection_source_member_id,
            ner_key_source_name        = EXCLUDED.ner_key_source_name,
            ner_key_source_dob         = EXCLUDED.ner_key_source_dob,
            ner_key_source_member_id   = EXCLUDED.ner_key_source_member_id,
            page_status                = EXCLUDED.page_status,
            page_verified              = EXCLUDED.page_verified,
            confidence                 = EXCLUDED.confidence,
            provided_name              = EXCLUDED.provided_name,
            provided_dob               = EXCLUDED.provided_dob,
            provided_external_member_id = EXCLUDED.provided_external_member_id,
            matched_member_list_id     = EXCLUDED.matched_member_list_id,
            updated_at                 = now()
        """,
        (
            chart_id, page_id,
            extracted_name, extracted_dob, extracted_member_id,
            detection_source_name, detection_source_dob, detection_source_member_id,
            ner_key_source_name, ner_key_source_dob, ner_key_source_member_id,
            page_status, page_verified, confidence,
            provided_name, provided_dob, provided_external_member_id,
            matched_member_list_id,
        ),
    )
    if _member_other_names_column(conn):
        conn.execute(
            "UPDATE member_extraction_results SET other_names = %s::jsonb WHERE page_id = %s",
            (json.dumps(list(other_names or [])), page_id),
        )


_MEMBER_OTHER_NAMES: Optional[bool] = None


def _member_other_names_column(conn: Any) -> bool:
    """member_extraction_results.other_names exists (schema/migrations/2026-10-27.sql). Read once."""
    global _MEMBER_OTHER_NAMES
    if _MEMBER_OTHER_NAMES is None:
        _MEMBER_OTHER_NAMES = "other_names" in _table_columns(conn, "member_extraction_results")
        if not _MEMBER_OTHER_NAMES:
            logger.warning("member_extraction_results lacks other_names: run schema/migrations/2026-10-27.sql")
    return _MEMBER_OTHER_NAMES


@_dispatch
def upsert_member_summary(
    conn: Any,
    *,
    chart_id: int,
    final_status: str,
    document_decision: Optional[str],
    matched_member_list_id: Optional[int],
    matched_name: Optional[str],
    name_mode: Optional[str],
    confidence: Optional[float],
    pages_checked: int,
    pages_matched: int,
    wrong_member_pages: int,
    reject_threshold: Optional[int],
    decision_reason: Optional[str],
) -> None:
    conn.execute(
        """
        INSERT INTO member_verification_summary (
            chart_id, final_status, document_decision, matched_member_list_id,
            matched_name, name_mode, confidence, pages_checked, pages_matched,
            wrong_member_pages, reject_threshold, decision_reason
        ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        ON CONFLICT (chart_id) DO UPDATE SET
            final_status       = EXCLUDED.final_status,
            document_decision  = EXCLUDED.document_decision,
            matched_member_list_id = EXCLUDED.matched_member_list_id,
            matched_name       = EXCLUDED.matched_name,
            name_mode          = EXCLUDED.name_mode,
            confidence         = EXCLUDED.confidence,
            pages_checked      = EXCLUDED.pages_checked,
            pages_matched      = EXCLUDED.pages_matched,
            wrong_member_pages = EXCLUDED.wrong_member_pages,
            reject_threshold   = EXCLUDED.reject_threshold,
            decision_reason    = EXCLUDED.decision_reason,
            updated_at         = now()
        """,
        (
            chart_id, final_status, document_decision, matched_member_list_id,
            matched_name, name_mode, confidence, pages_checked, pages_matched,
            wrong_member_pages, reject_threshold, decision_reason,
        ),
    )


@_dispatch
def get_member_summary(conn: Any, chart_id: int) -> Optional[dict[str, Any]]:
    return conn.execute(
        "SELECT * FROM member_verification_summary WHERE chart_id = %s",
        (chart_id,),
    ).fetchone()


# ---------------------------------------------------------------------------
# manifest_member_list
# ---------------------------------------------------------------------------


TAGGED_CHART_COLUMNS = ("id", "chart_name", "source", "blob_container", "blob_path", "output_path",
                        "run_id", "batch_id", "status", "page_count")


@_dispatch
def blank_junk_truth_rows(conn: Any) -> list[tuple[Any, ...]]:
    """(chart name, page name, pass-2 blank / junk flag, reason, ground truth blank_page, junk_page)
    for every page with a Blank / Junk ground truth (2026-11-22: each blank / junk rule's measured
    accuracy, modules/blank_junk/rule_reliability.py)."""
    rows = conn.execute(
        """
        SELECT c.chart_name, p.page_name, b.blank_junk_flag, b.reason, g.blank_page, g.junk_page
          FROM blank_junk_classification b
          JOIN page_list p ON p.id = b.page_id
          JOIN chart_list c ON c.id = p.chart_id
          JOIN page_ground_truth g ON g.chart_name = c.chart_name AND g.page_number = p.page_number
         WHERE b.pass_no = 2 AND (g.blank_page IS NOT NULL OR g.junk_page IS NOT NULL)
        """
    ).fetchall()
    return [tuple(r.values()) if isinstance(r, dict) else tuple(r) for r in rows]


@_dispatch
def member_calibration_rows(conn: Any) -> list[dict[str, Any]]:
    """Every page with a ground truth row and a Final row, for the member confidence calibration
    (2026-11-23, modules/member/calibration.py): the ground truth's member name / DOB sides and
    Blank / Junk / duplicate labels, the Final member values and confidences, the member row's key
    sources, the pass-2 blank / junk flag and the chart's manifest member."""
    rows = conn.execute(
        """
        SELECT g.member_name AS gt_name, g.member_dob AS gt_dob, g.blank_page AS gt_blank_page,
               g.junk_page AS gt_junk_page, g.is_duplicate AS gt_is_duplicate,
               f.member_name AS final_name, f.member_dob AS final_dob, f.confidences,
               f.duplicate_of_page_id,
               m.ner_key_source_name AS key_source_name, m.ner_key_source_dob AS key_source_dob,
               b.blank_junk_flag,
               ml.member_name AS manifest_member_name, ml.first_name AS manifest_first_name,
               ml.middle_name AS manifest_middle_name, ml.last_name AS manifest_last_name,
               ml.member_dob AS manifest_member_dob
          FROM imaging_final f
          JOIN page_list p ON p.id = f.page_id
          JOIN chart_list c ON c.id = f.chart_id
          JOIN page_ground_truth g ON g.chart_name = c.chart_name AND g.page_number = p.page_number
          LEFT JOIN member_extraction_results m ON m.page_id = f.page_id
          LEFT JOIN blank_junk_classification b ON b.page_id = f.page_id AND b.pass_no = 2
          LEFT JOIN LATERAL (
                SELECT * FROM manifest_member_list x WHERE x.record_id = c.chart_name ORDER BY x.id DESC LIMIT 1
          ) ml ON TRUE
        """
    ).fetchall()
    return [dict(r) for r in rows]


@_dispatch
def charts_by(conn: Any, names: Optional[list[str]] = None, clusters: Optional[list[str]] = None) -> list[dict[str, Any]]:
    """Charts by name or by chart_list.chart_cluster (case-insensitive; 2026-12-09, user: rerun by
    chart names, run a whole cluster like a tag). Each row has TAGGED_CHART_COLUMNS, by chart name."""
    wanted_names = sorted({n.strip() for n in names or [] if n and n.strip()})
    wanted_clusters = sorted({c.strip().casefold() for c in clusters or [] if c and c.strip()})
    if not wanted_names and not wanted_clusters:
        return []
    rows = conn.execute(
        f"""
        SELECT {", ".join(TAGGED_CHART_COLUMNS)} FROM chart_list c
         WHERE chart_name = ANY(%s) OR lower(to_jsonb(c) ->> 'chart_cluster') = ANY(%s)
         ORDER BY chart_name
        """,
        (wanted_names, wanted_clusters),
    ).fetchall()
    return [{k: row[k] for k in TAGGED_CHART_COLUMNS} for row in rows]


@_dispatch
def charts_with_tags(conn: Any, tags: list[str], match_all: bool = False) -> list[dict[str, Any]]:
    """Charts carrying the tags (chart_list.tags, case-insensitive; 2026-11-21, user: run every
    chart of a tag, across runs and batches): any of them, or all with ``match_all``. Each row
    has TAGGED_CHART_COLUMNS, by chart name."""
    wanted = sorted({t.strip().casefold() for t in tags if t and t.strip()})
    if not wanted:
        return []
    rows = conn.execute(
        """
        SELECT id, chart_name, source, blob_container, blob_path, output_path, run_id, batch_id,
               status, page_count,
               (SELECT count(DISTINCT lower(t)) FROM jsonb_array_elements_text(
                    COALESCE(to_jsonb(c) -> 'tags', '[]'::jsonb)) AS t
                 WHERE lower(t) = ANY(%s)) AS hits
          FROM chart_list c
         ORDER BY chart_name
        """,
        (wanted,),
    ).fetchall()
    need = len(wanted) if match_all else 1
    return [{k: row[k] for k in TAGGED_CHART_COLUMNS} for row in rows if int(row["hits"] or 0) >= need]


@_dispatch
def chart_page_counts(conn: Any, chart_ids: list[int]) -> dict[str, int]:
    """chart_name -> page_count for the given chart ids, where an earlier run recorded one
    (the large-chart queue choice, 2026-11-19)."""
    if not chart_ids:
        return {}
    rows = conn.execute(
        "SELECT chart_name, page_count FROM chart_list WHERE id = ANY(%s)", (list(chart_ids),)
    ).fetchall()
    return {row["chart_name"]: int(row["page_count"]) for row in rows if row["page_count"]}


@_dispatch
def list_manifest_members(
    conn: Any,
    *,
    chart_id: Optional[int] = None,
    record_id: Optional[str] = None,
) -> list[dict[str, Any]]:
    """Manifest rows for a chart, by record_id or by chart_id.

    record_id IS the chart name, so the chart_id form is a join rather than a
    stored foreign key. One spelling of the relationship instead of two that can
    disagree, and a manifest loaded before its chart is still found either way.
    """
    if record_id:
        return list(
            conn.execute(
                "SELECT * FROM manifest_member_list WHERE record_id = %s ORDER BY id",
                (record_id,),
            ).fetchall()
        )
    if chart_id is not None:
        return list(
            conn.execute(
                """
                SELECT m.* FROM manifest_member_list m
                  JOIN chart_list c ON c.chart_name = m.record_id
                 WHERE c.id = %s
                 ORDER BY m.id
                """,
                (chart_id,),
            ).fetchall()
        )
    return []


# Result tables wiped by reset_chart_results(). pipeline_jobs is deliberately
# absent: it is the run log, and the point of a re-run is to be able to compare
# it against the previous attempt. manifest_member_list is absent too — it is
# the client's roster, not our output, and re-loading it is a separate action.
# page_list is also kept: re-ingest upserts pages in place so page ids stay
# stable; only orphan page_names (gone from the new source) are pruned.
CHART_RESULT_TABLES = (
    "member_verification_summary",
    "member_extraction_results",
    "dos_extraction_results",
    "page_classification",
    "encounter_type_results",
    "page_sequencing_results",
    "imaging_final",
    "page_continuity_results",
    "additional_page_details",
    "provider_signature_results",
    "blank_junk_classification",
    "ocr_quality_results",
    "ocr_results",
    "page_stage_status",
)


@_dispatch
def reset_chart_results(conn: Any, chart_id: int) -> dict[str, int]:
    """Clear stage outputs for a re-ingest, keeping chart_list and page_list.

    A re-ingest of the same chart name would otherwise merge into the previous
    attempt: completed page_stage_status rows make the chart look finished
    while serving stale OCR/member/DOS. Wiping results first makes a re-run
    mean what it says.

    The chart_list and page_list rows survive so chart_id / page_id stay
    stable across re-submits. Orphan page_names (absent from the new source)
    are pruned by the caller after upsert_pages. pipeline_jobs survives as
    the audit trail.
    """
    deleted: dict[str, int] = {}
    for table in CHART_RESULT_TABLES:
        result = conn.execute(
            f"DELETE FROM {table} WHERE chart_id = %s", (chart_id,)
        )
        count = getattr(result, "rowcount", 0) or 0
        if count:
            deleted[table] = count
    conn.execute(
        """
        UPDATE chart_list
           SET status = 'received', current_stage = NULL, current_pass = NULL,
               page_count = NULL, updated_at = now()
         WHERE id = %s
        """,
        (chart_id,),
    )
    return deleted


OCR_STAGE_NAMES = ("ocr_prelim", "ocr_final1", "ocr_final2")


@_dispatch
def clear_chart_outputs(
    conn: Any, chart_id: int, *, keep_ocr: bool, keep_quality: bool = False
) -> dict[str, int]:
    """Clear a chart's results before a full re-run.

    ``keep_ocr=True`` (skip_ocr) keeps ``ocr_results`` and the OCR stages'
    ``page_stage_status`` rows; everything else is rebuilt. ``keep_ocr=False``
    clears OCR too. ``keep_quality`` also keeps ``ocr_quality_results``: a
    batch clears its charts up front with it, so a skip_ocr run can still
    snapshot the old rotation when the chart starts. ``chart_list`` and
    ``page_list`` are never touched, so ``page_count`` and page ids survive.
    """
    deleted: dict[str, int] = {}
    for table in CHART_RESULT_TABLES:
        if keep_ocr and table == "ocr_results":
            continue
        if keep_quality and table == "ocr_quality_results":
            continue
        if keep_ocr and table == "page_stage_status":
            result = conn.execute(
                """
                DELETE FROM page_stage_status
                 WHERE chart_id = %s AND stage_name <> ALL(%s)
                """,
                (chart_id, list(OCR_STAGE_NAMES)),
            )
        else:
            result = conn.execute(
                f"DELETE FROM {table} WHERE chart_id = %s", (chart_id,)
            )
        count = getattr(result, "rowcount", 0) or 0
        if count:
            deleted[table] = count
    return deleted


@_dispatch
def prune_orphan_pages(
    conn: Any, chart_id: int, keep_page_names: list[str]
) -> int:
    """Delete page_list rows whose names are not in the new ingest set."""
    keep = [n for n in keep_page_names if n]
    if not keep:
        result = conn.execute(
            "DELETE FROM page_list WHERE chart_id = %s", (chart_id,)
        )
        return getattr(result, "rowcount", 0) or 0
    result = conn.execute(
        """
        DELETE FROM page_list
         WHERE chart_id = %s
           AND page_name <> ALL(%s)
        """,
        (chart_id, keep),
    )
    return getattr(result, "rowcount", 0) or 0


@_dispatch
def count_manifest_members(conn: Any, record_id: str) -> int:
    """How many manifest rows exist for this chart name.

    Replaces the old link step: there is no chart_id to write, so ingest only
    reports whether a roster is present for the chart it just registered.
    """
    row = conn.execute(
        "SELECT count(*) AS n FROM manifest_member_list WHERE record_id = %s",
        (record_id,),
    ).fetchone()
    return int(row["n"]) if row else 0


# Manifests (manifest_member_list) are loaded by db-utilities, and since 2026-12-26 also by the API's
# POST /api/charts/register (user: register a CSV of charts + members, then first-run them by name).
# Same upsert as db-utilities/dbutil/db.py (the two services share tables, not code).
_MANIFEST_VALUE = "(%s, %s, %s, %s, %s, %s::date, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"
MANIFEST_EXTRA_COLUMNS = (
    "client_id", "project_id", "project_scope", "source_name", "rr_method", "measure", "service_note",
)
_MANIFEST_UPDATE = ",\n".join(
    ["member_name = EXCLUDED.member_name"]
    + [f"{c} = COALESCE(EXCLUDED.{c}, manifest_member_list.{c})"
       for c in ("first_name", "middle_name", "last_name", "member_dob", "run_id", "batch_id",
                 "source_file", "source_path", *MANIFEST_EXTRA_COLUMNS)]
    + ["updated_at = now()"]
)


def _manifest_conflict(has_id: bool) -> str:
    if has_id:
        return "(record_id, external_member_id) WHERE external_member_id IS NOT NULL AND external_member_id <> ''"
    return ("(record_id, lower(member_name), COALESCE(member_dob, 'epoch'::date)) "
            "WHERE external_member_id IS NULL OR external_member_id = ''")


@_dispatch
def upsert_manifest_members(conn: Any, members: list[dict[str, Any]], *, batch_size: int = 100) -> dict[str, int]:
    """Bulk upsert of manifest rows, keyed (record_id, MemberID) when a MemberID is given, else
    (record_id, lower(name), DOB); the last row wins within a call. ``{inserted, updated}``."""
    inserted = updated = 0
    for has_id in (True, False):
        group: dict[tuple[Any, ...], dict[str, Any]] = {}
        for m in members:
            ext = (m.get("external_member_id") or "").strip()
            if bool(ext) != has_id:
                continue
            key = (m["record_id"], ext) if has_id else \
                (m["record_id"], (m["member_name"] or "").casefold(), m.get("member_dob") or "epoch")
            group[key] = m
        ordered = list(group.values())
        for i in range(0, len(ordered), max(1, batch_size)):
            chunk = ordered[i:i + batch_size]
            params: list[Any] = []
            for m in chunk:
                params += [m["record_id"], m["member_name"], m.get("first_name"), m.get("middle_name"),
                           m.get("last_name"), m.get("member_dob"),
                           (m.get("external_member_id") or "").strip() or None if has_id else None,
                           m.get("run_id"), m.get("batch_id"), m.get("source_file"), m.get("source_path"),
                           *((m.get(c) or None) for c in MANIFEST_EXTRA_COLUMNS)]
            rows = conn.execute(
                f"""
                INSERT INTO manifest_member_list (
                    record_id, member_name, first_name, middle_name, last_name,
                    member_dob, external_member_id, run_id, batch_id, source_file, source_path,
                    {", ".join(MANIFEST_EXTRA_COLUMNS)}
                ) VALUES {",".join([_MANIFEST_VALUE] * len(chunk))}
                ON CONFLICT {_manifest_conflict(has_id)} DO UPDATE SET
                {_MANIFEST_UPDATE}
                RETURNING (xmax = 0) AS inserted
                """,
                params,
            ).fetchall()
            for row in rows:
                if row["inserted"]:
                    inserted += 1
                else:
                    updated += 1
    return {"inserted": inserted, "updated": updated}


# ---------------------------------------------------------------------------
# Jobs, usage and batch lookups (2026-11-07: moved here from the API, usage.py and
# batch_intake.py, so no SQL lives outside common.db)
# ---------------------------------------------------------------------------


@_dispatch
def get_job(conn: Any, job_id: int) -> Optional[dict[str, Any]]:
    """One pipeline_jobs row by id (a queued run's run_id), or None."""
    return conn.execute("SELECT * FROM pipeline_jobs WHERE id = %s", (int(job_id),)).fetchone()


@_dispatch
def list_jobs(conn: Any, *, chart_id: Optional[int] = None, limit: int = 50) -> list[dict[str, Any]]:
    """Recent pipeline_jobs rows, newest first: one chart's, or the whole service's."""
    if chart_id is not None:
        return list(conn.execute(
            "SELECT * FROM pipeline_jobs WHERE chart_id = %s ORDER BY id DESC LIMIT %s",
            (chart_id, limit),
        ).fetchall())
    return list(conn.execute("SELECT * FROM pipeline_jobs ORDER BY id DESC LIMIT %s", (limit,)).fetchall())


@_dispatch
def insert_run_usage(conn: Any, row: dict[str, Any], columns: Sequence[str],
                     page_columns: Sequence[str] = ()) -> None:
    """One run_usage row and its page_usage rows (``row["page_usage"]``, 2026-12-06), as
    apps/worker/usage.py builds them. JSON columns arrive as dicts / lists."""
    values = [json.dumps(row[c]) if c in ("stage_seconds", "llm_usage") else row[c] for c in columns]
    found = conn.execute(
        f"INSERT INTO run_usage ({', '.join(columns)}) VALUES ({', '.join(['%s'] * len(columns))}) RETURNING id",
        values,
    ).fetchone()
    pages = row.get("page_usage") or []
    if not page_columns or not pages or not found:
        return
    run_usage_id = found["id"] if isinstance(found, dict) else found[0]
    names = ("run_usage_id", *page_columns)
    with conn.cursor() as cur:
        cur.executemany(
            f"INSERT INTO page_usage ({', '.join(names)}) VALUES ({', '.join(['%s'] * len(names))})",
            [[run_usage_id, *(json.dumps(p[c]) if c == "llm_cases" else p[c] for c in page_columns)] for p in pages],
        )


@_dispatch
def upsert_chart_llm_cost(conn: Any, row: dict[str, Any]) -> None:
    """chart_llm_cost (2026-12-20, user): the chart's last run, its LLM cost by type and total, one row per chart."""
    row = dict(row)
    partial = bool(row.pop("partial", False))
    names = list(row)

    def assign(n: str) -> str:
        # 2026-12-20 (user: "doublecheck if llm_usage is correct and not undercounting"): a partial run (only /
        # run_through) asked only some types; a type it did not ask keeps the chart's earlier cost, and the
        # totals are summed again -- a full run replaces the row.
        if partial and n.endswith("_cost") and n not in ("llm_cost", "docintel_cost", "total_cost"):
            return f"{n} = CASE WHEN EXCLUDED.{n} > 0 THEN EXCLUDED.{n} ELSE chart_llm_cost.{n} END"
        if partial and n == "llm_calls":
            return "llm_calls = chart_llm_cost.llm_calls + EXCLUDED.llm_calls"
        if partial and n in ("pages", "docintel_cost") :
            return f"{n} = GREATEST(chart_llm_cost.{n}, EXCLUDED.{n})"
        return f"{n} = EXCLUDED.{n}"

    sets = [assign(n) for n in names if n != "chart_id" and n not in ("llm_cost", "total_cost")]
    types = [n for n in names if n.endswith("_cost") and n not in ("llm_cost", "docintel_cost", "total_cost")]
    if partial and types:
        summed = " + ".join(f"(CASE WHEN EXCLUDED.{n} > 0 THEN EXCLUDED.{n} ELSE chart_llm_cost.{n} END)" for n in types)
        sets.append(f"llm_cost = {summed}")
        docintel = "GREATEST(chart_llm_cost.docintel_cost, EXCLUDED.docintel_cost)"
        sets.append(f"total_cost = {summed} + {docintel}")
    else:
        sets += [f"{n} = EXCLUDED.{n}" for n in ("llm_cost", "total_cost") if n in names]
    conn.execute(
        f"INSERT INTO chart_llm_cost ({', '.join(names)}) VALUES ({', '.join(['%s'] * len(names))}) "
        f"ON CONFLICT (chart_id) DO UPDATE SET " + ", ".join(sets),
        [row[n] for n in names],
    )


@_dispatch
def list_chart_llm_cost(conn: Any, limit: int = 500) -> list[dict[str, Any]]:
    """chart_llm_cost, the latest runs first."""
    cur = conn.execute("SELECT * FROM chart_llm_cost ORDER BY last_run_completed_at DESC NULLS LAST LIMIT %s",
                       (int(limit),))
    names = [d[0] for d in cur.description]
    return [r if isinstance(r, dict) else dict(zip(names, r)) for r in cur.fetchall()]


@_dispatch
def list_run_usage_daily(conn: Any, days: int = 14) -> list[dict[str, Any]]:
    """The last ``days`` days of v_run_usage_daily, newest first."""
    cur = conn.execute(
        "SELECT * FROM v_run_usage_daily WHERE day >= current_date - %s ORDER BY day DESC", (int(days),)
    )
    names = [d[0] for d in cur.description]
    return [r if isinstance(r, dict) else dict(zip(names, r)) for r in cur.fetchall()]


@_dispatch
def list_finished_chart_names(
    conn: Any, names: Sequence[str], statuses: Sequence[str], since: Optional[Any] = None
) -> set[str]:
    """Of ``names``, those whose chart status is in ``statuses`` (updated on or after ``since``)."""
    rows = conn.execute(
        "SELECT chart_name FROM chart_list "
        "WHERE chart_name = ANY(%s) AND status = ANY(%s) "
        "AND (%s::date IS NULL OR updated_at >= %s::date)",
        (list(names), sorted(statuses), since, since),
    ).fetchall()
    return {str(r["chart_name"]) for r in rows}



# ---------------------------------------------------------------------------
# Helpers shared by Postgres + MemoryStore (CSV rebuild / stage queries)
# ---------------------------------------------------------------------------


def list_blank_junk_for_csv(conn: Any, chart_id: int) -> list[dict[str, Any]]:
    """Rows for the junk CSV rewrite."""
    if _mem(conn):
        return conn.list_blank_junk_for_csv(chart_id)
    return list(
        conn.execute(
            """
            SELECT c.chart_name, p.page_name, p.page_number,
                   b.blank_junk_flag, b.junk_subtype, b.confidence, b.reason,
                   b.ocr_source, b.pass_no, b.is_final,
                   orig.page_name AS duplicate_of_page
              FROM blank_junk_classification b
              JOIN page_list p  ON p.id = b.page_id
              JOIN chart_list c ON c.id = b.chart_id
              LEFT JOIN page_list orig ON orig.id = b.duplicate_of_page_id
             WHERE b.chart_id = %s
             ORDER BY p.page_number NULLS LAST, p.page_name, b.pass_no
            """,
            (chart_id,),
        ).fetchall()
    )


def list_quality_for_csv(conn: Any, chart_id: int) -> list[dict[str, Any]]:
    """Joined quality + page rows for rotation/hw/quality CSV rebuild."""
    if _mem(conn):
        return conn.list_quality_for_csv(chart_id)
    return list(
        conn.execute(
            """
            SELECT p.page_name, p.page_number, q.printed_or_handwritten,
                   q.orientation_angle, q.tilt_angle, q.mirrored,
                   q.rotation_applied, q.hw_confidence, q.hw_method,
                   q.quality_tag, q.quality_score, q.input_dpi,
                   q.document_type, q.handwritten_probability, q.is_visible,
                   q.handwritten_area_pct, q.review_required,
                   q.quality_detail -> 'confidences' AS confidences
              FROM ocr_quality_results q
              JOIN page_list p ON p.id = q.page_id
             WHERE q.chart_id = %s
             ORDER BY p.page_number NULLS LAST, p.page_name
            """,
            (chart_id,),
        ).fetchall()
    )


def get_dos_map(conn: Any, chart_id: int) -> dict[int, dict[str, Any]]:
    """DOS extraction rows keyed by page_id."""
    if _mem(conn):
        return conn.get_dos_map(chart_id)
    rows = conn.execute(
        """
        -- Every column: the llm_* ones (Extracted (LLM assist), 2026-12-05) when the table has them.
        SELECT *
          FROM dos_extraction_results
         WHERE chart_id = %s
        """,
        (chart_id,),
    ).fetchall()
    return {int(row["page_id"]): dict(row) for row in rows}


def has_ocr_results(conn: Any, chart_id: int) -> bool:
    """True when ocr_results has at least one non-empty row for this chart."""
    if _mem(conn):
        return conn.has_ocr_results(chart_id)
    row = conn.execute(
        """
        SELECT 1 AS ok
          FROM ocr_results
         WHERE chart_id = %s
           AND COALESCE(char_count, 0) > 0
         LIMIT 1
        """,
        (chart_id,),
    ).fetchone()
    return bool(row)
