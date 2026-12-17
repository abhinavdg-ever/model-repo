"""Which table "Final" reads, per request (2026-12-12, user: "Extracted do the tables. Final ->
imaging_final, Final_LLM -> imaging_final_llm"; "Now the Final will show the Final_LLM in client view").

* ``final``: imaging_final (rules only). The admin's Page Details Final and the Accuracy page's Final.
* ``final_llm``: imaging_final_llm (Final with the LLM's answers). The Accuracy page's Final (LLM).
* ``client``: Final with the LLM's DOS, Blank / Junk, page type and codability (2026-12-16, user; page type and
  codability since 2026-12-17; ``_client_column``). The
  Accuracy page's Client, and the client's copy (CLIENT_VIEW=true) always.

The browser sends ``X-Final: final | final_llm | client``; with no header the client's copy reads client and
any other deployment final. ``sql()`` points a statement's ``imaging_final f`` join (and the
v_accuracy_page view) at imaging_final_llm, so every Final reader serves both. A database without
imaging_final_llm (before migrations/2026-12-12.sql) keeps reading imaging_final.
"""
from __future__ import annotations

import contextvars
import re
import threading
from typing import Any, Optional

HEADER = "x-final"
MODES = ("final", "final_llm", "client")
_MODE: contextvars.ContextVar[Optional[str]] = contextvars.ContextVar("final_source", default=None)
_TABLE_READY: dict[str, str] = {}
_LOCK = threading.Lock()


def use(mode: Optional[str]) -> contextvars.Token:
    return _MODE.set(mode if mode in MODES else None)


def reset(token: contextvars.Token) -> None:
    _MODE.reset(token)


def mode() -> str:
    chosen = _MODE.get()
    if chosen:
        return chosen
    from app.core.config import get_settings

    # 2026-12-16 (user: "client ui will see the client ui"): the client's copy reads Client.
    return "client" if get_settings().client_view else "final"


def llm() -> bool:
    """Final (LLM) or Client: both read imaging_final_llm."""
    return mode() in ("final_llm", "client")


def client() -> bool:
    """2026-12-16 (user: "one more Client in the toggle"): Final with the LLM's DOS, Blank / Junk, page type and codability."""
    return mode() == "client"


def table_ready(cur: Any, key: str = "") -> str:
    """What Final (LLM) reads (checked once per database): the source below, or "" when
    imaging_final_llm does not exist (before migrations/2026-12-12.sql) -- then Final stays imaging_final.
    Final (LLM) and Client have their own sources, kept apart."""
    key = f"{key}|client" if client() else key
    with _LOCK:
        if key in _TABLE_READY:
            return _TABLE_READY[key]
    try:
        source = _source(cur, client=client())
    except Exception:  # noqa: BLE001 - an unreadable catalog reads as "not there"
        source = ""
    with _LOCK:
        _TABLE_READY[key] = source
    return source


def prepare(database_url: str, db_schema: Optional[str]) -> str:
    """table_ready on a pooled connection (the repository's callers have no cursor of their own)."""
    key = f"{database_url}|{db_schema or ''}"
    cached = f"{key}|client" if client() else key  # table_ready's own key
    with _LOCK:
        if cached in _TABLE_READY:
            return _TABLE_READY[cached]
    from app.services import db

    with db.connection(database_url, db_schema) as conn, conn.cursor() as cur:
        return table_ready(cur, key)


def _source(cur: Any, client: bool = False) -> str:
    """2026-12-13 (user: Final (LLM) differed on charts not re-run): Final (LLM) is a page's
    imaging_final_llm row, else its imaging_final row -- a chart last run before imaging_final_llm
    existed has no row there, and read as Final with nothing in it. One derived table with
    imaging_final's columns (by name, from the catalog; a column imaging_final_llm lacks is NULL)."""
    cur.execute("SELECT to_regclass('imaging_final_llm') IS NOT NULL")
    if not bool((cur.fetchone() or [False])[0]):
        return ""
    cur.execute(
        """
        SELECT a.attname, format_type(a.atttypid, a.atttypmod),
               EXISTS (SELECT 1 FROM pg_attribute b
                        WHERE b.attrelid = to_regclass('imaging_final_llm') AND b.attname = a.attname
                          AND b.attnum > 0 AND NOT b.attisdropped)
          FROM pg_attribute a
         WHERE a.attrelid = to_regclass('imaging_final') AND a.attnum > 0 AND NOT a.attisdropped
         ORDER BY a.attnum
        """
    )
    columns = cur.fetchall()
    if not columns:
        return ""
    final = ", ".join(f'x."{name}"' for name, _kind, _has in columns)
    if client:
        # 2026-12-16 (user: "one more Client in the toggle which does this"): Client takes the LLM's DOS and Blank /
        # Junk (and, on a page the LLM junked or unjunked, the values that go with that verdict) and their
        # confidences; every other value and confidence is Final's.
        mixed = ", ".join(_client_column(name, has) for name, _kind, has in columns)
        return (f"(SELECT {mixed} FROM imaging_final_llm l JOIN imaging_final x ON x.page_id = l.page_id WHERE __L__ "
                f"UNION ALL SELECT {final} FROM imaging_final x "
                "WHERE __X__ AND NOT EXISTS (SELECT 1 FROM imaging_final_llm y WHERE y.page_id = x.page_id))")
    llm = ", ".join(f'l."{name}"' if has else f'NULL::{kind} AS "{name}"' for name, kind, has in columns)
    # __L__ / __X__: each branch's page filter, filled in by sql() (_page_source).
    return (f"(SELECT {llm} FROM imaging_final_llm l WHERE __L__ UNION ALL SELECT {final} FROM imaging_final x "
            "WHERE __X__ AND NOT EXISTS (SELECT 1 FROM imaging_final_llm y WHERE y.page_id = x.page_id))")


