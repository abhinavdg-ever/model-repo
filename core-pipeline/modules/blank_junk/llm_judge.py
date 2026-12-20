"""The LLM judge for short pages (2026-11-23, user): ``BLANK_JUNK_LLM=true``.

A short page with some content of its own, after a full page with Progress Note headers, is the
case the rules find hardest: is it the note carried on (a diagnosis, a plan line, the signing) or a
running header / footer, a repeated stamp, noise? The judge is given the previous page's text and
this page's lines, each with its position on the page (share of the height from the top), and
answers Main / Junk / Blank with a confidence and a reason.

* Azure OpenAI only (the client's tenant): ``AZURE_OPENAI_ENDPOINT``, ``AZURE_OPENAI_KEY``,
  ``AZURE_OPENAI_DEPLOYMENT``, ``AZURE_OPENAI_API_VERSION``. Off, or not configured: the rules
  decide, and ``status()`` says why.
* It overrules only the short page's soft verdicts and the classifier (``REVIEWABLE``); the hard
  junk rules (RF, RB, SH, SN, R1 ...) decide before it is asked.
* Every call's tokens go to ``run_usage`` and the page's ``page_usage`` row
  (``apps.worker.usage.add_llm_call``), priced by ``resources/canon/price_canon.json``.
* A failed call keeps the rules' verdict and records the error in the page's votes.
* Its confidence is capped by ``short_page.confidence_cap`` (90%).
"""
from __future__ import annotations

import json
import re
import logging
import time
import urllib.error
import urllib.request
from typing import Any, Optional

logger = logging.getLogger(__name__)

# Short-page verdicts the judge may overrule (the classifier's R5 included).
# 2026-11-28 (user): the short route's soft checks S7-S15 (were S1, S1S, S2-S7) and the model (O1, was R5).
REVIEWABLE = ("S7", "S8", "S9", "S11", "S12", "S13", "S14", "S15", "O1")
PREVIOUS_CHARS = 4000
PAGE_CHARS = 2500
TIMEOUT_SECONDS = 60
ATTEMPTS = 1  # 2026-12-12 (user): one try, no retries

SYSTEM = (
    "You review pages of scanned medical records. You are given the PREVIOUS page (a full clinical "
    "note) and the CURRENT page, a short page with little text. Each line shows its position on its "
    "page as y=0.00 (top) to y=1.00 (bottom). Decide what the CURRENT page is:\n"
    "- main: it carries clinical content of its own that belongs in the record -- the note's "
    "sections continued (diagnoses, plan, orders, results, vitals), or the note's own signing that "
    "is NOT already on the previous page.\n"
    "- junk: it adds nothing of its own -- only running headers / footers (patient name, DOB, MRN, "
    "page numbers, fax or print stamps), a signature or stamp repeated from the previous page at the "
    "same place, 'continued on next page' notes, or administrative noise.\n"
    "- blank: no meaningful text at all.\n"
    "Lines that repeat the previous page's header or footer are not content. Judge only from the "
    "text given. Answer with JSON only: {\"verdict\": \"main\" | \"junk\" | \"blank\", "
    "\"confidence\": a number 0-1, \"reason\": \"one short sentence, no patient names or dates\"}."
)


def settings() -> dict[str, Any]:
    from common import config

    return {
        # 2026-12-05 (user): LLM_ENABLED is the master switch over every LLM module.
        "enabled": bool(getattr(config, "LLM_ENABLED", True)) and bool(getattr(config, "BLANK_JUNK_LLM", False)),
        "endpoint": (getattr(config, "AZURE_OPENAI_ENDPOINT", "") or "").rstrip("/"),
        "key": getattr(config, "AZURE_OPENAI_KEY", "") or "",
        "deployment": getattr(config, "AZURE_OPENAI_DEPLOYMENT", "") or "",
        "api_version": getattr(config, "AZURE_OPENAI_API_VERSION", "") or "2025-04-01-preview",
        "reasoning_effort": getattr(config, "AZURE_OPENAI_REASONING_EFFORT", "") or "minimal",
    }


def reasoning_model(deployment: str) -> bool:
    """GPT-5 and later / o-series (2026-11-23, user: gpt-5-mini; 2026-12-19, user: gpt-6-luna): no
    temperature, max_completion_tokens with the reasoning tokens in it, and a reasoning effort. Told by the
    deployment name: gpt-N (or gptN) with N >= 5."""
    name = (deployment or "").lower()
    found = re.search(r"gpt-?(\d+)", name)
    return bool(found and int(found.group(1)) >= 5) or name.startswith(("o1", "o3", "o4"))


# 2026-12-20 (user, VM: gpt-6-luna answered HTTP 400 "'reasoning_effort' does not support 'minimal' ... Supported
# values are: 'none', 'low', 'medium', 'high', and 'xhigh'"): GPT-6 and later have no "minimal"; its nearest is "none".
GPT6_EFFORTS = ("none", "low", "medium", "high", "xhigh")


def effort_for(deployment: str, reasoning_effort: str) -> str:
    """The reasoning effort the deployment accepts: GPT-6+ maps "minimal" to "none" (anything else unknown to it
    to "low"); GPT-5 / o-series take "none" as "minimal"."""
    effort = (reasoning_effort or "minimal").strip().lower()
    found = re.search(r"gpt-?(\d+)", (deployment or "").lower())
    if found and int(found.group(1)) >= 6:
        return "none" if effort == "minimal" else effort if effort in GPT6_EFFORTS else "low"
    return "minimal" if effort == "none" else effort


def request_body(messages: list[dict[str, str]], deployment: str, reasoning_effort: str = "minimal") -> dict[str, Any]:
    body: dict[str, Any] = {"messages": messages, "response_format": {"type": "json_object"}}
    if reasoning_model(deployment):
        # Room for the hidden reasoning as well as the short JSON answer.
        body.update(max_completion_tokens=2000, reasoning_effort=effort_for(deployment, reasoning_effort))
    else:
        body.update(temperature=0, max_tokens=200)
    return body


