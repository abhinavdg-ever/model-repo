"""Monitoring: what each chart run took and cost (2026-11-07, user), per page since 2026-12-06.

One ``run_usage`` row per chart run, written when the run ends (``run_stats.record`` calls
:func:`write`), and one ``page_usage`` row per page that cost something in that run:

* time: the run's seconds and each stage's (``stage_seconds``), pages, whether OCR ran;
* Azure Document Intelligence: the pages Azure analysed in this run (``ocr_final2`` returns their
  ids; a routed page Azure did not read, or a ``skip_ocr`` run, is not billed) and their cost;
* LLM: every call's tokens (input, cached input, output, reasoning) and cost, from
  :func:`add_llm_call`, with the page, the modules it answered and the case codes that sent it.

The run's Doc Intel and LLM totals are the sum of its pages (plus any LLM call made for no
page). Prices come from ``resources/canon/price_canon.json``, the one price source, and are
stored with the rows, so a later price change never rewrites history.

Read it back with ``python cli.py usage`` or the views ``v_run_usage_daily`` /
``v_run_usage_hourly``. Writing never fails a run. A database without the tables
(``schema/migrate.sql`` not run yet) is logged once and skipped; run_stats.jsonl still has
the run.
"""
from __future__ import annotations

import logging
import threading
from collections import defaultdict
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, Iterable, Optional

from modules.canon_store import CANON_DIR, CanonFile

logger = logging.getLogger(__name__)

# The modules an LLM call can answer; each has its own llm_<module>_used flag on page_usage.
LLM_MODULES = ("rotation", "readability", "blank_junk", "dos", "member", "provider")
DEFAULT_PRICES: dict[str, Any] = {"currency": "USD", "docintel_per_1000_pages": 0.60, "llm_per_1000_tokens": {}}

_CANON: CanonFile[dict[str, Any]] = CanonFile(CANON_DIR / "price_canon.json")
_LOCK = threading.Lock()
_CALLS: dict[int, list[dict[str, Any]]] = defaultdict(list)
_WARNED: set[str] = set()


def _warn_once(key: str, message: str, *args: Any) -> None:
    if key not in _WARNED:
        _WARNED.add(key)
        logger.warning(message, *args)


def prices() -> dict[str, Any]:
    try:
        found = _CANON.get()
    except FileNotFoundError:
        found = {}
    return {**DEFAULT_PRICES, **{k: v for k, v in (found or {}).items() if k in DEFAULT_PRICES}}


def currency() -> str:
    return str(prices().get("currency") or "USD").strip().upper()[:3] or "USD"


def _decimal(value: Any) -> Optional[Decimal]:
    if value is None or value == "":
        return None
    try:
        return Decimal(str(value))
    except Exception:  # noqa: BLE001
        return None


def docintel_price_per_1000() -> Optional[Decimal]:
    return _decimal(prices().get("docintel_per_1000_pages"))


def llm_prices(deployment: str) -> Optional[dict[str, Decimal]]:
    """{"input", "cached_input", "output"} per 1,000 tokens for a deployment; None when not in
    the canon (its tokens are recorded at cost 0, logged once)."""
    table = {str(k).lower(): v for k, v in (prices().get("llm_per_1000_tokens") or {}).items()}
    found = table.get((deployment or "").strip().lower())
    if not isinstance(found, dict):
        return None
    price_in, price_out = _decimal(found.get("input")), _decimal(found.get("output"))
    if price_in is None or price_out is None:
        return None
    cached = _decimal(found.get("cached_input"))
    return {"input": price_in, "cached_input": price_in if cached is None else cached, "output": price_out}


def llm_cost(tokens: dict[str, int], deployment: str) -> Decimal:
    """One call's cost: fresh input + cached input + output (reasoning is part of output)."""
    price = llm_prices(deployment)
    if price is None:
        _warn_once(f"llm:{deployment}", "no price for LLM deployment %r in price_canon.json: its tokens "
                   "are recorded with cost 0", deployment)
        return Decimal(0)
    cached = int(tokens.get("cached_in") or 0)
    fresh = max(0, int(tokens.get("in") or 0) - cached)
    return (Decimal(fresh) * price["input"] + Decimal(cached) * price["cached_input"]
            + Decimal(int(tokens.get("out") or 0)) * price["output"]) / 1000


