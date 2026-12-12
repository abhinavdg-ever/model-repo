"""Stage: the one LLM stage (2026-12-06, user; Imaging Pipeline Overview stage 9). The stage name stays
``llm_assist``.

Every earlier stage flags only its very bad, unsure pages, with a case code and the numbers that tripped
it (``staging/llm_flags.csv``, ``common/llm_flags.py``; thresholds in ``resources/canon/llm_canon.json``):
readability Q1, blank / junk B1-B2, DOS D1-D6, member M1-M3, provider signature P1-P4. This stage asks
each flagged page ONCE, with every flagged question whose switch is on:

* Switches: ``LLM_ENABLED`` (master), ``LLM_READABILITY``, ``BLANK_JUNK_LLM``, ``LLM_DOS``,
  ``LLM_MEMBER``, ``LLM_PROVIDER``. A flag whose switch is off keeps Extracted and is listed for review.
* Budget: at most ``LLM_BUDGET_PCT`` (default 25) per cent of the chart's pages, worst first (the page's
  lowest flag confidence; a flag without one reads 0.5). The rest keep Extracted and are listed for
  review (data only, ``staging/llm_assist.csv``).
* The call: a fixed system prompt (``resources/canon/llm_prompts.json``, the same text every call so it
  is cached) with a block per question, then ASK / FLAGS / FACTS (numbered candidates) and the page.
  The page goes as its full image (2048 px, high detail) when readability or provider is asked or the
  page is handwritten / mixed / has no text; else as its FULL LAYOUT TEXT (``layout.py``). Blank / junk
  adds the previous and next pages' layout text, all on one engine, and the current page's text.
* The answer is checked (a date must be a date and a candidate or on the page; a name must be on the
  page; readability No needs a visible cause). Confidence: agreeing, the higher of the LLM's and the
  module's, at most 0.95; changing, the LLM's own, at most 0.95; no LLM confidence reads 0.5.
* Writes: readability -> ``quality_detail.readability_llm``; blank / junk -> the final
  ``blank_junk_classification`` row (a page the LLM makes blank / junk drops its other answers); DOS /
  member / provider -> the ``llm_*`` columns (every page: a copy of Extracted when not answered).
  ``llm_method``: 'llm' answered and used, 'extracted' not asked or the call failed (Extracted kept),
  'rejected' the answer was not usable, 'ambiguous' member could not tell two people apart (Extracted kept, at most 0.60),
  'dropped' the LLM made the page blank / junk.
* Tokens: one page_usage row per call (its modules and case codes) and ``staging/llm_usage.csv``.
"""
from __future__ import annotations

import json
import logging
import math
import re
import urllib.error
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Optional

from apps.worker.stages._support import mark_completed, stage_run
from common import llm_flags
from common.db import (
    connect,
    get_blank_junk_final,
    get_dos_map,
    get_member_extraction_map,
    get_ocr_texts,
    get_page_classification_map,
    get_provider_signature_map,
    get_quality_map,
    set_dos_llm_assist,
    set_member_llm_assist,
    set_provider_llm_assist,
    set_readability_llm,
    set_blank_junk_llm,
    set_page_type_llm,
)
from modules.llm_assist import cases, layout, prompts

logger = logging.getLogger(__name__)

STAGE = "llm_assist"
STEP = "llm_assist"  # its rows in staging/llm_usage.csv
MODULE = "llm"  # one call per page; the row's modules column names what it answered
OUTPUT_FILE = "llm_assist.csv"
MODULES = llm_flags.MODULES  # readability, blank_junk, page_type, dos, member, provider (the prompt's order)
SWITCHES = {"readability": "LLM_READABILITY", "blank_junk": "BLANK_JUNK_LLM", "dos": "LLM_DOS",
            "member": "LLM_MEMBER", "provider": "LLM_PROVIDER", "page_type": "LLM_PAGE_TYPE",
            # Asked in the rotation stage, not here (modules/llm_assist/rotation.py); listed for /health.
            "rotation": "LLM_ROTATION",
            # 2026-12-12: continuity's weakest calls (modules/continuity/llm_check.py).
            "continuity": "LLM_CONTINUITY"}
IMAGE_MODULES = ("readability", "provider")
IMAGE_KINDS = ("handwritten", "mixed")
NOT_SENT_FLAGS = ("duplicate",)
EXTRACTION_MODULES = ("page_type", "dos", "member", "provider")  # never asked on a Blank / Junk page
JUNK_SUBTYPES = ("Invoice", "Cover Page", "Record Request/Transmittal", "Instructions", "Letter/Fax", "Others", "Cards")
CAUSES = ("faint", "blurred", "cut", "smeared", "handwriting")


def _canon_number(name: str, default: float) -> float:
    value = (llm_flags.canon().get("confidence") or {}).get(name)
    return default if value is None else float(value)


def _canon_value(name: str, default: Any) -> Any:
    value = llm_flags.canon().get(name)
    return default if value is None else value


def settings() -> dict[str, Any]:
    from common import config
    from modules.blank_junk import llm_judge

    s = llm_judge.settings()
    master = bool(getattr(config, "LLM_ENABLED", True))
    out = {**s, "master": master, "budget_pct": float(getattr(config, "LLM_BUDGET_PCT", 25.0))}
    for module, switch in SWITCHES.items():
        out[module] = master and bool(getattr(config, switch, module != "blank_junk"))
    return out


def status(module: Optional[str] = None) -> dict[str, Any]:
    """For /health: each module on, and if not, why (never the key). ``module``: that module's
    {enabled, ready, reason}."""
    s = settings()
    missing = [f"AZURE_OPENAI_{k.upper()}" for k in ("endpoint", "key", "deployment") if not s[k]]
    modules: dict[str, Any] = {}
    for name, switch in SWITCHES.items():
        enabled = bool(s[name])
        reason = None if enabled and not missing else (
            "LLM_ENABLED is off" if not s["master"] else f"{switch} is off" if not enabled else f"missing {', '.join(missing)}")
        modules[name] = {"enabled": enabled, "ready": reason is None, "reason": reason}
    if module is not None:
        return modules[module]
    reasons = "; ".join(f"{k}: {v['reason']}" for k, v in modules.items() if v["reason"])
    return {"enabled": any(m["enabled"] for m in modules.values()), "ready": any(m["ready"] for m in modules.values()),
            "reason": reasons or None, "deployment": s["deployment"] or None, "budget_pct": s["budget_pct"],
            "modules": modules}


# --- the call --------------------------------------------------------------------------------


def _cache_path(messages: list[dict[str, Any]], deployment: str) -> Optional[Path]:
    """2026-12-08 (user: "ensure repeatability"): the same request -- same prompt, same page, same
    deployment -- gets the same answer. Answers are kept under outputs/llm_cache/ by the request's
    SHA-256; a change to the prompt or the page is a new request. ``cache_answers`` in llm_canon.json."""
    if not _canon_value("cache_answers", True):
        return None
    import hashlib

    from common.config import OUTPUTS_ROOT

    digest = hashlib.sha256(json.dumps([deployment, messages], sort_keys=True, ensure_ascii=False)
                            .encode("utf-8")).hexdigest()
    return OUTPUTS_ROOT / "llm_cache" / digest[:2] / f"{digest}.json"


def call(messages: list[dict[str, Any]], chart_id: Optional[int] = None, answers: int = 1) -> dict[str, Any]:
    """One chat call, from the answer cache when the same request was answered before (no tokens),
    else asked: {"json", "tokens", "model"} or {"error"}."""
    s = settings()
    path = _cache_path(messages, str(s.get("deployment") or ""))
    if path is not None and path.is_file():
        try:
            found = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(found, dict):
                return {"json": found, "tokens": {}, "model": s.get("deployment"), "cached": True}
        except (OSError, ValueError):
            pass
    got = _ask(messages, chart_id, answers)
    if path is not None and isinstance(got.get("json"), dict) and "error" not in got:
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(".tmp")
            tmp.write_text(json.dumps(got["json"], ensure_ascii=False), encoding="utf-8")
            tmp.replace(path)
        except OSError as exc:
            logger.warning("LLM answer not cached (%s)", type(exc).__name__)
    return got


def _ask(messages: list[dict[str, Any]], chart_id: Optional[int] = None, answers: int = 1) -> dict[str, Any]:
    """One chat call (retried as the blank / junk judge does): {"json", "tokens", "model"} or {"error"}."""
    import time

    from common import llm_usage
    from modules.blank_junk import llm_judge

    s = settings()
    url = f"{s['endpoint']}/openai/deployments/{s['deployment']}/chat/completions?api-version={s['api_version']}"
    body = llm_judge.request_body(messages, s["deployment"], s.get("reasoning_effort") or "minimal")  # type: ignore[arg-type]
    if not llm_judge.reasoning_model(s["deployment"]):
        body["max_tokens"] = 300 * max(1, answers)
    last = ""
    attempts = max(1, int(_canon_value("attempts", 6)))
    for attempt in range(attempts):
        wait = min(30.0, 2.0 * 2 ** attempt)
        try:
            data = llm_judge._post(url, s["key"], body)
        except urllib.error.HTTPError as exc:
            last = http_error(exc)
            if exc.code not in (408, 429, 500, 502, 503, 504):
                break
            advised = retry_after(exc)
            if advised is not None:
                wait = min(60.0, advised + 0.5)
        except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
            last = type(exc).__name__
        else:
            content = (((data.get("choices") or [{}])[0].get("message") or {}).get("content")) or ""
            out: dict[str, Any] = {"tokens": llm_usage.tokens_of(data.get("usage")), "model": s["deployment"]}
            try:
                found = json.loads(content)
                out["json"] = found if isinstance(found, dict) else None
            except (TypeError, ValueError):
                out["json"] = None
            if out["json"] is None:
                out["error"] = "the answer was not the JSON asked for"
            return out
        if attempt + 1 < attempts:
            time.sleep(wait)
    return {"error": last or "failed", "failed": True}


def missing_parts(got: dict[str, Any], modules: list[str]) -> list[str]:
    """The asked questions the answer holds no readable part for (a failed call: none -- it was retried)."""
    if got.get("failed"):
        return []
    whole = got.get("json") if isinstance(got.get("json"), dict) else None

    def readable(m: str) -> bool:
        part = module_part(whole or {}, m, modules)
        if part is None or ANSWER_KEYS.get(m, "") not in part:
            return False
        if m == "blank_junk":  # 2026-12-08 (user): blank / junk must give main / junk / blank
            return str(part.get("verdict") or "").strip().lower() in ("main", "junk", "blank")
        return True

    return [m for m in modules if whole is None or not readable(m)]


def call_checked(messages: list[dict[str, Any]], chart_id: Optional[int], modules: list[str]) -> dict[str, Any]:
    """``call`` and, when the answer is not in the asked format, ONE more call that says so
    (2026-12-08, user: "ensure all of them return the right format, if not 1 retry"). The second
    answer is used when it reads; tokens are both calls'."""
    got = call(messages, chart_id, len(modules))
    missing = missing_parts(got, modules)
    if not missing:
        return got
    shape = ", ".join(f'"{m}": {{...}}' for m in modules)
    again = messages + [{"role": "user", "content": (
        f"Your answer was not in the asked format (missing: {', '.join(missing)}). Answer again, JSON only, "
        f"exactly {{{shape}}}: each key holding that question's object as its block describes.")}]
    second = call(again, chart_id, len(modules))
    tokens = dict(got.get("tokens") or {})
    for k, v in (second.get("tokens") or {}).items():
        tokens[k] = (tokens.get(k) or 0) + v if isinstance(v, (int, float)) else v
    use = second if not missing_parts(second, modules) or got.get("json") is None else got
    return {**use, "tokens": tokens, "format_retry": True}