# Client (2026-12-16, user): these from Final (LLM) -- page type and codability too since 2026-12-17 (user: "In client
# view - cut over to LLM for Page Classification and Codability") ...
CLIENT_LLM_COLUMNS = ("blank_junk_flag", "dos_from", "dos_to", "dos_source",
                      "page_type", "page_subtype", "codability", "classification_category")
# ... these too on a page whose Blank / Junk the LLM changed (Final (LLM) clears or carries them with the verdict) ...
CLIENT_WITH_VERDICT = ("encounter_type", "specialty")
# ... and these keys of ``confidences``; every other value is Final's.
CLIENT_LLM_CONFIDENCES = ("blank_junk", "dos", "page_type", "codability")


def _client_column(name: str, has: bool) -> str:
    if not has:
        return f'x."{name}"'
    if name in CLIENT_LLM_COLUMNS:
        return f'l."{name}"'
    if name in CLIENT_WITH_VERDICT:
        return (f'CASE WHEN l.blank_junk_flag IS DISTINCT FROM x.blank_junk_flag THEN l."{name}" ELSE x."{name}" END '
                f'AS "{name}"')
    if name == "confidences":
        keys = ", ".join(f"'{k}', l.confidences -> '{k}'" for k in CLIENT_LLM_CONFIDENCES)
        return f'COALESCE(x.confidences, \'{{}}\'::jsonb) || jsonb_strip_nulls(jsonb_build_object({keys})) AS "confidences"'
    return f'x."{name}"'


def _page_source(source: str, page: Optional[str]) -> str:
    """The source for one page (``page``: the outer page id, e.g. ``pl.id``), else for every page.
    2026-12-13 (user: Final (LLM) Accuracy slow, Final fine): a UNION with a filtered branch is not
    flattened, so Postgres built Final (LLM) for every page of the database before the join; read
    per page (LATERAL) it is two index lookups on page_id."""
    return (source.replace("__L__", f"l.page_id = {page}" if page else "TRUE")
                  .replace("__X__", f"x.page_id = {page}" if page else "TRUE"))


_JOIN = re.compile(r"\bimaging_final (f|fx)\b")
# A join on the page: ``JOIN imaging_final f ON f.page_id = pl.id`` -> LATERAL on that page.
_PAGE_JOIN = re.compile(r"\bJOIN imaging_final (f|fx) ON \1\.page_id = (\w+\.id)\b")


def _swap(text: str, source: str) -> str:
    if "__L__" not in source:
        return _JOIN.sub(lambda m: f"{source} {m.group(1)}", text)
    text = _PAGE_JOIN.sub(
        lambda m: f"JOIN LATERAL {_page_source(source, m.group(2))} {m.group(1)} ON {m.group(1)}.page_id = {m.group(2)}",
        text)
    return _JOIN.sub(lambda m: f"{_page_source(source, None)} {m.group(1)}", text)


def sql(statement: str, *, ready: Any = True, view: Optional[str] = None) -> str:
    """``statement`` for this request: its ``imaging_final f`` read from imaging_final_llm when the
    request wants Final (LLM) and the table is there. ``view``: the v_accuracy_page body (CREATE ...
    AS SELECT ...) to inline in place of ``FROM v_accuracy_page`` for the same switch."""
    if not (llm() and ready):
        return statement
    # ``ready``: table_ready's source (Final (LLM), else Final per page); True = the table alone.
    source = ready if isinstance(ready, str) else "imaging_final_llm"
    out = _swap(statement, source)
    if view:
        body = view.split(" AS\n", 1)[1] if " AS\n" in view else view
        body = _swap(body, source)
        # 2026-12-13 (user: Final (LLM) accuracy 502): the view's LIKE '%...' patterns go into a
        # statement run with parameters, where psycopg reads every % as a placeholder.
        body = body.replace("%", "%%")
        out = out.replace("FROM v_accuracy_page", f"FROM ({body}) v_accuracy_page")
    return out


def cosmos_field() -> str:
    """The page doc field Final reads on Cosmos."""
    return "imaging_final_llm" if llm() else "imaging_final"
