"""Archived chart tags (2026-12-16, user: "within users can the admin get option to archive. wherein he/she can hide
certain tags"; "Hide charts, admins can show").

An admin archives a tag on the Users page. Every chart carrying an archived tag is then left out of the chart list,
Accuracy and the Playground tag list (``filter_sort_page`` drops it), for everyone -- unless the request is an
admin's with Show archived on (``X-Show-Archived: 1``, read by ``app.main``). Nothing is deleted; un-archiving
brings the charts back. Postgres: table archived_tag; Cosmos: the metrics container, partition "archived_tags".
"""
from __future__ import annotations

import contextvars
import logging
import threading
import time
from typing import Any, Iterable, Optional

logger = logging.getLogger(__name__)

HEADER = "x-show-archived"
PERIOD = "archived_tags"  # the Cosmos partition
TTL_SEC = 30.0

_SHOW: contextvars.ContextVar[bool] = contextvars.ContextVar("show_archived", default=False)
_lock = threading.Lock()
_cache: dict[tuple[str, str], tuple[float, frozenset[str]]] = {}


def use(show: bool) -> contextvars.Token:
    return _SHOW.set(bool(show))


def reset(token: contextvars.Token) -> None:
    _SHOW.reset(token)


def showing() -> bool:
    """This request shows archived charts (an admin with Show archived on)."""
    return _SHOW.get()


def _key(tag: str) -> str:
    return " ".join(str(tag or "").split()).casefold()


def archived(database_url: Optional[str], db_schema: str = "public", fresh: bool = False) -> frozenset[str]:
    """The archived tags, case-folded; reused for TTL_SEC. Empty when the table is missing or unreadable."""
    from app.services import backend

    on_cosmos = backend.reads_cosmos()
    key = ("cosmos", "") if on_cosmos else (str(database_url or ""), db_schema)
    now = time.monotonic()
    with _lock:
        hit = _cache.get(key)
        if hit and not fresh and now - hit[0] < TTL_SEC:
            return hit[1]
    try:
        tags = frozenset(_key(t) for t in list_archived(database_url, db_schema))
    except Exception as exc:  # noqa: BLE001 - no archive list hides nothing, never an error
        logger.info("archived tags not read: %s", exc)
        tags = frozenset()
    with _lock:
        _cache[key] = (now, tags)
    return tags


def list_archived(database_url: Optional[str], db_schema: str = "public") -> list[str]:
    """The archived tags as written, A-Z."""
    from app.services import backend

    if backend.reads_cosmos():
        rows = backend.cosmos().archived_tag_rows()
    else:
        if not database_url:
            return []
        from app.services.db import connection

        with connection(database_url, db_schema) as conn, conn.cursor() as cur:
            cur.execute("SELECT to_regclass('archived_tag') IS NOT NULL")
            if not cur.fetchone()[0]:
                return []
            cur.execute("SELECT tag FROM archived_tag")
            rows = [r[0] for r in cur.fetchall()]
    return sorted({str(t) for t in rows if t}, key=str.casefold)


def set_archived(database_url: Optional[str], db_schema: str, tag: str, archive: bool,
                 user_id: Optional[int]) -> list[str]:
    """Archive (or bring back) one tag; returns the archived tags now."""
    from app.services import backend
    from app.services.chart_tags import clean_tags

    cleaned = clean_tags([tag])
    if not cleaned:
        raise ValueError("a tag is needed")
    name = cleaned[0]

    def to_cosmos(store: Any) -> None:
        store.save_archived_tag(name, archive, user_id)

    if backend.reads_cosmos():
        to_cosmos(backend.cosmos())
    else:
        from app.services.db import connection

        with connection(database_url, db_schema) as conn, conn.cursor() as cur:
            if archive:
                cur.execute("""INSERT INTO archived_tag (tag, user_id) VALUES (%s, %s)
                               ON CONFLICT (tag) DO UPDATE SET user_id = EXCLUDED.user_id, updated_at = now()""",
                            (name, user_id))
            else:
                cur.execute("DELETE FROM archived_tag WHERE lower(tag) = lower(%s)", (name,))
        backend.mirror("archived tag", to_cosmos)
    archived(database_url, db_schema, fresh=True)
    _clear_reports()
    return list_archived(database_url, db_schema)


def _clear_reports() -> None:
    try:
        from app.services.accuracy_cache import clear_report_cache

        clear_report_cache()
    except Exception:  # noqa: BLE001 - the report refreshes within its minute anyway
        pass


def hides(tags: Iterable[str], archived_tags: frozenset[str]) -> bool:
    """A chart with any archived tag is hidden."""
    return bool(archived_tags) and any(_key(t) in archived_tags for t in tags or ())