def http_error(exc: urllib.error.HTTPError) -> str:
    """'HTTP 400 (content_filter: ...)': the status plus Azure's own error code and message."""
    text = f"HTTP {exc.code}"
    try:
        found = json.loads(exc.read().decode("utf-8", "replace") or "{}")
    except Exception:  # noqa: BLE001 - the body is only a hint
        return text
    err = found.get("error") if isinstance(found, dict) else None
    if isinstance(err, dict):
        inner = err.get("innererror") if isinstance(err.get("innererror"), dict) else {}
        code = inner.get("code") or err.get("code") or ""
        message = " ".join(str(err.get("message") or "").split())[:160]
        hint = ": ".join(x for x in (str(code), message) if x)
        if hint:
            text += f" ({hint})"
    return text


def retry_after(exc: urllib.error.HTTPError) -> Optional[float]:
    """Seconds Azure asked us to wait (retry-after-ms / Retry-After), or None."""
    headers = exc.headers
    if not headers:
        return None
    try:
        ms = headers.get("retry-after-ms")
        if ms:
            return max(0.0, float(ms) / 1000.0)
        raw = headers.get("Retry-After")
        return max(0.0, float(raw)) if raw else None
    except (TypeError, ValueError):
        return None


# The key each module's own answer always carries (llm_prompts.json blocks): how a flat answer is told apart.
ANSWER_KEYS = {"readability": "readable", "blank_junk": "verdict", "dos": "dos_from",
               "member": "patient_name", "provider": "signed"}


def _key(name: Any) -> str:
    return "".join(ch for ch in str(name).lower() if ch.isalnum())


def module_part(whole: dict[str, Any], m: str, modules: list[str]) -> Optional[dict[str, Any]]:
    """The module's answer inside the one call's JSON. 2026-12-08 (user, "not working for a lot of
    cases"): a page asked one question often gets a flat answer ({"verdict": ...}) or a differently
    written key ("Blank/Junk", "blankJunk") or the bare value ({"blank_junk": "junk", ...}); all
    count, as long as the answer is clearly the module's."""
    names = {_key(x) for x in MODULES}
    while len(whole) == 1 and not names & {_key(k) for k in whole}:
        inner = next(iter(whole.values()))  # {"answer": {...}} / {"result": {...}}: look one level down
        if not isinstance(inner, dict):
            break
        whole = inner
    by_key = {_key(k): v for k, v in whole.items()}
    part = by_key.get(_key(m))
    own = ANSWER_KEYS.get(m)
    if isinstance(part, dict):
        return part
    bare_ok = (isinstance(part, bool) and m in ("readability", "provider")) or (
        m == "blank_junk" and isinstance(part, str) and part.strip().lower() in ("main", "junk", "blank"))
    if bare_ok and own:
        rest = {k: v for k, v in whole.items() if _key(k) not in names}
        return {**rest, own: part}
    if own and own in whole and (len(modules) == 1 or not any(_key(x) in by_key for x in modules)):
        return whole
    return None


def split_answer(got: dict[str, Any], modules: list[str]) -> dict[str, dict[str, Any]]:
    """The one call's result as each module's {json, error, model}."""
    out: dict[str, dict[str, Any]] = {}
    whole = got.get("json") if isinstance(got.get("json"), dict) else None
    for m in modules:
        one: dict[str, Any] = {k: got[k] for k in ("model",) if got.get(k)}
        if "error" in got and whole is None:
            one["error"] = got["error"]
            if got.get("failed"):
                one["failed"] = True
        else:
            part = module_part(whole or {}, m, modules)
            if part is not None:
                one["json"] = part
            else:
                # keys only, never values (a value may be a patient name)
                one["error"] = f"the answer had no '{m}' part (keys: {', '.join(sorted(map(str, whole or {}))) or 'none'})"
                if whole:
                    one["whole"] = whole  # shown in llm_answer, so a dropped answer is still visible
        out[m] = one
    return out


# --- which pages, and how -------------------------------------------------------------------


def worst_confidence(flags: dict[str, list[dict[str, Any]]]) -> float:
    """The page's lowest flag confidence (a flag without one reads the canon's missing value)."""
    missing = _canon_number("missing_confidence", 0.5)
    values = [cases.number(f.get("confidence")) for found in flags.values() for f in found]
    return min((missing if v is None else v) for v in values) if values else missing


# 2026-12-08 (user: "average confidence > 80% goes for all metrics"): a page is High when the plain
# average of all its metrics' confidences is above 80%. A Blank / Junk page counts Blank / Junk and
# codability only (as review-ui's Page Confidence).
PAGE_HIGH_ABOVE = 0.80
BLANK_JUNK_FEATURES = ("blank_junk", "codability")


def page_features(pid: int, *, members: dict, dos: dict, final_bj: dict, kinds: dict, signatures: dict,
                  quality: dict) -> dict[str, float]:
    """The page's metric confidences the pipeline holds: member, DOS, blank / junk, page type,
    codability, provider signature, orientation (a metric with none is left out)."""
    kind = kinds.get(pid) or {}
    q = quality.get(pid) or {}
    detail = q.get("quality_detail") if isinstance(q.get("quality_detail"), dict) else {}
    bj = final_bj.get(pid) or {}
    values = {
        "member": (members.get(pid) or {}).get("confidence"),
        "dos": (dos.get(pid) or {}).get("confidence"),
        "blank_junk": bj.get("raw_confidence", bj.get("confidence")),
        "page_type": kind.get("confidence"),
        # review-ui reads it from the axes, else the page type's (confidenceLevel.ts)
        "codability": (kind.get("axes") if isinstance(kind.get("axes"), dict) else {}).get("codeability_confidence",
                                                                                          kind.get("confidence")),
        "provider_signature": (signatures.get(pid) or {}).get("confidence"),
        "orientation": ((detail or {}).get("confidences") or {}).get("orientation"),
    }
    return {k: float(v) for k, v in values.items() if cases.number(v) is not None}


def page_score(features: dict[str, float], blank_junk_page: bool = False) -> Optional[float]:
    """The plain average of the page's metric confidences (None without any)."""
    if blank_junk_page:
        features = {k: v for k, v in features.items() if k in BLANK_JUNK_FEATURES}
    return round(sum(features.values()) / len(features), 4) if features else None


NON_CODABLE_METHOD = "non_codable"


def is_non_codable(kind: dict[str, Any]) -> bool:
    """The page's classification (LLM assist's answer when it gave one) is Non-Codable."""
    if not isinstance(kind, dict):
        return False
    category = kind.get("llm_classification_category") if kind.get("llm_method") == "llm" else None
    return str(category or kind.get("classification_category") or "").strip().casefold() in ("non_codeable", "non-codable")


def is_short_row(row: dict[str, Any]) -> bool:
    """The blank / junk stage called the page a short page (votes.is_short)."""
    votes = row.get("votes")
    if isinstance(votes, str):
        try:
            votes = json.loads(votes)
        except ValueError:
            votes = None
    return bool((votes or {}).get("is_short")) if isinstance(votes, dict) else False


def all_metrics(asked: list[str], ready: dict[str, bool], holds: dict[str, dict[int, Any]], pid: int, *,
                junk: bool) -> list[str]:
    """2026-12-08 (user): a page sent whose average metric confidence is above 80% is asked every
    metric (H1), not only its flagged ones: page type, DOS, member, provider -- none on a Blank / Junk
    page. Never blank / junk (2026-12-09, user: B1 / B2 cover it, outside the limit). A metric
    switched off, or with no row for the page, is not added. Readability is not a metric."""
    out = []
    for m in MODULES:
        if m in ("readability", "blank_junk") or m in asked or not ready.get(m) or pid not in (holds.get(m) or {}):
            continue
        if m in EXTRACTION_MODULES and junk:
            continue
        out.append(m)
    return out


def plan(flagged: dict[int, dict[str, list[dict[str, Any]]]], on: dict[str, bool], total_pages: int,
         budget_pct: float, order: Optional[dict[int, int]] = None,
         high: Optional[set[int]] = None, averages: Optional[dict[int, Optional[float]]] = None) -> dict[str, Any]:
    """Which pages go: {"send": {page_id: [modules]}, "off": {page_id: [modules]}, "over_budget":
    {page_id: [modules]}, "budget": n}. Only modules whose switch is on are asked; at most
    ceil(pages x pct / 100) pages. Always sent (2026-12-09, user): a stage's own blank / junk flag, a
    readability flag and a page type / DOS / member / provider flag at or under 50% confidence (every
    flagged metric of the page in one call), taking no place in the limit, and every page averaging above 80%, most sure
    first, even past the limit; the High pages count against the limit and the other flagged pages
    get what is left, worst first (ties in page order)."""
    budget = math.ceil(max(0, total_pages) * max(0.0, min(100.0, budget_pct)) / 100.0)
    asked: dict[int, list[str]] = {}
    off: dict[int, list[str]] = {}
    for pid, flags in flagged.items():
        mods = [m for m in MODULES if flags.get(m)]
        if [m for m in mods if not on.get(m)]:
            off[pid] = [m for m in mods if not on.get(m)]
        if [m for m in mods if on.get(m)]:
            asked[pid] = [m for m in mods if on.get(m)]
    # 2026-12-09 (user): check-type questions never compete for the limit -- a stage's own blank /
    # junk flag (B1 / B2) and a readability flag (Q1) go over and above it and take no place in it;
    # the page's other questions ride in the same call. (Rotation R1 has its own call.) The separate
    # "90%+ always goes" rule is gone.
    extra = [pid for pid in asked
             if any(f.get("code") != "H1" for m in ("blank_junk", "readability") if m in asked[pid]
                    for f in flagged[pid].get(m) or [])]
    # 2026-12-09 (user: "For provider, member and page also <50% confidence items should go into the
    # LLM. Combined call for all the metrics flagged"): a page type, DOS, member or provider flag at or
    # under low_confidence_always_at_or_below (0.50) sends the page outside the limit, every flagged
    # metric of the page in its one call (replaces the morning's DOS-question-only rule).
    low_cut = float(_canon_value("low_confidence_always_at_or_below", 0.50))
    extra += [pid for pid in asked if pid not in extra
              and any(f.get("code") != "H1" and cases.number(f.get("confidence")) is not None
                      and float(f["confidence"]) <= low_cut
                      for m in EXTRACTION_MODULES if m in asked[pid] for f in flagged[pid].get(m) or [])]
    # 2026-12-09 (user: "every page above 80% sent whatever the limit" -- "Yes!"): every High page
    # (average above 80%) goes too, even past the limit, most sure first; they count against the
    # limit, so the other flagged pages get only what is left of it.
    extra += sorted((pid for pid in asked if pid not in extra and pid in (high or set())),
                    key=lambda pid: (-float((averages or {}).get(pid) or 0.0), (order or {}).get(pid, pid)))
    # 2026-12-08 (user): a page whose average confidence over all its metrics is above 80% goes
    # first, then the least sure. 2026-12-09 (user: "very sure pages ... validated by LLM for sure"):
    # the High pages most sure first.
    high = high or set()

    def rank(pid: int) -> tuple:
        if pid in high:
            return (0, -float((averages or {}).get(pid) or 0.0), (order or {}).get(pid, pid))
        return (1, worst_confidence({m: flagged[pid][m] for m in asked[pid]}), (order or {}).get(pid, pid))

    ranked = sorted((pid for pid in asked if pid not in extra), key=rank)
    # 2026-12-09 (user: "if 80% pages exceed the limit - no other page gets added"): the High pages
    # use up the limit first; the other flagged pages get only what is left of it.
    left = max(0, budget - sum(1 for pid in extra if pid in high))
    send = {pid: asked[pid] for pid in extra + ranked[:left]}
    over = {pid: asked[pid] for pid in ranked[left:]}
    return {"send": send, "off": off, "over_budget": over, "budget": budget}


