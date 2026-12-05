"""``staging/llm_usage.json``: every LLM call of a chart, one row each, and an overall row (2026-12-05, user).

Row: page, module (blank_junk for now), step (the caller: llm_review = the review_llm_bj script,
short_page_judge = BLANK_JUNK_LLM in the pipeline), model (the deployment), input tokens (cached
among them), output tokens (reasoning among them), cost (USD). The last row is the overall total.

Each writer replaces its own rows (same module and step), so a re-run does not double count; the
overall row is recomputed on every write. Prices: ``PRICE_LLM_<DEPLOYMENT>_IN/OUT_PER_1000``
(apps.worker.usage) when set, else LIST_PRICES. No page text.
"""
from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Optional

logger = logging.getLogger(__name__)

FILE = "llm_usage.json"
# Per-1,000-token prices (USD) when no PRICE_LLM_* is set. gpt-5-mini on the client's Azure
# (2026-12-05, user): $0.28 input, $0.03 cached input, $2.20 output per million tokens.
LIST_PRICES = {"gpt-5-mini": {"in": 0.00028, "cached_in": 0.00003, "out": 0.0022}}


def prices(model: str) -> tuple[Optional[float], Optional[float], Optional[float], str]:
    """(input, cached input, output) per 1,000 tokens and where they came from."""
    try:
        from apps.worker.usage import llm_prices

        price_in, price_out = llm_prices(model)
    except Exception:  # noqa: BLE001 - pricing never stops a caller
        price_in = price_out = None
    if price_in is not None and price_out is not None:
        return float(price_in), float(price_in), float(price_out), "PRICE_LLM_* settings"
    listed = LIST_PRICES.get((model or "").lower())
    if listed:
        return listed["in"], listed["cached_in"], listed["out"], f"{model} Azure price (common.llm_usage.LIST_PRICES)"
    return None, None, None, "no price known: set PRICE_LLM_<DEPLOYMENT>_IN/OUT_PER_1000"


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


def record(chart_name: str, module: str, step: str, rows: Iterable[dict[str, Any]]) -> Optional[Path]:
    """Replace ``module`` / ``step``'s rows in the chart's llm_usage.json with ``rows`` and
    recompute the overall row. Never raises: usage is for people, not the run."""
    try:
        path = path_for(chart_name)
        kept: list[dict[str, Any]] = []
        if path.is_file():
            old = json.loads(path.read_text(encoding="utf-8"))
            kept = [r for r in old.get("rows") or [] if r.get("page") != "OVERALL"
                    and not (r.get("module") == module and r.get("step") == step)]
        calls = kept + list(rows)
        body = {
            "chart_name": chart_name,
            "updated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "currency": "USD",
            "prices_per_1000_tokens": {m: dict(zip(("input", "cached_input", "output", "from"), prices(m)))
                                       for m in sorted({str(r.get("model")) for r in calls if r.get("model")})},
            "rows": calls + [_overall(calls)],
        }
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(body, indent=1), encoding="utf-8")
        tmp.replace(path)
        return path
    except Exception as exc:  # noqa: BLE001
        logger.warning("llm_usage.json not written for %s: %s", chart_name, exc)
        return None
