"""Extracted: retired switch (2026-12-12, user): ``llm()`` is always False, so every reader below
returns the stage tables' own values. Was: LLM (default) or No LLM, per request (2026-12-05, user).

The pipeline writes Extracted, Extracted (LLM assist) (the ``llm_*`` columns of
dos_extraction_results / member_extraction_results) and Final. review-ui shows Extracted (LLM
assist) as "Extracted"; a browser that picked "No LLM" sends ``X-Extracted: raw`` and sees the raw
Extracted DOS, member name and DOB. ``app.main.ExtractedSwitch`` sets the mode for the request.

SQL readers mark the LLM choice with ``/*LLM*/TRUE``; ``sql()`` turns it to FALSE for a raw request,
so one statement serves both.
"""
from __future__ import annotations

import contextvars
from typing import Any, Optional

HEADER = "x-extracted"
MODES = ("llm", "raw")
MARK = "/*LLM*/TRUE"
_MODE: contextvars.ContextVar[str] = contextvars.ContextVar("extracted_mode", default="llm")


def use(mode: Optional[str]) -> contextvars.Token:
    return _MODE.set(mode if mode in MODES else "llm")


def reset(token: contextvars.Token) -> None:
    _MODE.reset(token)


def mode() -> str:
    return _MODE.get()


def llm() -> bool:
    """Always False since 2026-12-12 (user: "older _llm columns in extraction can stay but not power
    the UI"): Extracted is the stage tables' own value on every request; the LLM's answers show only
    in Final (LLM), imaging_final_llm. The header is still accepted and ignored."""
    return False


def sql(statement: str) -> str:
    return statement if llm() else statement.replace(MARK, "/*LLM*/FALSE")


def name(alias: str = "m") -> str:
    return (f"(CASE WHEN {MARK} AND to_jsonb({alias}) ->> 'llm_method' IS NOT NULL "
            f"THEN to_jsonb({alias}) ->> 'llm_name' ELSE {alias}.extracted_name END)")


def dob(alias: str = "m") -> str:
    return (f"(CASE WHEN {MARK} AND to_jsonb({alias}) ->> 'llm_method' IS NOT NULL "
            f"THEN (to_jsonb({alias}) ->> 'llm_dob')::date ELSE {alias}.extracted_dob END)")


def dos(side: str, alias: str = "d") -> str:
    """``side``: from | to."""
    return (f"(CASE WHEN {MARK} AND to_jsonb({alias}) ->> 'llm_method' IS NOT NULL "
            f"THEN (to_jsonb({alias}) ->> 'llm_dos_{side}')::date ELSE {alias}.date_of_service_{side} END)")


def blank_junk(column: str, alias: str = "b") -> str:
    """Blank / junk (2026-12-08, user: raw / llm / final): the LLM's verdict where it answered
    (``llm_<column>``), else the blank / junk stage's. ``column``: blank_junk_flag | junk_subtype |
    confidence."""
    cast = "::numeric" if column == "confidence" else ""
    return (f"(CASE WHEN {MARK} AND to_jsonb({alias}) ->> 'llm_method' = 'llm' "
            f"THEN (to_jsonb({alias}) ->> 'llm_{column}'){cast} ELSE {alias}.{column} END)")


def blank_junk_row(row: dict[str, Any], column: str) -> Any:
    """A Cosmos / in-memory row's value for this request where the LLM answers write ``llm_<column>``
    with ``llm_method`` 'llm' (blank / junk, page classification)."""
    if llm() and row.get("llm_method") == "llm":
        return row.get(f"llm_{column}")
    return row.get(column)


def confidence(alias: str, column: str = "confidence") -> str:
    return (f"(CASE WHEN {MARK} AND to_jsonb({alias}) ->> 'llm_method' = 'llm' "
            f"THEN (to_jsonb({alias}) ->> 'llm_confidence')::numeric ELSE {alias}.{column} END)")


def row_value(row: dict[str, Any], llm_key: str, raw_key: str) -> Any:
    """A Cosmos / in-memory row's Extracted value for this request."""
    if llm() and row.get("llm_method") is not None:
        return row.get(llm_key)
    return row.get(raw_key)


def row_confidence(row: dict[str, Any]) -> Any:
    # "non_codable" (2026-12-09): a Non-Codable page's provider signature is No at the page type's confidence.
    # "not_found" (2026-12-09): the LLM removed a wrong DOS (no date of service on the page).
    # "rejected" (2026-12-09): a rejected DOS answer is Not Found at its own confidence.
    if llm() and row.get("llm_method") in ("llm", "non_codable", "not_found", "rejected"):
        return row.get("llm_confidence")
    return row.get("confidence")