def _money(value: Decimal, places: str = "0.0001") -> Decimal:
    return value.quantize(Decimal(places), rounding=ROUND_HALF_UP)


def add_llm_call(chart_id: Optional[int], deployment: str, tokens: dict[str, int], *,
                 page_id: Optional[int] = None, modules: Iterable[str] = (),
                 cases: Iterable[str] = (), outcome: str = "ok") -> None:
    """Count one LLM call against the chart's current run. ``tokens`` is
    ``common.llm_usage.tokens_of(usage)``: {in, cached_in, out, reasoning}. ``modules``: what the
    call answered (LLM_MODULES); ``cases``: the case codes that sent the page (D1, M2 ...).
    Safe from any thread."""
    if chart_id is None:
        return
    call = {"deployment": deployment or "default", "page_id": page_id, "outcome": outcome or "ok",
            "modules": [m for m in modules if m in LLM_MODULES],
            # 2026-12-20 (user): every type the call answered, for chart_llm_cost.
            "types": [str(m) for m in modules if m],
            "cases": [str(c).split()[0] for c in cases if str(c).strip()],
            **{k: int((tokens or {}).get(k) or 0) for k in ("in", "cached_in", "out", "reasoning")}}
    with _LOCK:
        _CALLS[int(chart_id)].append(call)


def take_llm(chart_id: Optional[int]) -> list[dict[str, Any]]:
    """The chart's LLM calls since its last run ended, and reset them."""
    if chart_id is None:
        return []
    with _LOCK:
        return _CALLS.pop(int(chart_id), [])


def docintel_page_ids(results: dict[str, Any]) -> list[int]:
    """The pages Azure analysed (billed) in this run, from the ocr_final2 stage's result."""
    final2 = (results.get("stages") or {}).get("ocr_final2:1")
    if not isinstance(final2, dict) or final2.get("skipped") is True or not final2.get("used_azure"):
        return []
    return [int(p) for p in final2.get("azure_page_ids") or []]


PAGE_COLUMNS = (
    "chart_id", "page_id", "docintel_used", "docintel_cost", "llm_used",
    *(f"llm_{m}_used" for m in LLM_MODULES),
    "llm_cases", "llm_calls", "llm_model", "llm_input_tokens", "llm_cached_input_tokens",
    "llm_output_tokens", "llm_reasoning_tokens", "llm_cost", "total_cost", "currency",
)


def _page_rows(chart_id: Any, docintel_ids: list[int], calls: list[dict[str, Any]],
               di_price: Optional[Decimal], cur: str) -> list[dict[str, Any]]:
    per_page = (di_price or Decimal(0)) / 1000
    pages: dict[int, dict[str, Any]] = {}

    def page(pid: int) -> dict[str, Any]:
        if pid not in pages:
            pages[pid] = {"chart_id": chart_id, "page_id": pid, "docintel_used": False, "docintel_cost": Decimal(0),
                          "llm_used": False, **{f"llm_{m}_used": False for m in LLM_MODULES},
                          "llm_cases": [], "llm_calls": 0, "llm_model": None, "llm_input_tokens": 0,
                          "llm_cached_input_tokens": 0, "llm_output_tokens": 0, "llm_reasoning_tokens": 0,
                          "llm_cost": Decimal(0), "currency": cur}
        return pages[pid]

    for pid in docintel_ids:
        row = page(pid)
        row["docintel_used"], row["docintel_cost"] = True, per_page
    for call in calls:
        if call.get("page_id") is None:
            continue
        row = page(int(call["page_id"]))
        row["llm_used"] = True
        for module in call["modules"]:
            row[f"llm_{module}_used"] = True
        row["llm_cases"] = sorted(set(row["llm_cases"]) | set(call["cases"]))
        row["llm_calls"] += 1
        models = {m for m in (row["llm_model"] or "").split(", ") if m} | {call["deployment"]}
        row["llm_model"] = ", ".join(sorted(models))
        row["llm_input_tokens"] += call["in"]
        row["llm_cached_input_tokens"] += call["cached_in"]
        row["llm_output_tokens"] += call["out"]
        row["llm_reasoning_tokens"] += call["reasoning"]
        row["llm_cost"] += llm_cost(call, call["deployment"])
    out = []
    for pid in sorted(pages):
        row = pages[pid]
        row["docintel_cost"] = _money(row["docintel_cost"], "0.000001")
        row["llm_cost"] = _money(row["llm_cost"], "0.000001")
        row["total_cost"] = row["docintel_cost"] + row["llm_cost"]
        out.append(row)
    return out


