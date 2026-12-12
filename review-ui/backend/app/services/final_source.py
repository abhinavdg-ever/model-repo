"""Which table "Final" reads, per request (2026-12-12, user: "Extracted do the tables. Final ->
imaging_final, Final_LLM -> imaging_final_llm"; "Now the Final will show the Final_LLM in client view").

* ``final``: imaging_final (rules only). The admin's Page Details Final and the Accuracy page's Final.
* ``final_llm``: imaging_final_llm (Final with the LLM's answers). The client's copy (CLIENT_VIEW=true)
  always; the Accuracy page's Final (LLM).

The browser sends ``X-Final: final | final_llm``; with no header the client's copy reads final_llm and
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
MODES = ("final", "final_llm")
_MODE: contextvars.ContextVar[Optional[str]] = contextvars.ContextVar("final_source", default=None)
_TABLE_READY: dict[str, bool] = {}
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

    return "final_llm" if get_settings().client_view else "final"


def llm() -> bool:
    return mode() == "final_llm"


def table_ready(cur: Any, key: str = "") -> bool:
    """imaging_final_llm exists (checked once per database)."""
    with _LOCK:
        if key in _TABLE_READY:
            return _TABLE_READY[key]
    try:
        cur.execute("SELECT to_regclass('imaging_final_llm') IS NOT NULL")
        ready = bool(cur.fetchone()[0])
    except Exception:  # noqa: BLE001 - an unreadable catalog reads as "not there"
        ready = False
    with _LOCK:
        _TABLE_READY[key] = ready
    return ready


_JOIN = re.compile(r"\bimaging_final (f|fx)\b")


def sql(statement: str, *, ready: bool = True, view: Optional[str] = None) -> str:
    """``statement`` for this request: its ``imaging_final f`` read from imaging_final_llm when the
    request wants Final (LLM) and the table is there. ``view``: the v_accuracy_page body (CREATE ...
    AS SELECT ...) to inline in place of ``FROM v_accuracy_page`` for the same switch."""
    if not (llm() and ready):
        return statement
    out = _JOIN.sub(lambda m: f"imaging_final_llm {m.group(1)}", statement)
    if view:
        body = view.split(" AS\n", 1)[1] if " AS\n" in view else view
        body = _JOIN.sub(lambda m: f"imaging_final_llm {m.group(1)}", body)
        # 2026-12-13 (user: Final (LLM) accuracy 502): the view's LIKE '%...' patterns go into a
        # statement run with parameters, where psycopg reads every % as a placeholder.
        body = body.replace("%", "%%")
        out = out.replace("FROM v_accuracy_page", f"FROM ({body}) v_accuracy_page")
    return out


def cosmos_field() -> str:
    """The page doc field Final reads on Cosmos."""
    return "imaging_final_llm" if llm() else "imaging_final"