def wants_image(modules: list[str], printed_or_handwritten: Optional[str], has_text: bool) -> bool:
    return (any(m in IMAGE_MODULES for m in modules) or str(printed_or_handwritten or "").lower() in IMAGE_KINDS
            or not has_text)


def _rejected_dos(value: dict[str, Any], module_conf: Optional[float], detail: dict[str, Any],
                  why: str) -> dict[str, Any]:
    """A DOS answer our checks rejected (never a failed call: rate limit, timeout, bad format) --
    2026-12-09 (user: "Rejected in low confidence - make it not found; above 80 retain"): an Extracted
    DOS above dos_rejected_keep_above (0.80) is kept; otherwise the page has no DOS (Not Found, 0.90)."""
    from modules import confidence as conf

    keep_above = float(_canon_value("dos_rejected_keep_above", 0.80))
    if module_conf is not None and module_conf > keep_above:
        detail["error"] = f"{why}; Extracted kept (above {keep_above:.0%})"
        return {**value, "llm_method": "rejected"}
    detail["error"] = f"{why}; DOS Not Found (Extracted at or under {keep_above:.0%})"
    return {"llm_dos_from": None, "llm_dos_to": None, "llm_confidence": float(conf.not_found()),
            "llm_method": "rejected"}


def flags_line(flags: dict[str, list[dict[str, Any]]], modules: list[str]) -> str:
    parts = []
    for m in modules:
        for f in flags.get(m) or []:
            numbers = ", ".join(f"{k} {v}" for k, v in f.items() if k != "code" and v is not None)
            parts.append(f"{f.get('code')} ({numbers})" if numbers else str(f.get("code")))
    return "; ".join(parts) or "none"


def candidates(rows: list[dict[str, Any]], *keys: str) -> list[dict[str, Any]]:
    """Numbered candidates (accepted first, then page order), at most ``max_candidates``."""
    limit = int(_canon_value("max_candidates", 8))
    chars = int(_canon_value("sentence_chars", 240))
    ordered = sorted([r for r in rows or [] if isinstance(r, dict)], key=lambda r: 0 if r.get("accepted") else 1)
    out = []
    for n, row in enumerate(ordered[:limit], start=1):
        view = {"n": n, **{k: row.get(k) for k in keys if row.get(k) not in (None, "")}}
        if view.get("sentence"):
            view["sentence"] = str(view["sentence"])[:chars]
        out.append(view)
    return out


def page_type_path(kind: dict[str, Any]) -> Optional[str]:
    """A classification row's path, "L1 > L2 > L3" (from its axes, else its page_type / page_subtype)."""
    from modules.page_classify import result as page_result

    axes = page_result.stored(kind or {})
    levels = [axes.get("l1"), axes.get("l2"), axes.get("l3")] if axes.get("l1") else None
    if levels is None:
        import re as _re

        page_type, subtype = (kind or {}).get("page_type"), (kind or {}).get("page_subtype")
        if not page_type or page_type in ("Unknown",):
            return None
        found = _re.fullmatch(r"(.+?) \((.+)\)", page_type)
        levels = [found.group(1), found.group(2), subtype] if found else [page_type, subtype]
    return " > ".join(str(x) for x in levels if x) or None


def page_type_candidates(kind: dict[str, Any]) -> list[dict[str, Any]]:
    """The classifier's candidate paths, best first, numbered: its decision's paths, then the
    model's and the keywords' top ones, at most ``max_candidates``."""
    from modules.page_classify import result as page_result

    axes = page_result.stored(kind or {})
    leaf = axes.get("leaf") if isinstance(axes.get("leaf"), dict) else {}
    found: dict[str, dict[str, Any]] = {}
    for source, rows in (("decision", axes.get("paths")), ("model", leaf.get("model_top")), ("keywords", leaf.get("keyword_top"))):
        for row in rows or []:
            path = (row or {}).get("path") if isinstance(row, dict) else None
            if path and path not in found:
                score = row.get("score", row.get("points"))
                found[path] = {"path": path, "from": source, **({"score": round(float(score), 4)} if isinstance(score, (int, float)) else {})}
    limit = int(_canon_value("max_candidates", 8))
    return [{"n": n, **c} for n, c in enumerate(list(found.values())[:limit], start=1)]


_CATEGORY = {"codeable": "codeable", "non_codeable": "non_codeable", "discharge": "discharge_summary"}


def page_type_names(path: str) -> tuple[str, str]:
    """page_type / page_subtype as the classifier writes them: L1 / Others, L1 / L2, "L1 (L2)" / L3."""
    levels = [x.strip() for x in path.split(" > ")]
    if len(levels) >= 3:
        return f"{levels[0]} ({levels[1]})", levels[2]
    if len(levels) == 2:
        return levels[0], levels[1]
    return levels[0], "Others"


def page_type_answer(found: Optional[dict[str, Any]], numbered: list[dict[str, Any]], own_path: Optional[str],
                     own_category: Optional[str], module: Optional[float]) -> Optional[dict[str, Any]]:
    """{path, page_type, page_subtype, category, confidence, agrees} or None. The path must be one
    of the taxonomy's (a numbered candidate's, or written exactly as listed)."""
    if not isinstance(found, dict):
        return None
    valid = set(prompts.page_type_paths())
    path = str(found.get("path") or "").strip() or None
    if path is None and isinstance(found.get("candidate"), (int, float)) and not isinstance(found.get("candidate"), bool):
        path = next((c["path"] for c in numbered if c["n"] == int(found["candidate"])), None)
    if path is not None and path not in valid:
        by_case = {v.casefold(): v for v in valid}
        path = by_case.get(" > ".join(x.strip() for x in path.split(">")).casefold())
    if path is None:
        return None
    from modules.page_classify import taxonomy as tax

    page_type, page_subtype = page_type_names(path)
    tag = tax.codeability_of(*(path.split(" > ") + [None, None])[:3])
    category = _CATEGORY.get(tag or "", own_category or "non_codeable")
    agrees = path == own_path
    return {"path": path, "page_type": page_type, "page_subtype": page_subtype, "category": category,
            "agrees": agrees, "confidence": combined_confidence(stated(found), module, agrees)}


def messages(modules: list[str], flags_text: str, facts: dict[str, Any], *, image: Optional[dict[str, Any]],
             text: Optional[tuple[str, str]], previous: Optional[tuple[str, str]] = None,
             following: Optional[tuple[str, str]] = None) -> list[dict[str, Any]]:
    """The system prompt (always the same text) and one user message: ASK, FLAGS, FACTS, the page
    (image and / or full layout text) and, for blank / junk, the neighbours. ``text`` / ``previous``
    / ``following``: (layout text, engine)."""
    line = prompts.user_line
    parts: list[dict[str, Any]] = [
        {"type": "text", "text": line("ask", ask=", ".join(modules))},
        {"type": "text", "text": line("flags", flags=flags_text)},
        {"type": "text", "text": line("facts", facts=json.dumps(facts, default=str))},
    ]
    if previous is not None:
        parts.append({"type": "text", "text": line("previous", engine=layout.NAMES.get(previous[1], previous[1]), text=previous[0])})
    if text is not None:
        parts.append({"type": "text", "text": line("text", engine=layout.NAMES.get(text[1], text[1]), text=text[0])})
    if image is not None:
        parts += [{"type": "text", "text": line("image")}, image]
    if following is not None:
        parts.append({"type": "text", "text": line("next", engine=layout.NAMES.get(following[1], following[1]), text=following[0])})
    parts.append({"type": "text", "text": line("give", give=prompts.give(modules))})
    return [{"role": "system", "content": prompts.system_prompt()}, {"role": "user", "content": parts}]