def build(run: dict[str, Any], results: dict[str, Any], calls: list[dict[str, Any]]) -> dict[str, Any]:
    """The run_usage row for one run, with its page_usage rows under ``page_usage``. ``run`` is
    run_stats' line for it."""
    cur = currency()
    di_price = docintel_price_per_1000()
    di_ids = docintel_page_ids(results)
    # Older stage results carry only the count: the run row still bills it.
    docintel_pages = len(di_ids) if di_ids else int(run.get("docintel_pages") or 0)
    docintel_cost = _money(Decimal(docintel_pages) * di_price / 1000) if di_price is not None else Decimal(0)

    usage: dict[str, dict[str, Any]] = {}
    total_llm = Decimal(0)
    for call in calls:
        deployment = call["deployment"]
        cost = llm_cost(call, deployment)
        total_llm += cost
        entry = usage.setdefault(deployment, {"calls": 0, "rejected": 0, "failed": 0, "prompt_tokens": 0,
                                              "cached_tokens": 0, "completion_tokens": 0, "reasoning_tokens": 0,
                                              "cost": Decimal(0)})
        entry["calls"] += 1
        # 2026-12-15 (user): of the calls, the answers rejected (not JSON / did not fit the schema) and the failed.
        if call.get("outcome") in ("rejected", "failed"):
            entry[call["outcome"]] += 1
        entry["prompt_tokens"] += call["in"]
        entry["cached_tokens"] += call["cached_in"]
        entry["completion_tokens"] += call["out"]
        entry["reasoning_tokens"] += call["reasoning"]
        entry["cost"] += cost
    for deployment, entry in usage.items():
        price = llm_prices(deployment)
        entry["prices_per_1000"] = {k: str(v) for k, v in price.items()} if price else None
        entry["cost"] = str(_money(entry["cost"]))

    stage_seconds = {k: round(float(v), 1) for k, v in (results.get("stage_seconds") or {}).items()}
    return {
        "chart_id": run.get("chart_id"),
        "chart_name": run.get("chart_name") or "",
        "trigger_id": run.get("trigger_id"),
        "trigger_kind": run.get("trigger") or None,
        "status": run.get("status") or "unknown",
        "partial": run.get("partial") or None,
        "started_at": run.get("started"),
        "completed_at": run.get("ended"),
        "seconds": run.get("seconds") or 0,
        "pages": int(run.get("pages") or 0),
        "ocr_ran": bool(run.get("ocr")),
        "stage_seconds": stage_seconds,
        "docintel_pages": docintel_pages,
        "docintel_price_per_1000": di_price,
        "docintel_cost": docintel_cost,
        "llm_prompt_tokens": sum(c["in"] for c in calls),
        "llm_completion_tokens": sum(c["out"] for c in calls),
        "llm_cost": _money(total_llm),
        "llm_usage": usage,
        "currency": cur,
        "error_message": run.get("error") or None,
        "page_usage": _page_rows(run.get("chart_id"), di_ids, calls, di_price, cur),
    }


COLUMNS = (
    "chart_id", "chart_name", "trigger_id", "trigger_kind", "status", "partial", "started_at",
    "completed_at", "seconds", "pages", "ocr_ran", "stage_seconds", "docintel_pages",
    "docintel_price_per_1000", "docintel_cost", "llm_prompt_tokens", "llm_completion_tokens",
    "llm_cost", "llm_usage", "currency", "error_message",
)


