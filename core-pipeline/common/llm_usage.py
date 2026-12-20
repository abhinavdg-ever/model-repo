"""``staging/llm_usage.csv`` (2026-12-08, user: CSV, not JSON): every LLM call of a chart, one row each, and an overall row (2026-12-05, user).

Row: page, module (blank_junk for now), step (the caller: llm_review = the review_llm_bj script,
short_page_judge = BLANK_JUNK_LLM in the pipeline), model (the deployment), input tokens (cached
among them), output tokens (reasoning among them), cost (USD). The last row is the overall total.

Each writer replaces its own rows (same module and step), so a re-run does not double count; the
overall row is recomputed on every write. Prices: ``resources/canon/price_canon.json`` (the same
source as run_usage and page_usage). No page text.
"""
from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Iterable, Optional

logger = logging.getLogger(__name__)

FILE = "llm_usage.csv"
COLUMNS = ("page", "module", "step", "modules", "model", "calls", "input_tokens", "cached_input_tokens",
           "output_tokens", "reasoning_tokens", "cost", "currency")
_INTS = ("calls", "input_tokens", "cached_input_tokens", "output_tokens", "reasoning_tokens")
def prices(model: str) -> tuple[Optional[float], Optional[float], Optional[float], str]:
    """(input, cached input, output) per 1,000 tokens and where they came from: the one price
    source, resources/canon/price_canon.json (2026-12-06, user)."""
    try:
        from apps.worker.usage import llm_prices

        found = llm_prices(model)
    except Exception:  # noqa: BLE001 - pricing never stops a caller
        found = None
    if found:
        return float(found["input"]), float(found["cached_input"]), float(found["output"]), "price_canon.json"
    return None, None, None, f"no price for {model!r} in resources/canon/price_canon.json"


def tokens_of(usage: Optional[dict[str, Any]]) -> dict[str, int]:
    """An API ``usage`` block as {in, cached_in, out, reasoning}."""
    used = usage or {}
    return {
        "in": int(used.get("prompt_tokens") or 0),
        "cached_in": int(((used.get("prompt_tokens_details") or {}).get("cached_tokens")) or 0),
        "out": int(used.get("completion_tokens") or 0),
        "reasoning": int(((used.get("completion_tokens_details") or {}).get("reasoning_tokens")) or 0),
    }


def cost(tokens: dict[str, int], model: str) -> Optional[float]:
    price_in, price_cached, price_out, _ = prices(model)
    if price_in is None:
        return None
    cached = int(tokens.get("cached_in") or 0)
    fresh = int(tokens.get("in") or 0) - cached
    return round((fresh * price_in + cached * price_cached + int(tokens.get("out") or 0) * price_out) / 1000, 6)


def row(page: Any, module: str, step: str, model: str, tokens: dict[str, int],
        modules: Optional[str] = None) -> dict[str, Any]:
    """``modules``: what one call answered (LLM assist: "dos, member, provider" or a part of it)."""
    out: dict[str, Any] = {"page": page, "module": module, "step": step, "model": model,
            "input_tokens": int(tokens.get("in") or 0), "cached_input_tokens": int(tokens.get("cached_in") or 0),
            "output_tokens": int(tokens.get("out") or 0), "reasoning_tokens": int(tokens.get("reasoning") or 0),
            "cost": cost(tokens, model)}
    if modules is not None:
        out["modules"] = modules
    return out


def _overall(rows: list[dict[str, Any]]) -> dict[str, Any]:
    models = sorted({str(r.get("model") or "") for r in rows if r.get("model")})
    costs = [r.get("cost") for r in rows]
    return {"page": "OVERALL", "module": ", ".join(sorted({str(r.get("module")) for r in rows})) or None,
            "step": None, "model": ", ".join(models) or None, "calls": len(rows),
            "input_tokens": sum(int(r.get("input_tokens") or 0) for r in rows),
            "cached_input_tokens": sum(int(r.get("cached_input_tokens") or 0) for r in rows),
            "output_tokens": sum(int(r.get("output_tokens") or 0) for r in rows),
            "reasoning_tokens": sum(int(r.get("reasoning_tokens") or 0) for r in rows),
            "cost": round(sum(c for c in costs if c is not None), 6) if rows else 0.0}


def path_for(chart_name: str) -> Path:
    from common.config import staging_dir

    return staging_dir(chart_name) / FILE


def _typed(row: dict[str, str]) -> dict[str, Any]:
    out: dict[str, Any] = dict(row)
    for key in _INTS:
        out[key] = int(float(row.get(key) or 0))
    out["cost"] = None if row.get("cost") in (None, "") else float(row["cost"])
    for key in ("module", "step", "model", "modules"):
        out[key] = row.get(key) or None
    return out


def drop_step(chart_name: str, step: str) -> None:
    """2026-12-20 (user: "using the older values still"): remove every row of ``step`` (any module) before the stage
    runs again, so a stage that no longer asks leaves nothing behind. Never raises."""
    from common.csv_file import read_rows, write_rows

    try:
        path = path_for(chart_name)
        if not path.is_file():
            return
        calls = [_typed(r) for r in read_rows(path) if r.get("page") != "OVERALL" and (r.get("step") or None) != step]
        write_rows(path, COLUMNS, [{**r, "currency": "USD"} for r in calls + [_overall(calls)]])
    except Exception as exc:  # noqa: BLE001
        logger.warning("llm_usage.csv step %s not cleared for %s: %s", step, chart_name, exc)


def record(chart_name: str, module: str, step: str, rows: Iterable[dict[str, Any]]) -> Optional[Path]:
    """Replace ``module`` / ``step``'s rows in the chart's llm_usage.csv with ``rows`` and
    recompute the overall row (the last). Never raises: usage is for people, not the run."""
    from common.csv_file import drop_old_json, read_rows, write_rows

    try:
        path = path_for(chart_name)
        kept = [_typed(r) for r in read_rows(path) if r.get("page") != "OVERALL"
                and not ((r.get("module") or None) == module and (r.get("step") or None) == step)]
        calls = kept + [{"calls": 1, **r} for r in rows]
        write_rows(path, COLUMNS, [{**r, "currency": "USD"} for r in calls + [_overall(calls)]])
        drop_old_json(path)
        return path
    except Exception as exc:  # noqa: BLE001
        logger.warning("llm_usage.csv not written for %s: %s", chart_name, exc)
        return None


def read(chart_name: str) -> list[dict[str, Any]]:
    """The calls (without the overall row)."""
    from common.csv_file import read_rows

    return [_typed(r) for r in read_rows(path_for(chart_name)) if r.get("page") != "OVERALL"]