def status() -> dict[str, Any]:
    """For /health: on, and if not, why (never the key)."""
    s = settings()
    missing = [name for name, value in (("AZURE_OPENAI_ENDPOINT", s["endpoint"]), ("AZURE_OPENAI_KEY", s["key"]),
                                        ("AZURE_OPENAI_DEPLOYMENT", s["deployment"])) if not value]
    ready = s["enabled"] and not missing
    reason = None if ready else (_off_reason("BLANK_JUNK_LLM") if not s["enabled"] else f"missing {', '.join(missing)}")
    return {"enabled": s["enabled"], "ready": ready, "reason": reason, "deployment": s["deployment"] or None}


def _off_reason(switch: str) -> str:
    from common import config

    return "LLM_ENABLED is off" if not getattr(config, "LLM_ENABLED", True) else f"{switch} is off"


def ready() -> bool:
    return bool(status()["ready"])


def positioned(text: str, lines: Optional[list[Any]], limit: int, tail: bool = False) -> str:
    """The page's lines as "y=0.12  text" (OCR line positions), else its text lines as they are;
    cut to ``limit`` characters (from the end with ``tail``)."""
    if lines:
        rows = [f"y={float(line.top):.2f}  {str(line.text).strip()}" for line in lines if str(line.text).strip()]
    else:
        rows = [line.strip() for line in (text or "").splitlines() if line.strip()]
    out = "\n".join(rows)
    if len(out) > limit:
        out = out[-limit:] if tail else out[:limit]
    return out


def prompt(previous_text: str, previous_lines: Optional[list[Any]], page_text: str,
           page_lines: Optional[list[Any]]) -> list[dict[str, str]]:
    user = ("PREVIOUS PAGE (its end):\n" + positioned(previous_text, previous_lines, PREVIOUS_CHARS, tail=True)
            + "\n\nCURRENT PAGE:\n" + positioned(page_text, page_lines, PAGE_CHARS))
    return [{"role": "system", "content": SYSTEM}, {"role": "user", "content": user}]


def parse(content: str) -> Optional[dict[str, Any]]:
    """The judge's answer, or None when it is not the JSON asked for."""
    try:
        found = json.loads(content)
    except (TypeError, ValueError):
        return None
    verdict = str((found or {}).get("verdict") or "").strip().lower()
    if verdict not in ("main", "junk", "blank"):
        return None
    try:
        confidence = max(0.0, min(1.0, float(found.get("confidence"))))
    except (TypeError, ValueError):
        confidence = 0.5
    return {"verdict": verdict, "confidence": confidence, "reason": str(found.get("reason") or "")[:300]}


def _post(url: str, key: str, body: dict[str, Any]) -> dict[str, Any]:
    request = urllib.request.Request(url, data=json.dumps(body).encode("utf-8"), method="POST",
                                     headers={"Content-Type": "application/json", "api-key": key})
    with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS) as response:  # noqa: S310 - our endpoint
        return json.loads(response.read().decode("utf-8"))


def judge(chart_id: Optional[int], messages: list[dict[str, str]], page_id: Optional[int] = None) -> dict[str, Any]:
    """One call. Returns {"verdict", "confidence", "reason"} or {"error"}; the tokens are counted
    against the chart's run either way."""
    s = settings()
    if not ready():
        return {"error": status()["reason"]}
    url = f"{s['endpoint']}/openai/deployments/{s['deployment']}/chat/completions?api-version={s['api_version']}"
    body = request_body(messages, s["deployment"], s.get("reasoning_effort") or "minimal")
    last = ""
    for attempt in range(ATTEMPTS):
        try:
            data = _post(url, s["key"], body)
        except urllib.error.HTTPError as exc:
            last = f"HTTP {exc.code}"
            if exc.code not in (408, 429, 500, 502, 503, 504):
                break
        except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
            last = type(exc).__name__
        else:
            record_usage(chart_id, s["deployment"], data.get("usage") or {}, page_id=page_id,
                         modules=("blank_junk",))
            content = (((data.get("choices") or [{}])[0].get("message") or {}).get("content")) or ""
            from common.llm_usage import tokens_of

            # 2026-12-05 (user): the tokens go with the answer, for staging/llm_usage.csv.
            answer = parse(content) or {"error": "the answer was not the JSON asked for"}
            answer["tokens"] = tokens_of(data.get("usage"))
            answer["model"] = s["deployment"]
            return answer
        time.sleep(min(8.0, 1.0 * 2 ** attempt))
    logger.warning("blank/junk LLM judge failed (%s)", last)
    return {"error": last or "failed"}


def record_usage(chart_id: Optional[int], deployment: str, used: dict[str, Any], *,
                 page_id: Optional[int] = None, modules: tuple[str, ...] = (), cases: tuple[str, ...] = (),
                 tokens: Optional[dict[str, int]] = None, outcome: str = "ok") -> None:
    """The call's tokens on the chart's run_usage row and the page's page_usage row (2026-11-23,
    user: record the usage; per page 2026-12-06). ``tokens``: already read with
    ``common.llm_usage.tokens_of`` (then ``used`` is ignored)."""
    if chart_id is None:
        return
    try:
        from apps.worker import usage
        from common.llm_usage import tokens_of

        usage.add_llm_call(int(chart_id), deployment, tokens if tokens is not None else tokens_of(used), page_id=page_id,
                           modules=modules, cases=cases, outcome=outcome)
    except Exception as exc:  # noqa: BLE001 - monitoring never fails a page
        logger.warning("could not record LLM usage: %s", exc)