def image_part(chart_name: str, page_name: str) -> Optional[dict[str, Any]]:
    """The whole page image, at most ``image_side`` pixels a side, high detail."""
    import base64
    import io

    from common.config import page_image_path

    path = page_image_path(chart_name, page_name)
    if not path.is_file():
        return None
    side = int(_canon_value("image_side", 2048))
    try:
        from PIL import Image

        with Image.open(path) as img:
            img = img.convert("RGB")
            img.thumbnail((side, side))
            buffer = io.BytesIO()
            img.save(buffer, format="JPEG", quality=80)
    except Exception as exc:  # noqa: BLE001 - a page without an image is sent as text
        logger.warning("llm stage: image of a page not read (%s)", type(exc).__name__)
        return None
    data = base64.b64encode(buffer.getvalue()).decode("ascii")
    return {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{data}", "detail": "high"}}


# --- the answer checks ----------------------------------------------------------------------


def stated(found: dict[str, Any]) -> float:
    n = cases.number(found.get("confidence"))
    return _canon_number("missing_confidence", 0.5) if n is None else max(0.0, min(1.0, n))


def combined_confidence(llm: float, module: Optional[float], agrees: bool) -> float:
    """2026-12-08 (user): the higher of the LLM's own confidence (at most agreed_max / changed_max,
    0.95) and the page's previous confidence -- whether the LLM agreed or changed the value.
    2026-12-09 (user: sure pages should read High): when the LLM agrees, two independent readers
    back the value, so the LLM's share is 1 - (1 - llm) x (1 - previous), still at most agreed_max
    (0.80 and 0.75 -> 0.95; 0.60 and 0.80 -> 0.92)."""
    cap = _canon_number("agreed_max" if agrees else "changed_max", 0.95)
    # 2026-12-09 (user: "if it is not sure, the confidence should not raise to 91.6%"): agreeing with
    # an unsure pick (at or under low_confidence_always_at_or_below) is not a second reader -- the
    # LLM's own, at most agreed_low_max (0.70, Medium).
    low = module is not None and module <= float(_canon_value("low_confidence_always_at_or_below", 0.50))
    if agrees and low:
        return _raised(max(min(_canon_number("agreed_low_max", 0.70), llm), module), module)
    if agrees and module is not None:
        llm = 1.0 - (1.0 - llm) * (1.0 - max(0.0, min(1.0, module)))
    return _raised(max(min(cap, llm), module or 0.0), module)


def _raised(value: float, module: Optional[float]) -> float:
    """2026-12-10 (user: "when LLM improves a lower confidence - cap to 95% or +25% whichever is lower"):
    a confidence the LLM raises goes up at most ``raise_max`` over the page's previous one.
    2026-12-11 (user: "not increase the confidence by more than 20% and also not make it >90% if the
    original wasn't"): raise_max 0.20, and the LLM never takes a confidence over ``high_ceiling``
    (0.90) unless the previous one was already over it (no previous one: not over it)."""
    if module is not None and value > module:
        value = min(value, module + _canon_number("raise_max", 0.20))
    ceiling = _canon_number("high_ceiling", 0.90)
    if (module is None or module <= ceiling) and value > ceiling:
        value = ceiling
    return round(value, 4)


def _distinct_dos(numbered: list[dict[str, Any]]) -> int:
    """How many different dates (a range counts once) the DOS candidates offered the LLM hold."""
    seen = set()
    for c in numbered:
        start = cases.iso(c.get("dos_from") or c.get("value"))
        if start:
            seen.add((start, cases.iso(c.get("dos_to")) or start))
    return len(seen)


def readability_answer(found: Optional[dict[str, Any]], extracted: Optional[bool],
                       module: Optional[float]) -> Optional[dict[str, Any]]:
    """{is_readable, cause, confidence, method, reason, review, agrees} or None. Not readable needs a
    visible cause: without one the page is readable at 0.70 and goes to review."""
    if not isinstance(found, dict) or not isinstance(found.get("readable"), bool):
        return None
    readable = found["readable"]
    cause = str(found.get("cause") or "").strip().lower() or None
    cause = cause if cause in CAUSES else None
    reason = str(found.get("reason") or "")[:200] or None
    if not readable and cause is None:
        return {"is_readable": True, "cause": None, "method": "llm", "reason": reason, "review": True,
                "agrees": extracted is True, "confidence": _canon_number("readability_no_without_cause", 0.70)}
    agrees = extracted is not None and readable == bool(extracted)
    return {"is_readable": readable, "cause": None if readable else cause, "method": "llm", "reason": reason,
            "review": False, "agrees": agrees, "confidence": combined_confidence(stated(found), module, agrees)}


_LAYOUT_PREFIX = re.compile(r"^(?:y=\d+(?:\.\d+)?\s+)?(?:\[[a-z_]+\]\s*)?")


def _line_tokens(text: Optional[str]) -> list[frozenset[str]]:
    """Each layout line's words (lower case, digits masked: page numbers, dates and ids differ page to
    page), lines with no letters left out."""
    out = []
    for line in (text or "").splitlines():
        body = _LAYOUT_PREFIX.sub("", line.strip())
        words = frozenset(re.sub(r"\d+", "#", w) for w in re.findall(r"[a-z0-9]+", body.lower()))
        if any(re.search(r"[a-z]", w) for w in words):
            out.append(words)
    return out


def only_repeated_lines(text: Optional[str], previous: Optional[str], following: Optional[str],
                        overlap: float = 0.7) -> bool:
    """Every line of the page (with words) is also on the previous or next page -- its running header /
    footer -- (2026-12-10, user: layout, no word list). False with no neighbour or no line."""
    own = _line_tokens(text)
    others = _line_tokens(previous) + _line_tokens(following)
    if not own or not others:
        return False

    def repeated(words: frozenset[str]) -> bool:
        return any(len(words & o) >= overlap * len(words | o) for o in others)

    return all(repeated(words) for words in own)


def blank_junk_answer(found: Optional[dict[str, Any]], extracted_flag: Optional[str],
                      module: Optional[float]) -> Optional[dict[str, Any]]:
    """{flag, junk_subtype, confidence, agrees} or None. ``flag``: not_blank_junk / junk / blank."""
    if not isinstance(found, dict):
        return None
    verdict = str(found.get("verdict") or "").strip().lower()
    flag = {"main": "not_blank_junk", "junk": "junk", "blank": "blank"}.get(verdict)
    if flag is None:
        return None
    subtype = None
    if flag == "junk":
        raw = str(found.get("junk_subtype") or "").strip()
        subtype = next((s for s in JUNK_SUBTYPES if s.casefold() == raw.casefold()), None)
        if subtype is None:
            from modules.blank_junk.stage import SUBTYPE_DB

            subtype = SUBTYPE_DB.get(raw.casefold(), "Others")
    agrees = flag == (extracted_flag or "not_blank_junk")
    return {"flag": flag, "junk_subtype": subtype, "agrees": agrees,
            "confidence": combined_confidence(stated(found), module, agrees)}


_DATE_RE = re.compile(r"\b(\d{4}-\d{1,2}-\d{1,2}|\d{1,2}[/.-]\d{1,2}[/.-]\d{2,4}|"
                      r"[A-Za-z]{3,9}\.?\s+\d{1,2},?\s+\d{4}|\d{1,2}\s+[A-Za-z]{3,9}\.?,?\s+\d{4})\b")


def dates_on_page(text: str) -> set[str]:
    out = set()
    for raw in _DATE_RE.findall(text or ""):
        found = cases.iso(raw)
        if found:
            out.add(found)
    return out


def _keyless(date: str, numbered: list[dict[str, Any]]) -> bool:
    """The candidates holding ``date`` are all keyless (no key, or tier keyless). None holding it:
    unknown, not keyless."""
    holding = [c for c in numbered if date in (cases.iso(c.get("dos_from") or c.get("value")), cases.iso(c.get("dos_to")))]
    return bool(holding) and not any(str(c.get("key") or "").strip() and c.get("tier") != "keyless" for c in holding)


def dos_answer(found: Optional[dict[str, Any]], own_from: Optional[str], own_to: Optional[str],
               module: Optional[float], numbered: list[dict[str, Any]], page_text: str) -> Optional[dict[str, Any]]:
    """{from, to, candidate, confidence, agrees} or None. A date must be a date, and a numbered
    candidate's or printed on the page. Removing the Extracted DOS (null, 2026-12-09, user: "a wrong
    extracted date becomes Not Found") is {from: None, not_found: True, ...} only when the date sits
    on no date-of-service line of the page, else {"refused": why}."""
    if not isinstance(found, dict):
        return None
    by_n = {c["n"]: c for c in numbered}
    pick = by_n.get(int(found["candidate"])) if isinstance(found.get("candidate"), (int, float)) and not isinstance(found.get("candidate"), bool) else None
    raw_from, raw_to = found.get("dos_from"), found.get("dos_to")
    dos_from = cases.iso(raw_from) if raw_from not in (None, "", "null") else None
    if raw_from not in (None, "", "null") and dos_from is None:
        return None
    if dos_from is None and pick is not None:
        dos_from = cases.iso(pick.get("dos_from") or pick.get("value"))
        raw_to = raw_to or pick.get("dos_to")
    if dos_from is None and own_from:
        why = dos_removal_refused(own_from, page_text)
        if why:
            return {"refused": why}
        because = str(found.get("wrong_because") or "").strip()[:40] or None
        return {"from": None, "to": None, "candidate": None, "agrees": False, "not_found": True,
                "wrong_because": because, "confidence": round(min(_canon_number("changed_max", 0.95), stated(found)), 4)}
    dos_to = (cases.iso(raw_to) if raw_to not in (None, "", "null") else None) or dos_from
    if dos_from and dos_to and dos_to < dos_from:
        dos_to = dos_from
    if dos_from:
        known = {cases.iso(c.get("dos_from") or c.get("value")) for c in numbered} | {cases.iso(c.get("dos_to")) for c in numbered}
        if dos_from not in known and dos_from != own_from and dos_from not in dates_on_page(page_text):
            return None
    agrees = dos_from == own_from and (dos_to or None) == ((own_to or own_from) or None)
    if dos_from and not agrees:
        why = dos_proof_missing(found, dos_from, pick, page_text)
        if why:
            return {"no_proof": why}
    # 2026-12-09 (user: page 4, a Past Medical History date picked with no key and "agreed" with
    # proof "No Key Header"): agreeing with an Extracted date that no candidate holds beside a key
    # needs the same proof as a change -- a date-of-service key on the date's line.
    if dos_from and agrees and _keyless(dos_from, numbered):
        why = dos_proof_missing(found, dos_from, None, page_text)
        if why:
            return {"no_proof": f"agreed with a date that has no key: {why}"}
    confidence = combined_confidence(stated(found), module, agrees)
    # 2026-12-11 (user: "LLM if it finds multiple DOS candidates lowers the confidence even if it picks
    # the answer"): two or more different dates on offer take dos_multiple_candidates_penalty (0.10) off.
    if dos_from and _distinct_dos(numbered) >= 2:
        confidence = round(max(0.0, confidence - _canon_number("dos_multiple_candidates_penalty", 0.10)), 4)
    return {"from": dos_from, "to": dos_to, "candidate": pick["n"] if pick else None, "agrees": agrees,
            "confidence": confidence}


# 2026-12-09 (user: "LLM is using page header and matching the DOS ... It needs specific proof about
# the DOS to overturn"): a date with a time right after it ("7/10/25, 2:30 PM") or on a print line
# is a stamp, not a date of service.
_STAMP_RE = re.compile(r"\d{1,4}[/.-]\d{1,2}[/.-]\d{2,4},?\s+\d{1,2}:\d{2}|\bprint(ed)?\b", re.IGNORECASE)
PROOF_BAND_LINES = 2


def _norm_line(line: str) -> str:
    return re.sub(r"\s+", " ", str(line or "")).strip().casefold()


def dos_proof_missing(found: dict[str, Any], dos_from: str, pick: Optional[dict[str, Any]], page_text: str) -> Optional[str]:
    """Why a changed DOS has no specific proof (None when it has one). Proof is a keyed candidate of the
    key / value extractor (not keyless, not a stamp), or the answer's ``proof``: a key and the page line
    holding the date beside it -- a line in the page's body, not its first or last lines (the running
    header / footer), and not a print or time stamp."""
    if pick is not None:
        sentence = str(pick.get("sentence") or "")
        if str(pick.get("key") or "").strip() and pick.get("tier") != "keyless" and not _STAMP_RE.search(sentence):
            return None
    proof = found.get("proof") if isinstance(found.get("proof"), dict) else {}
    key, line = str(proof.get("key") or "").strip(), _norm_line(proof.get("line") or "")
    if not key or not line:
        return "no proof given (a date of service key and its line)"
    if not _dos_key_re().search(key) and not _ADMIT_KEY_RE.search(key):
        return f"the proof key {key[:40]!r} is not a date-of-service key"
    if dos_from not in dates_on_page(line) or key.casefold() not in line:
        return "the proof line does not hold the key and the date"
    lines = [_norm_line(ln) for ln in (page_text or "").splitlines() if ln.strip()]
    at = [i for i, ln in enumerate(lines) if line in ln or (ln and ln in line and len(ln) >= 8)]
    if not at:
        return "the proof line is not on the page"
    # 2026-12-09 (user): on a page where a new note starts partway down, a line above the start is
    # the ending note's ("Office Visit on 7/17/2024 Note shared with patient"), never this page's DOS.
    from modules.continuity import note_start

    start = note_start.find(page_text or "")
    if start is not None and all(i < start.line_no for i in at):
        return "the proof is above the new note that starts on this page (the ending note's date)"
    # 2026-12-09 (user): the stay's Admit / Discharge header ("Adm: 8/14/2024, D/C: 8/14/2024") is
    # printed on every page of the stay and is the date of service, not a running print stamp.
    if (len(lines) > 2 * PROOF_BAND_LINES + 1 and not _ADMIT_KEY_RE.search(key)
            and all(i < PROOF_BAND_LINES or i >= len(lines) - PROOF_BAND_LINES for i in at)):
        return "the proof is in the page header / footer"
    if _STAMP_RE.search(line):
        return "the proof is a print / time stamp"
    return None


_ADMIT_KEY_RE = re.compile(r"\b(adm(it(ted)?|ission)?|disch(arge[d]?)?|d/c)\b", re.IGNORECASE)


# A line that holds the Extracted date only beside one of these is not a date-of-service line.
_NEVER_DOS_RE = re.compile(r"\b(dob|d\.o\.b|birth|born|print(ed)?|fax(ed)?|sent|received by fax|amend(ed|ment)?|"
                           r"addendum|revised|corrected|next|follow[- ]?up|future|appointment|appt|return|recall|"
                           r"(e-?)?sign(ed|ature)?|electronically|"
                           # 2026-12-09 (user: never force-fit): medication and order dates
                           r"discontinued|refills?|prescribed|dispensed|filled|expir(es|ed|ation)|"
                           r"(start|end|stop|order(ed)?)\s+date)\b", re.IGNORECASE)


def _dos_key_re() -> "re.Pattern[str]":
    from modules.llm_assist import prompts

    words = sorted({w.strip().casefold() for w in prompts.dos_keys() if w and w.strip()}, key=len, reverse=True)
    return re.compile(r"(?<![a-z])(" + "|".join(re.escape(w) for w in words) + r")(?![a-z])", re.IGNORECASE)


def dos_removal_refused(own_from: str, page_text: str) -> Optional[str]:
    """Why the LLM may not remove the Extracted DOS (None when it may): the date is printed on the page
    on a line with a date-of-service key (the extractor's key lists) and no never-DOS word (DOB, print,
    fax, amended, next / follow-up visit, signature)."""
    key_re = _dos_key_re()
    for line in (page_text or "").splitlines():
        if own_from in dates_on_page(line) and key_re.search(line) and not _NEVER_DOS_RE.search(line):
            return f"the Extracted date is on the page beside a date-of-service key: {line.strip()[:120]!r}"
    return None


def member_answer(found: Optional[dict[str, Any]], page_text: str, name: Optional[str], dob: Optional[str],
                  module: Optional[float], known_names: tuple[str, ...] = ()) -> Optional[dict[str, Any]]:
    """{name, dob, confidence, agrees, ambiguous, names} or None (a name not on the page, a DOB that is
    not a date). Ambiguous (two people, or same_person / matches_requested unclear): Extracted kept,
    confidence at most member_unclear_max, both names returned."""
    if not isinstance(found, dict):
        return None
    if found.get("ambiguous") is True or found.get("same_person") == "unclear" or found.get("matches_requested") == "unclear":
        names = [{"name": str((n or {}).get("name") or "")[:120], "dob": cases.iso((n or {}).get("dob"))}
                 for n in found.get("names") or [] if isinstance(n, dict) and (n or {}).get("name")]
        cap = _canon_number("member_unclear_max", 0.60)
        return {"name": name, "dob": dob, "agrees": True, "ambiguous": True, "names": names,
                "confidence": round(min(cap, module if module is not None else cap), 4)}
    llm_name = str(found.get("patient_name") or "").strip() or None
    keys = {cases._person_key(k) for k in known_names if k}
    if llm_name and not cases.name_on_page(llm_name, page_text) and cases._person_key(llm_name) not in keys:
        return None
    raw_dob = found.get("patient_dob")
    llm_dob = cases.iso(raw_dob) if raw_dob not in (None, "", "null") else None
    if raw_dob not in (None, "", "null") and llm_dob is None:
        return None
    agrees = cases._person_key(llm_name) == cases._person_key(name) and llm_dob == dob
    return {"name": llm_name, "dob": llm_dob, "agrees": agrees, "ambiguous": False, "names": [],
            "confidence": combined_confidence(stated(found), module, agrees)}


SIGNED_WORDS = re.compile(r"\b(e-?)?sign(ed|ature|s)?\b|/s/|authenticat|attest", re.IGNORECASE)
SIGNATURE_TAIL_SHARE = 0.35


def signed_on_page(page_text: str, provider_name: Any) -> bool:
    """The CURRENT page's own text shows a signature: signature wording anywhere, or the named provider
    in its last 35% of lines (a handwritten signature beside the printed name) -- never only in the
    header (SEEN BY ...)."""
    if SIGNED_WORDS.search(page_text or ""):
        return True
    name = str(provider_name or "").strip()
    lines = [ln for ln in (page_text or "").splitlines() if ln.strip()]
    if not name or not lines:
        return False
    tail = "\n".join(lines[int(len(lines) * (1 - SIGNATURE_TAIL_SHARE)):])
    return cases.name_on_page(name, tail)


IMAGE_MARK_MIN_CONFIDENCE = 0.85

_E_SIGN = re.compile(r"\b(?:digitally|electronically|e-)\s*signed\b", re.IGNORECASE)


def e_signature_closes(page_text: str) -> bool:
    """2026-12-10 (user, a note's last page "Digitally Signed by ... MD" made Additional): the page has a
    "Digitally / Electronically signed" line and no new note starts below it (note_start)."""
    from modules.continuity import note_start

    lines = [ln.strip() for ln in (page_text or "").splitlines() if ln.strip()]
    at = [i for i, ln in enumerate(lines) if _E_SIGN.search(ln)]
    if not at:
        return False
    start = note_start.find(page_text)
    return start is None or start.line_no < at[-1]


def provider_answer(found: Optional[dict[str, Any]], page_text: str, signed: bool, name: Optional[str],
                    module: Optional[float], ink_at_end: bool = False) -> Optional[dict[str, Any]]:
    """{signed, name, credentials, position, mark, confidence, agrees} or None. A signature in the middle
    of the page is not the page's signature; a name not in the OCR text is dropped (ink only).
    ``ink_at_end``: the handwritten-signature detector found a signature in the page's closing area."""
    if not isinstance(found, dict) or not isinstance(found.get("signed"), bool):
        return None
    position = str(found.get("position") or "").strip().lower() or None
    mark = str(found.get("mark") or "").strip().lower() or None
    mark = mark if mark in ("text", "image") else None
    llm_signed = found["signed"] and position != "middle"
    if signed and not llm_signed and e_signature_closes(page_text):
        # 2026-12-10 (user): an e-signature line no new note follows is the page's signature -- the
        # LLM's "not signed" / "middle" does not remove it (Extracted kept, its own confidence).
        return {"signed": True, "name": name, "credentials": None, "position": "end", "mark": None,
                "agrees": True, "confidence": module if module is not None else stated(found),
                "kept": "e-signature line with no new note below it"}
    if llm_signed and not signed and not signed_on_page(page_text, found.get("provider_name")):
        # 2026-12-09 (user: "Taking from previous page ... I am only interested in the current page"):
        # a signature the CURRENT page's own text does not show is not the page's -- unless it is a
        # scanned / handwritten mark at the page's end (2026-12-09, user: "a signature mark with no
        # 'signed by' wording counts"), backed by the detector's ink there or a sure answer.
        image_mark = (mark == "image" and position == "end"
                      and (ink_at_end or stated(found) >= IMAGE_MARK_MIN_CONFIDENCE))
        if not image_mark:
            return None
    llm_name = (str(found.get("provider_name") or "").strip() or None) if llm_signed else None
    if llm_name and not cases.name_on_page(llm_name, page_text):
        llm_name = None
    # 2026-12-09 (user: "YAG Capsulotomy" / "OD." answered as the signer): a typed signature names a
    # person -- one whose only "signer" is a procedure, test or facility label is no signature.
    from modules.names import is_not_person

    if llm_signed and found.get("provider_name") and is_not_person(str(found.get("provider_name"))):
        if mark != "image":
            llm_signed, llm_name, mark = False, None, None
        else:
            llm_name = None
    credentials = (str(found.get("credentials") or "").strip()[:60] or None) if llm_signed else None
    agrees = llm_signed == signed
    if llm_signed and agrees and name and is_not_person(name):
        name = None
    return {"signed": llm_signed, "name": llm_name or (name if llm_signed and agrees else None),
            "credentials": credentials, "position": position, "mark": mark if llm_signed else None, "agrees": agrees,
            "confidence": combined_confidence(stated(found), module, agrees)}


# --- the stage -------------------------------------------------------------------------------


def _detail_json(found: Optional[dict[str, Any]], *keys: str) -> Optional[dict[str, Any]]:
    return {k: found.get(k) for k in keys} if isinstance(found, dict) else None


def shown(got: dict[str, Any], *keys: str) -> Optional[dict[str, Any]]:
    """What the LLM said, for llm_answer: the module's own part, else the whole answer (2026-12-08,
    user: a rejected or unreadable answer showed blank)."""
    if isinstance(got.get("json"), dict):
        return _detail_json(got["json"], *keys)
    return got.get("whole") if isinstance(got.get("whole"), dict) else None


def run(chart_id: int, *, force: bool = False) -> dict[str, Any]:
    from common import llm_usage
    from modules.blank_junk.llm_judge import record_usage
    from modules.extraction import staging as extraction_staging

    s = settings()
    ready = {m: bool(status(m)["ready"]) for m in MODULES}
    with stage_run(chart_id, STAGE, force=force) as ctx:
        with connect() as conn:
            final_bj = get_blank_junk_final(conn, chart_id)
            dos = get_dos_map(conn, chart_id)
            members = get_member_extraction_map(conn, chart_id)
            signatures = get_provider_signature_map(conn, chart_id)
            kinds = get_page_classification_map(conn, chart_id)
            quality = get_quality_map(conn, chart_id)
            raws_by_engine = {e: get_ocr_texts(conn, chart_id, e) for e in layout.ENGINES}
        staged = extraction_staging.read(ctx.chart_name)
        # The blank / junk stage's own verdict (raw); an earlier LLM answer is not the question's base.
        bj_flag = {pid: str((row or {}).get("raw_blank_junk_flag") or (row or {}).get("blank_junk_flag") or "")
                   for pid, row in final_bj.items()}
        pages = sorted(ctx.pages, key=lambda p: (int(p.get("page_number") or 0), p["id"]))
        by_id = {p["id"]: p for p in pages}
        order = {p["id"]: i for i, p in enumerate(pages)}

        def raws(pid: int) -> dict[str, Any]:
            return {e: raws_by_engine[e].get(pid) for e in layout.ENGINES}

        def rows_of(page: dict[str, Any], field: str) -> list[dict[str, Any]]:
            sp = staged.page(page["page_name"]) if staged is not None else None
            return list(sp.rows(field)) if sp is not None else []

        # The flags of pages still in the chart (a duplicate is never asked).
        flagged = {pid: f for pid, f in llm_flags.read(ctx.chart_name).items()
                   if pid in by_id and bj_flag.get(pid) not in NOT_SENT_FLAGS}
        # A blank / junk page is asked only its blank / junk (and readability) question. A Blank page
        # is never readability No (2026-12-06, user; Overview stage 5): its Q1 flag is dropped.
        for pid, f in flagged.items():
            if bj_flag.get(pid) in ("blank", "junk"):
                for m in EXTRACTION_MODULES:
                    f.pop(m, None)
            if bj_flag.get(pid) == "blank":
                f.pop("readability", None)
        flagged = {pid: f for pid, f in flagged.items() if f}
        averages = {pid: page_score(page_features(pid, members=members, dos=dos, final_bj=final_bj, kinds=kinds,
                                                  signatures=signatures, quality=quality), bj_flag.get(pid) in ("blank", "junk"))
                    for pid in by_id}
        # 2026-12-09 (user: "very sure pages ... validated by LLM for sure"): every High page is a
        # candidate, flagged or not (a duplicate never), and is asked every metric (H1) before the plan,
        # so the High pages fill the limit first.
        # 2026-12-09 (user: "Signature shouldn't be extracted from pages which are Noncodable"): a
        # page classified Non-Codable has signature No in Extracted (LLM assist), below -- unless the
        # LLM's page-type answer in the same call makes it Codable.
        non_codable = {pid for pid, kind in kinds.items() if is_non_codable(kind)}
        high = {pid for pid, avg in averages.items()
                if (avg or 0.0) > PAGE_HIGH_ABOVE and bj_flag.get(pid) not in NOT_SENT_FLAGS}
        holds = {"blank_junk": final_bj, "page_type": kinds, "dos": dos, "member": members, "provider": signatures}
        for pid in sorted(high):
            have = flagged.setdefault(pid, {})
            added = all_metrics([m for m in MODULES if have.get(m)], ready, holds, pid,
                                junk=bj_flag.get(pid) in ("blank", "junk"))
            for m in added:
                have[m] = [llm_flags.flag("H1", averages[pid])]
            if not have:
                flagged.pop(pid)
        # 2026-12-10 (user: a note's last page, its own type Medication Record, lost its signature and so
        # its place in the note): a page's own Non-Codable type no longer drops its provider question or
        # its signature here -- continuity needs the signature to find the note's end, and Final clears
        # the signature on a page whose FINAL type is Non-Codable (chart_codability).
        flagged = {pid: f for pid, f in flagged.items() if f}
        chosen = plan(flagged, ready, len(pages), s["budget_pct"], order, high=high, averages=averages)
        send: dict[int, list[str]] = chosen["send"]

        # Pages compared for blank / junk: previous and next page in page order (not duplicates).
        kept = [p for p in pages if bj_flag.get(p["id"]) not in NOT_SENT_FLAGS]
        kept_index = {p["id"]: i for i, p in enumerate(kept)}

        def neighbour(pid: int, step: int) -> Optional[dict[str, Any]]:
            i = kept_index.get(pid)
            j = None if i is None else i + step
            return kept[j] if j is not None and 0 <= j < len(kept) else None

        built: dict[int, dict[str, Any]] = {}
        for pid, modules in send.items():
            page = by_id[pid]
            q = quality.get(pid) or {}
            own_raws = raws(pid)
            facts: dict[str, Any] = {"page_number": page.get("page_number"),
                                     "page_type": (kinds.get(pid) or {}).get("page_type")}
            numbered: dict[str, list[dict[str, Any]]] = {}
            if "readability" in modules:
                facts["readability"] = {"extracted_readable": q.get("is_readable"), "rule": q.get("readability_rule"),
                                        "flags": flagged[pid].get("readability")}
            if "blank_junk" in modules:
                row = final_bj.get(pid) or {}
                bj_found = [f for f in flagged[pid].get("blank_junk") or [] if isinstance(f, dict)]
                facts["blank_junk"] = {"extracted": {"verdict": {"not_blank_junk": "main"}.get(bj_flag.get(pid) or "", bj_flag.get(pid) or "main"),
                                                     # The stage's own (raw), never an earlier LLM answer.
                                                     "junk_subtype": row.get("raw_junk_subtype", row.get("junk_subtype")),
                                                     "confidence": cases.number(row.get("raw_confidence", row.get("confidence"))),
                                                     # 2026-12-10 (user: "is the algo status not passed?"): why the
                                                     # rules decided, the model's junk probability, short page.
                                                     "rule_reason": (str(row.get("reason") or "")[:300] or None),
                                                     "model_p_junk": next((f.get("p_junk") for f in bj_found if f.get("p_junk") is not None), None),
                                                     "short_page": any(f.get("short") for f in bj_found)},
                                       "flags": flagged[pid].get("blank_junk"), "subtypes": list(JUNK_SUBTYPES)}
            if "page_type" in modules:
                kind = kinds.get(pid) or {}
                numbered["page_type"] = page_type_candidates(kind)
                prev_p = neighbour(pid, -1)
                previous_kind = kinds.get(prev_p["id"]) or {} if prev_p else {}
                facts["page_type"] = {
                    "extracted": {"path": page_type_path(kind), "confidence": cases.number(kind.get("confidence")),
                                  "decided_by": kind.get("decided_by")},
                    "candidates": numbered["page_type"],
                    "previous_page_type": page_type_path(previous_kind) if previous_kind else None,
                }
            if "dos" in modules:
                row = dos.get(pid) or {}
                numbered["dos"] = candidates(rows_of(page, "dos"), "key", "tier", "sentence", "value", "dos_from", "dos_to",
                                             "score", "model_score", "accepted", "selected")
                prev_p, next_p = neighbour(pid, -1), neighbour(pid, 1)
                facts["dos"] = {
                    "extracted": {"from": cases.iso(row.get("date_of_service_from")), "to": cases.iso(row.get("date_of_service_to")),
                                  "confidence": cases.number(row.get("confidence"))},
                    "candidates": numbered["dos"],
                    "previous_page_dos": cases.iso((dos.get(prev_p["id"]) or {}).get("date_of_service_from")) if prev_p else None,
                    "next_page_dos": cases.iso((dos.get(next_p["id"]) or {}).get("date_of_service_from")) if next_p else None,
                }
            if "member" in modules:
                m = members.get(pid) or {}
                facts["member"] = {
                    "requested_member": {"name": m.get("provided_name"), "dob": cases.iso(m.get("provided_dob"))},
                    "extracted": {"name": m.get("extracted_name"), "dob": cases.iso(m.get("extracted_dob")),
                                  "confidence": cases.number(m.get("confidence"))},
                    "name_candidates": candidates(rows_of(page, "name"), "key", "sentence", "value", "score", "model_score",
                                                  "accepted", "selected"),
                    "dob_candidates": candidates(rows_of(page, "dob"), "key", "sentence", "value", "score", "model_score",
                                                 "accepted", "selected"),
                }
            if "provider" in modules:
                sig = signatures.get(pid) or {}
                facts["provider"] = {
                    # 2026-12-09 (user): the LLM is told the page's codability; a Non-Codable page is never signed.
                    "codability": "Non-Codable" if pid in non_codable else "Codable",
                    "extracted": {"signed": bool(sig.get("signature_present")), "provider_name": sig.get("provider_name"),
                                  "credentials": sig.get("provider_credentials"), "confidence": cases.number(sig.get("confidence"))},
                    "signature_candidates": candidates(rows_of(page, "electronic_signature"), "key", "region", "sentence",
                                                       "provider_name", "designation", "source", "score", "accepted", "selected"),
                    "credential_candidates": candidates(rows_of(page, "provider_credentials"), "key", "region", "sentence",
                                                        "value", "accepted", "selected"),
                }
            has_text = layout.best_engine(own_raws) is not None
            # 2026-12-09 (user): a short page asked blank / junk goes with its image (pictures are judged on it).
            # 2026-12-10: blank_junk_classification has no votes column, so the row alone never said short --
            # the B1 / B2 flags carry the stage's short verdict.
            short_asked = "blank_junk" in modules and (
                is_short_row(final_bj.get(pid) or {})
                or any(f.get("short") or f.get("code") == "B3" for f in flagged[pid].get("blank_junk") or [] if isinstance(f, dict)))
            image = (image_part(ctx.chart_name, page["page_name"])
                     if short_asked or wants_image(modules, q.get("printed_or_handwritten"), has_text) else None)
            text = previous = following = None
            if "blank_junk" in modules:
                prev_p, next_p = neighbour(pid, -1), neighbour(pid, 1)
                engine = layout.shared_engine([own_raws] + [raws(p["id"]) for p in (prev_p, next_p) if p])
                text = layout.layout_text(own_raws, engine)
                previous = layout.layout_text(raws(prev_p["id"]), engine) if prev_p else None
                following = layout.layout_text(raws(next_p["id"]), engine) if next_p else None
                previous = previous if previous and previous[0] else None
                following = following if following and following[0] else None
            elif "page_type" in modules:
                # 2026-12-08 (user): page type reads the page and the page before it, one engine.
                prev_p = neighbour(pid, -1)
                engine = layout.shared_engine([own_raws] + ([raws(prev_p["id"])] if prev_p else []))
                text = layout.layout_text(own_raws, engine)
                previous = layout.layout_text(raws(prev_p["id"]), engine) if prev_p else None
                previous = previous if previous and previous[0] else None
            elif image is None:
                text = layout.layout_text(own_raws)
            text = text if text and text[0] else None
            built[pid] = {"modules": modules, "numbered": numbered, "image": image is not None,
                          # What the blank / junk question read: the page and its neighbours (one engine).
                          "bj_texts": ((text or (None,))[0] if "blank_junk" in modules else None,
                                       (previous or (None,))[0] if "blank_junk" in modules else None,
                                       (following or (None,))[0] if "blank_junk" in modules else None),
                          "engine": text[1] if text else None,
                          "messages": messages(modules, flags_line(flagged[pid], modules), facts, image=image,
                                               text=text, previous=previous, following=following)}

        results: dict[int, dict[str, Any]] = {}
        if built:
            with ThreadPoolExecutor(max_workers=int(_canon_value("workers", 4))) as pool:
                futures = {pid: pool.submit(call_checked, b["messages"], chart_id, b["modules"]) for pid, b in built.items()}
            results = {pid: f.result() for pid, f in futures.items()}
            for pid, got in results.items():
                if got.get("tokens"):
                    record_usage(chart_id, got.get("model") or "", {}, page_id=pid, modules=tuple(built[pid]["modules"]),
                                 cases=tuple(f.get("code") for m in built[pid]["modules"] for f in flagged[pid].get(m) or []),
                                 tokens=got["tokens"])
        answers = {(m, pid): one for pid, got in results.items() for m, one in split_answer(got, built[pid]["modules"]).items()}

        def review_reason(module: str, pid: int) -> Optional[str]:
            if module in (chosen["off"].get(pid) or []):
                return status(module)["reason"] or "switched off"
            if module in (chosen["over_budget"].get(pid) or []):
                return f"over the LLM budget ({chosen['budget']} page(s))"
            return None

        log: list[dict[str, Any]] = []
        usage_rows: list[dict[str, Any]] = []
        changed = 0
        made_blank_junk: set[int] = set()
        llm_verdicts: dict[int, dict[str, Any]] = {}  # page id -> the LLM's usable blank / junk verdict
        made_main: set[int] = set()  # 2026-12-08: blank / junk the LLM turned back to a normal page
        with connect() as conn:
            # 2026-12-09 (user: "show only the metrics which were passed to LLM for the page"): an
            # answer from an earlier run on a page not sent that question this run is cleared, so
            # the LLM-assist values (and review-ui's checked / gray cells) are this run's only. DOS,
            # member and provider are written for every page below.
            for pid in by_id:
                sent_now = (built.get(pid) or {}).get("modules") or []
                if "page_type" not in sent_now and (kinds.get(pid) or {}).get("llm_method"):
                    set_page_type_llm(conn, chart_id=chart_id, page_id=pid, llm_page_type=None, llm_page_subtype=None,
                                      llm_classification_category=None, llm_confidence=None, llm_method=None,
                                      llm_detail=None)
                if "blank_junk" not in sent_now and (final_bj.get(pid) or {}).get("llm_method"):
                    set_blank_junk_llm(conn, chart_id=chart_id, page_id=pid, blank_junk_flag=None,
                                       junk_subtype=None, confidence=None, method=None)
                old_detail = (quality.get(pid) or {}).get("quality_detail")
                old_read = old_detail.get("readability_llm") if isinstance(old_detail, dict) else None
                if "readability" not in sent_now and isinstance(old_read, dict) and old_read.get("method"):
                    set_readability_llm(conn, chart_id=chart_id, page_id=pid, value={})
            # Readability and blank / junk first: a page the LLM makes blank / junk drops its other answers.
            for pid in sorted(flagged, key=lambda p: order[p]):
                page = by_id[pid]
                entry: dict[str, Any] = {"page": page["page_name"], "page_number": page.get("page_number"),
                                         "flags": flagged[pid], "sent": pid in built}
                if pid in built:
                    entry.update(modules=built[pid]["modules"], image=built[pid]["image"], engine=built[pid]["engine"])
                if "readability" in flagged[pid]:
                    q = quality.get(pid) or {}
                    got = answers.get(("readability", pid))
                    # 2026-12-10 (user): what the stage said, for llm_assist.csv's extracted column.
                    note: dict[str, Any] = {"review": review_reason("readability", pid),
                                            "based_on": {"readable": q.get("is_readable"), "rule": q.get("readability_rule"),
                                                         "confidence": cases.number(q.get("readability_confidence"))}}
                    if got is not None:
                        checked = readability_answer(got.get("json"), q.get("is_readable"),
                                                     cases.number(q.get("readability_confidence"))) if "error" not in got else None
                        note.update(error=got.get("error") or (None if checked else "answer not usable (no readable true / false)"),
                                    answer=shown(got, "readable", "cause", "confidence", "reason"))
                        if checked is not None:
                            set_readability_llm(conn, chart_id=chart_id, page_id=pid,
                                                value={k: checked[k] for k in ("is_readable", "cause", "confidence", "method", "reason", "review")})
                            changed += 0 if checked["agrees"] else 1
                            note["value"] = checked
                    entry["readability"] = note
                if "blank_junk" in flagged[pid]:
                    row = final_bj.get(pid) or {}
                    got = answers.get(("blank_junk", pid))
                    note = {"review": review_reason("blank_junk", pid),
                            # 2026-12-10: what the stage said, for llm_assist.csv's extracted column.
                            "based_on": {"flag": bj_flag.get(pid) or None,
                                         "junk_subtype": row.get("raw_junk_subtype", row.get("junk_subtype")),
                                         "confidence": cases.number(row.get("raw_confidence", row.get("confidence")))}}
                    if got is not None:
                        checked = blank_junk_answer(got.get("json"), bj_flag.get(pid), cases.number(row.get("raw_confidence"))) if "error" not in got else None
                        card_kept = None
                        card_checked = any(isinstance(f, dict) and f.get("code") == "B3"
                                           for f in flagged[pid].get("blank_junk") or [])
                        if (checked is not None and checked["flag"] == "not_blank_junk" and not card_checked
                                and str(row.get("raw_junk_subtype") or row.get("junk_subtype") or "") == "Cards"):
                            # 2026-12-08 (user): a card is Blank / Junk (Junk / Cards); the LLM never makes it a normal page.
                            # 2026-12-10 (user): unless the card rule was unsure (B3): then the LLM's answer counts.
                            checked, card_kept = None, "a card stays Junk / Cards: the LLM's main not used"
                        if (checked is not None and checked["flag"] == "not_blank_junk"
                                and bj_flag.get(pid) in ("junk", "blank") and pid in built
                                and only_repeated_lines(*built[pid]["bj_texts"])):
                            # 2026-12-10 (user): a header-only page (the banner, MRN, an empty section title, the
                            # legend -- every line also on the page before or after) is no main page.
                            checked, card_kept = None, ("the LLM's main not used: every line on the page repeats on "
                                                        "the previous / next page (header / footer only)")
                        note.update(error=got.get("error") or card_kept or (None if checked else "answer not usable (no main / junk / blank)"),
                                    answer=shown(got, "verdict", "junk_subtype", "own_content", "confidence", "reason"))
                        if checked is not None and row:
                            # 2026-12-08 (user): raw / llm / final -- the LLM's verdict goes to llm_*,
                            # the stage's stays; later stages read the LLM's (common.db.get_blank_junk_final).
                            set_blank_junk_llm(conn, chart_id=chart_id, page_id=pid, blank_junk_flag=checked["flag"],
                                               junk_subtype=checked["junk_subtype"], confidence=checked["confidence"])
                            llm_verdicts[pid] = checked
                            if not checked["agrees"]:
                                changed += 1
                                if checked["flag"] in ("blank", "junk"):
                                    made_blank_junk.add(pid)
                                elif bj_flag.get(pid) in ("blank", "junk"):
                                    made_main.add(pid)
                            note["value"] = checked
                    entry["blank_junk"] = note
                if pid in results:
                    got = results[pid]
                    entry["call"] = {"error": got.get("error"), "failed": bool(got.get("failed")), "tokens": got.get("tokens"),
                                     "model": got.get("model")}
                log.append(entry)
            by_page = {e["page"]: e for e in log}

            for page in pages:
                pid = page["id"]
                entry = by_page.get(page["page_name"])
                page_flags = flagged.get(pid) or {}
                page_text = layout.plain_text(raws(pid))

                def outcome(module: str) -> tuple[Optional[dict[str, Any]], dict[str, Any]]:
                    detail: dict[str, Any] = {"cases": [f.get("code") for f in page_flags.get(module) or []]}
                    if not detail["cases"]:
                        return None, {}
                    detail["modules"] = (built.get(pid) or {}).get("modules") or []
                    review = review_reason(module, pid)
                    if review:
                        detail["review"] = review
                    if pid in made_blank_junk:
                        detail["dropped"] = "the LLM made the page blank / junk"
                    got = answers.get((module, pid))
                    if got is not None:
                        detail.update({k: got[k] for k in ("error", "model") if got.get(k)})
                    return got, detail

                if pid in kinds and page_flags.get("page_type"):
                    kind = kinds[pid]
                    own_path = page_type_path(kind)
                    module_conf = cases.number(kind.get("confidence"))
                    value = {"llm_page_type": kind.get("page_type"), "llm_page_subtype": kind.get("page_subtype"),
                             "llm_classification_category": kind.get("classification_category"),
                             "llm_confidence": module_conf, "llm_method": "extracted"}
                    got, detail = outcome("page_type")
                    detail["based_on"] = {"page_type": kind.get("page_type"), "page_subtype": kind.get("page_subtype"),
                                          "path": own_path}
                    if "dropped" in detail:
                        value["llm_method"] = "dropped"
                    elif got is not None and got.get("failed"):
                        detail["review"] = "the LLM call failed: Extracted kept"
                    elif got is not None:
                        checked = page_type_answer(got.get("json"), (built.get(pid) or {}).get("numbered", {}).get("page_type") or [],
                                                   own_path, kind.get("classification_category"), module_conf) if "error" not in got else None
                        detail["answer"] = shown(got, "path", "candidate", "confidence", "reason")
                        if checked is None:
                            value["llm_method"] = "rejected"
                            detail.setdefault("error", "answer not usable (not a path of the taxonomy)")
                        else:
                            value = {"llm_page_type": checked["page_type"], "llm_page_subtype": checked["page_subtype"],
                                     "llm_classification_category": checked["category"],
                                     "llm_confidence": checked["confidence"], "llm_method": "llm"}
                            # 2026-12-09 (user): the LLM's codability decides the provider signature below.
                            if checked["category"] == "non_codeable":
                                non_codable.add(pid)
                            else:
                                non_codable.discard(pid)
                            detail["agrees"] = checked["agrees"]
                            changed += 0 if checked["agrees"] else 1
                    if entry is not None and detail.get("cases"):
                        entry["page_type"] = {**detail, "value": value}
                    if detail.get("cases"):
                        set_page_type_llm(conn, chart_id=chart_id, page_id=pid, llm_detail=detail, **value)
                if pid in dos:
                    row = dos[pid]
                    own_from, own_to = cases.iso(row.get("date_of_service_from")), cases.iso(row.get("date_of_service_to"))
                    module_conf = cases.number(row.get("confidence"))
                    value = {"llm_dos_from": own_from, "llm_dos_to": own_to, "llm_confidence": module_conf, "llm_method": "extracted"}
                    got, detail = outcome("dos")
                    detail["based_on"] = {"from": own_from, "to": own_to}
                    if "dropped" in detail:
                        value["llm_method"] = "dropped"
                    elif got is not None and got.get("failed"):
                        detail["review"] = "the LLM call failed: Extracted kept"
                    elif got is not None:
                        checked = dos_answer(got.get("json"), own_from, own_to, module_conf,
                                             (built.get(pid) or {}).get("numbered", {}).get("dos") or [], page_text) if "error" not in got else None
                        detail["answer"] = shown(got, "dos_from", "dos_to", "candidate", "not_found", "wrong_because",
                                                 "proof", "confidence", "reason")
                        if checked is None and "error" in got:
                            # A technical failure (wrong format after the retries), not a judgement: kept.
                            detail["review"] = f"the LLM answer was not usable ({got['error']}): Extracted kept"
                        elif checked is None:
                            value = _rejected_dos(value, module_conf, detail,
                                                  "answer not usable (not a date, or not on the page)")
                        elif checked.get("refused"):
                            value = _rejected_dos(value, module_conf, detail, f"DOS removal refused: {checked['refused']}")
                        elif checked.get("not_found"):
                            # 2026-12-09 (user): a wrong Extracted DOS with no date of service on the page.
                            value = {"llm_dos_from": None, "llm_dos_to": None, "llm_confidence": checked["confidence"],
                                     "llm_method": "not_found"}
                            detail.update(agrees=False, wrong_because=checked["wrong_because"])
                            changed += 1
                        elif checked.get("no_proof"):
                            value = _rejected_dos(value, module_conf, detail,
                                                  f"DOS change without specific proof: {checked['no_proof']}")
                        else:
                            value = {"llm_dos_from": checked["from"], "llm_dos_to": checked["to"],
                                     "llm_confidence": checked["confidence"], "llm_method": "llm"}
                            detail["agrees"] = checked["agrees"]
                            changed += 0 if checked["agrees"] else 1
                    if entry is not None and detail.get("cases"):
                        entry["dos"] = {**detail, "value": value}
                    set_dos_llm_assist(conn, chart_id=chart_id, page_id=pid, llm_detail=detail, **value)
                if pid in members:
                    m = members[pid]
                    name, dob = m.get("extracted_name") or None, cases.iso(m.get("extracted_dob"))
                    module_conf = cases.number(m.get("confidence"))
                    value = {"llm_name": name, "llm_dob": dob, "llm_confidence": module_conf, "llm_method": "extracted"}
                    got, detail = outcome("member")
                    detail["based_on"] = {"name": name, "dob": dob}
                    if "dropped" in detail:
                        value["llm_method"] = "dropped"
                    elif got is not None and got.get("failed"):
                        detail["review"] = "the LLM call failed: Extracted kept"
                    elif got is not None:
                        known = tuple(str(r.get("value") or "") for r in rows_of(page, "name")) + (str(m.get("provided_name") or ""), str(name or ""))
                        checked = member_answer(got.get("json"), page_text, name, dob, module_conf, known) if "error" not in got else None
                        detail["answer"] = shown(got, "patient_name", "patient_dob", "candidate", "matches_requested",
                                                        "same_person", "ambiguous", "confidence", "reason")
                        if checked is None:
                            value["llm_method"] = "rejected"
                            detail.setdefault("error", "answer not usable (a name not on the page or a DOB that is not a date)")
                        elif checked["ambiguous"]:
                            value.update(llm_confidence=checked["confidence"], llm_method="ambiguous")
                            detail["names"] = checked["names"]
                            detail["review"] = "the LLM could not tell which person the page is about"
                        else:
                            value = {"llm_name": checked["name"], "llm_dob": checked["dob"],
                                     "llm_confidence": checked["confidence"], "llm_method": "llm"}
                            detail["agrees"] = checked["agrees"]
                            changed += 0 if checked["agrees"] else 1
                    if entry is not None and detail.get("cases"):
                        entry["member"] = {**detail, "value": value}
                    set_member_llm_assist(conn, chart_id=chart_id, page_id=pid, llm_detail=detail, **value)
                if pid in signatures:
                    sig = signatures[pid]
                    signed = bool(sig.get("signature_present"))
                    name, creds = sig.get("provider_name") or None, sig.get("provider_credentials") or None
                    module_conf = cases.number(sig.get("confidence"))
                    value = {"llm_signature_present": signed, "llm_provider_name": name, "llm_provider_credentials": creds,
                             "llm_confidence": module_conf, "llm_method": "extracted"}
                    got, detail = outcome("provider")
                    detail["based_on"] = {"signed": signed, "name": name}
                    if "dropped" in detail:
                        value["llm_method"] = "dropped"
                    elif got is not None and got.get("failed"):
                        detail["review"] = "the LLM call failed: Extracted kept"
                    elif got is not None:
                        # the handwritten-signature detector's find in the page's closing area
                        ink_at_end = any(str(r.get("source") or "").startswith("handwritten")
                                         and str(r.get("region") or "") != "mid"
                                         for r in rows_of(page, "electronic_signature"))
                        checked = (provider_answer(got.get("json"), page_text, signed, name, module_conf, ink_at_end)
                                   if "error" not in got else None)
                        detail["answer"] = shown(got, "signed", "provider_name", "credentials", "position", "mark",
                                                        "confidence", "reason")
                        if checked is None:
                            value["llm_method"] = "rejected"
                            detail.setdefault("error", "answer not usable (no signed true / false, or a signature the "
                                                       "CURRENT page does not show)")
                        else:
                            if checked["mark"]:
                                detail["mark"] = checked["mark"]  # "image": signed by a scanned / drawn mark
                            value = {"llm_signature_present": checked["signed"], "llm_provider_name": checked["name"],
                                     "llm_provider_credentials": checked["credentials"] or (creds if checked["agrees"] else None),
                                     "llm_confidence": checked["confidence"], "llm_method": "llm"}
                            detail["agrees"] = checked["agrees"]
                            if checked.get("kept"):
                                detail["review"] = f"the LLM's answer not used: {checked['kept']}"
                            changed += 0 if checked["agrees"] else 1
                    if entry is not None and detail.get("cases"):
                        entry["provider"] = {**detail, "value": value}
                    set_provider_llm_assist(conn, chart_id=chart_id, page_id=pid, llm_detail=detail, **value)
                got = results.get(pid)
                if got is not None and got.get("tokens"):
                    usage_rows.append(llm_usage.row(page.get("page_number") or page["page_name"], MODULE, STEP,
                                                    got.get("model") or "", got["tokens"],
                                                    modules=", ".join(built[pid]["modules"])))
                if pid in ctx.todo:
                    mark_completed(conn, ctx, pid)

            dups_made_junk = follow_original(conn, chart_id, final_bj, llm_verdicts)
            for pid in dups_made_junk:
                original = final_bj[pid].get("duplicate_of_page_id")
                verdict = llm_verdicts[original]
                log.append({"page": by_id[pid]["page_name"] if pid in by_id else str(pid),
                            "page_number": (by_id.get(pid) or {}).get("page_number"), "sent": False,
                            "flags": {"blank_junk": [{"code": "DUP", "original_page": (by_id.get(original) or {}).get("page_number")}]},
                            "blank_junk": {"review": "a duplicate: follows its original, which the LLM made "
                                                     f"{verdict['flag']}",
                                           "value": {"flag": verdict["flag"], "junk_subtype": verdict.get("junk_subtype"),
                                                     "method": "original"}}})

        for old in ("dos", "member", "provider", "extraction"):  # the rows of runs before the one stage
            llm_usage.record(ctx.chart_name, old, STEP, [])
        llm_usage.record(ctx.chart_name, MODULE, STEP, usage_rows)
        state = status()
        summary = {"flagged": len(flagged), "budget": chosen["budget"], "sent": len(built),
                   "over_budget": len(chosen["over_budget"]), "switched_off": len(chosen["off"]),
                   "answered": sum(1 for g in results.values() if "error" not in g), "changed": changed,
                   "made_blank_junk": len(made_blank_junk), "made_main": len(made_main),
                   "duplicates_made_blank_junk": len(dups_made_junk),
                   "ready": ready, "reason": state["reason"]}
        # 2026-12-08 (user): the rotation stage's LLM calls are listed here too.
        log = sorted(log + rotation_entries(pages, quality), key=lambda e: (e.get("page_number") or 0, e.get("page") or ""))
        _write_log(ctx.chart_name, log, state, summary)
        # 2026-12-08 (user: "Not able to understand a log"): what happened, in words.
        failed = sum(1 for g in results.values() if "error" in g)
        logger.info("llm result: %s page(s) flagged; %s sent to the LLM (limit %s = %s%% of pages), %s answered, "
                    "%s failed; %s over the limit, %s switched off; %s value(s) changed%s",
                    len(flagged), len(built), chosen["budget"], f"{s['budget_pct']:g}", len(built) - failed, failed,
                    len(chosen["over_budget"]), len(chosen["off"]), changed,
                    f" (off: {state['reason']})" if state["reason"] else "")
        # Read by the runner, which extracts these pages again (modules/llm_assist/reextract.py).
        summary["made_main_page_ids"] = sorted(made_main)
        return summary


LOG_COLUMNS = ("page", "page_name", "question", "cases", "flag_numbers", "sent", "not_sent_why", "extracted",
               "llm_answer", "llm_reason", "kept", "method", "agrees", "error", "image", "engine", "model",
               "input_tokens", "output_tokens")
QUESTION_ORDER = ("rotation", "readability", "blank_junk", "page_type", "dos", "member", "provider")


def _pairs(values: Any, skip: tuple[str, ...] = ()) -> str:
    """{"from": "2026-02-11", "to": None} -> "from=2026-02-11"; plain text stays as it is."""
    if not isinstance(values, dict):
        return "" if values is None else str(values)
    return "; ".join(f"{k}={v}" for k, v in values.items() if k not in skip and v not in (None, "", [], {}))


def follow_original(conn: Any, chart_id: int, final_bj: dict[int, dict[str, Any]],
                    llm_verdicts: dict[int, dict[str, Any]]) -> list[int]:
    """2026-12-08 (user: "Original is Junk - its duplicate 100% should become Junk"): a duplicate
    takes its original's Blank / Junk when the LLM made the original Blank / Junk (the duplicate
    check sees only Main pages, and a duplicate is never asked itself). Written as the duplicate's
    LLM verdict (llm_* columns), so every reader takes it as it takes the original's."""
    done = []
    for pid, row in final_bj.items():
        original = row.get("duplicate_of_page_id")
        verdict = llm_verdicts.get(original) if original is not None else None
        if (str(row.get("raw_blank_junk_flag") or row.get("blank_junk_flag") or "") == "duplicate"
                and verdict is not None and verdict["flag"] in ("blank", "junk")):
            set_blank_junk_llm(conn, chart_id=chart_id, page_id=pid, blank_junk_flag=verdict["flag"],
                               junk_subtype=verdict.get("junk_subtype"), confidence=verdict.get("confidence"))
            done.append(pid)
    return done


def rotation_entries(pages: list[dict[str, Any]], quality: dict[int, dict[str, Any]]) -> list[dict[str, Any]]:
    """llm_assist.csv entries for the R1 pages the rotation stage asked (quality_detail.rotation.r1).
    The call's tokens are already in llm_usage.csv (module rotation), so none here."""
    out = []
    for page in pages:
        q = quality.get(page["id"]) or {}
        detail = q.get("quality_detail") if isinstance(q.get("quality_detail"), dict) else {}
        r1 = ((detail or {}).get("rotation") or {}).get("r1")
        if not isinstance(r1, dict):
            continue
        got = r1.get("answer") if isinstance(r1.get("answer"), dict) else None
        candidates = r1.get("candidates") or {}
        stage_turn = r1.get("stage_turn", candidates.get("best_deg"))
        note: dict[str, Any] = {"based_on": {"turn": stage_turn}}
        if not r1.get("asked"):
            note["review"] = "LLM_ROTATION off"
        elif got is None or "rotation" not in got:
            note.update(error=(got or {}).get("error") or "no answer", failed=True)
        else:
            note["answer"] = {k: got.get(k) for k in ("rotation", "confidence", "reason")}
            kept = r1.get("kept", "llm")
            note["agrees"] = int(got["rotation"]) % 360 == int(stage_turn or 0) % 360
            note["value"] = {"turn": got["rotation"] if kept == "llm" else stage_turn,
                             "method": "llm" if kept == "llm" else "rejected"}
            if kept != "llm":
                note["error"] = r1.get("rejected") or "the stage's turn kept"
        out.append({"page": page["page_name"], "page_number": page.get("page_number"), "sent": bool(r1.get("asked")),
                    "flags": {"rotation": [{"code": r1.get("code") or "R1", **candidates}]}, "rotation": note,
                    "call": {"failed": bool(note.get("failed"))}})
    return out


def agrees_text(entry: dict[str, Any], note: dict[str, Any], kept: dict[str, Any]) -> str:
    """2026-12-08 (user): yes / no / rejected / failed; blank for a page not sent. failed: the call
    failed; rejected: an answer came back that could not be used (wrong format, not on the page, a
    card kept); yes / no: the LLM's usable answer agrees with Extracted or changed it."""
    if not entry.get("sent"):
        return ""
    if (entry.get("call") or {}).get("failed") or note.get("failed") or "call failed" in str(note.get("review") or ""):
        return "failed"
    agrees = note.get("agrees", kept.get("agrees"))
    if (kept.get("llm_method") or kept.get("method")) == "rejected" or note.get("error") or agrees is None:
        return "rejected"
    return "yes" if agrees else "no"


def log_rows(log: list[dict[str, Any]], state: dict[str, Any], summary: dict[str, Any]) -> list[dict[str, Any]]:
    """``llm_assist.csv`` rows (2026-12-08, user: CSV, not JSON): one per flagged page and question,
    then a SUMMARY row. The call's tokens sit on the page's first row only, so a column sum is right."""
    rows: list[dict[str, Any]] = []
    for entry in log:
        flags = entry.get("flags") or {}
        call = entry.get("call") or {}
        tokens = call.get("tokens") or {}
        first = True
        for question in [q for q in QUESTION_ORDER if q in flags] + [q for q in flags if q not in QUESTION_ORDER]:
            note = entry.get(question) or {}
            answer = note.get("answer") if isinstance(note.get("answer"), dict) else None
            kept = note.get("value") if isinstance(note.get("value"), dict) else {}
            found = flags.get(question) or []
            rows.append({
                "page": entry.get("page_number"), "page_name": entry.get("page"), "question": question,
                "cases": " ".join(str(f.get("code")) for f in found if f.get("code")),
                "flag_numbers": " | ".join(_pairs(f, skip=("code",)) for f in found),
                "sent": "yes" if entry.get("sent") else "no",
                "not_sent_why": note.get("review") or ("" if entry.get("sent") else "not sent"),
                "extracted": _pairs(note.get("based_on")),
                "llm_answer": _pairs(answer, skip=("reason",)),
                "llm_reason": (answer or {}).get("reason"),
                "kept": _pairs(kept, skip=("llm_method", "method", "agrees", "reason", "review")),
                "method": kept.get("llm_method") or kept.get("method"),
                "agrees": agrees_text(entry, note, kept),
                "error": note.get("error") or call.get("error") or note.get("dropped"),
                "image": {True: "yes", False: "no"}.get(entry.get("image")) if entry.get("sent") else "",
                "engine": entry.get("engine"),
                "model": call.get("model") if first else "",
                "input_tokens": tokens.get("in") if first else "",
                "output_tokens": tokens.get("out") if first else "",
            })
            first = False
    rows.append({"page": "SUMMARY", "question": "all",
                 "cases": f"{summary.get('flagged', 0)} page(s) flagged",
                 "sent": f"{summary.get('sent', 0)} of limit {summary.get('budget', 0)}",
                 "not_sent_why": "; ".join(x for x in (
                     f"{summary.get('over_budget', 0)} over the limit" if summary.get("over_budget") else "",
                     f"{summary.get('switched_off', 0)} switched off" if summary.get("switched_off") else "",
                     f"off: {state.get('reason')}" if state.get("reason") else "") if x),
                 "kept": f"{summary.get('changed', 0)} value(s) changed",
                 "agrees": f"{summary.get('answered', 0)} answered",
                 "model": state.get("deployment")})
    return rows


def _write_log(chart_name: str, log: list[dict[str, Any]], state: dict[str, Any], summary: dict[str, Any]) -> None:
    """``staging/llm_assist.csv``: every flagged page and question -- its cases, whether it was sent (or
    why not: switched off, over the budget), what Extracted had, the LLM's answer and reason, the
    value kept, any error -- and a SUMMARY row."""
    try:
        from common.config import staging_dir
        from common.csv_file import drop_old_json, write_rows

        path = staging_dir(chart_name) / OUTPUT_FILE
        write_rows(path, LOG_COLUMNS, log_rows(log, state, summary))
        drop_old_json(path)
    except Exception as exc:  # noqa: BLE001 - the log is for people, not the run
        logger.warning("llm_assist.csv not written for %s: %s", chart_name, exc)