# chart_llm_cost's type columns (2026-12-20, user: "chart_name as row, types as columns"): a call's module -> column.
COST_TYPES = ("rotation", "readability", "blank_junk", "page_type", "member", "signature", "dos", "encounter",
              "duplicates", "other")
_TYPE_OF = {"provider": "signature", "chart": "encounter", "encounter": "encounter", "llm_assist": "page_type"}


def chart_cost_row(row: dict[str, Any], calls: list[dict[str, Any]]) -> dict[str, Any]:
    """The chart_llm_cost row for one run: each call's cost split evenly over the types it answered."""
    costs = {t: Decimal(0) for t in COST_TYPES}
    for call in calls:
        cost = llm_cost(call, call["deployment"])
        kinds = [_TYPE_OF.get(t, t) for t in call.get("types") or call.get("modules") or ()]
        kinds = [k if k in costs else "other" for k in kinds] or ["other"]
        for kind in kinds:
            costs[kind] += cost / len(kinds)
    llm_total = sum(costs.values(), Decimal(0))
    docintel = Decimal(str(row.get("docintel_cost") or 0))
    return {"chart_id": row.get("chart_id"), "chart_name": row.get("chart_name") or "",
            "last_run_started_at": row.get("started_at"), "last_run_completed_at": row.get("completed_at"),
            "last_run_status": row.get("status"), "last_run_seconds": row.get("seconds"),
            "pages": int(row.get("pages") or 0), "llm_calls": len(calls),
            **{f"{t}_cost": _money(v, "0.000001") for t, v in costs.items()},
            "llm_cost": _money(llm_total, "0.000001"), "docintel_cost": _money(docintel, "0.000001"),
            "total_cost": _money(llm_total + docintel, "0.000001"), "currency": row.get("currency") or "USD",
            "partial": bool(row.get("partial"))}


def write(run: dict[str, Any], results: dict[str, Any]) -> Optional[dict[str, Any]]:
    """Build and insert this run's rows. Never raises; returns the run row (None on failure)."""
    calls = take_llm(run.get("chart_id"))
    try:
        row = build(run, results, calls)
        if run.get("llm_review_required"):
            row["llm_review_required"] = run["llm_review_required"]   # Cosmos keeps it on the usage document
    except Exception as exc:  # noqa: BLE001
        logger.warning("run usage not built: %s", exc)
        return None
    try:
        from common.db import connect, insert_run_usage, is_skip_db_write

        if is_skip_db_write():
            return row
        with connect() as conn:
            insert_run_usage(conn, row, COLUMNS, page_columns=PAGE_COLUMNS)
        if row.get("chart_id") is not None:
            from common.db import upsert_chart_llm_cost

            try:
                with connect() as conn:
                    upsert_chart_llm_cost(conn, chart_cost_row(row, calls))
            except Exception as exc:  # noqa: BLE001 - a database without migrations/2026-12-20.sql
                _warn_once("chart_llm_cost", f"chart_llm_cost not written (run schema/migrate.sql): {exc}")
    except Exception as exc:  # noqa: BLE001 - monitoring never fails a run
        if "usage" in str(exc) and "does not exist" in str(exc):
            _warn_once("table", "run_usage / page_usage table missing: run schema/migrate.sql to record usage")
        else:
            logger.warning("run usage not written: %s", exc)
        return row
    logger.info(
        "usage — %ss, Doc Intel %d page(s) = %s %s, LLM %d call(s) on %d page(s) = %s %s",
        row["seconds"], row["docintel_pages"], row["docintel_cost"], row["currency"],
        sum(e["calls"] for e in row["llm_usage"].values()),
        sum(1 for p in row["page_usage"] if p["llm_used"]), row["llm_cost"], row["currency"],
    )
    return row


def daily(days: int = 14) -> list[dict[str, Any]]:
    """The last ``days`` days of v_run_usage_daily, newest first."""
    from common.db import connect, list_run_usage_daily

    with connect() as conn:
        return list_run_usage_daily(conn, days)
