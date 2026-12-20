"""The LLM helpers the stages share (was the one LLM stage, ``llm_assist``; its run loop, budget and
per-page writes were removed 2026-12-12 when each stage started asking its own LLM: overhaul doc).

Kept here: the switches (``LLM_ENABLED`` master, ``LLM_READABILITY``, ``BLANK_JUNK_LLM``, ``LLM_DOS``,
``LLM_MEMBER``, ``LLM_PROVIDER``, ``LLM_PAGE_TYPE``, ``LLM_ROTATION``, ``LLM_CONTINUITY``) and
``status``; the canon readers; the cached call; the answer checks llm_page_type and llm_final use
(DOS, provider, page type) and the numbered candidates.

Where answers go now (2026-12-12, user): Extracted = the stage tables (no LLM answer), Final =
imaging_final (no LLM answer), Final (LLM) = imaging_final_llm (llm_final writes every answer there).
"""
from __future__ import annotations

import json
import logging
import re
import urllib.error
from pathlib import Path
from typing import Any, Optional

from common import llm_flags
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
            "continuity": "LLM_CONTINUITY",
            # 2026-12-19: the duplicates stage's dicey pairs (modules/continuity/dup_check.py, call group 9).
            "duplicates": "LLM_DUPLICATES"}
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
    out = {**s, "master": master}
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
            "reason": reasons or None, "deployment": s["deployment"] or None,
            "modules": modules}


# --- the call --------------------------------------------------------------------------------


def call(messages: list[dict[str, Any]], chart_id: Optional[int] = None, answers: int = 1,
         schema: Any = None, effort: Optional[str] = None) -> dict[str, Any]:
    """One chat call, always asked (2026-12-12, user: no answer cache, every run asks the LLM):
    {"json", "tokens", "model"} or {"error"}. ``schema``: the answer's Pydantic model (schemas.model_for)."""
    return _ask(messages, chart_id, answers, schema, effort)


def _ask(messages: list[dict[str, Any]], chart_id: Optional[int] = None, answers: int = 1,
         schema: Any = None, effort: Optional[str] = None) -> dict[str, Any]:
    """One chat call (retried as the blank / junk judge does): {"json", "tokens", "model"} or {"error"}.
    2026-12-15 (user): with ``schema`` the call sends it as the strict response schema and validates the answer
    against it; a provider that refuses the schema (HTTP 400) is asked once more for plain JSON."""
    import time

    from common import llm_usage
    from modules.blank_junk import llm_judge

    s = settings()
    url = f"{s['endpoint']}/openai/deployments/{s['deployment']}/chat/completions?api-version={s['api_version']}"
    # ``effort``: the call group's own (scenarios.group_effort, 2026-12-20), else the .env one.
    body = llm_judge.request_body(messages, s["deployment"], effort or s.get("reasoning_effort") or "minimal")  # type: ignore[arg-type]
    if not llm_judge.reasoning_model(s["deployment"]):
        body["max_tokens"] = 300 * max(1, answers)
    from modules.llm_assist import schemas

    if schema is not None and _canon_value("structured_output", True):
        body["response_format"] = schemas.response_format(schema)
    else:
        schema = None
    last = ""
    attempts = max(1, int(_canon_value("attempts", 6)))
    for attempt in range(attempts):
        wait = min(30.0, 2.0 * 2 ** attempt)
        try:
            data = llm_judge._post(url, s["key"], body)
        except urllib.error.HTTPError as exc:
            last = http_error(exc)
            if exc.code == 400 and schema is not None:
                logger.warning("LLM call chart=%s: the response schema was refused (%s); asking for plain JSON",
                               chart_id, last)
                body["response_format"] = {"type": "json_object"}
                schema = None
                try:
                    data = llm_judge._post(url, s["key"], body)
                except (urllib.error.URLError, TimeoutError, OSError, ValueError) as again:
                    last = http_error(again) if isinstance(again, urllib.error.HTTPError) else type(again).__name__
                    break
                return _answer(data, s["deployment"], None)
            if exc.code not in (408, 429, 500, 502, 503, 504):
                break
            advised = retry_after(exc)
            if advised is not None:
                wait = min(60.0, advised + 0.5)
        except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
            last = type(exc).__name__
        else:
            return _answer(data, s["deployment"], schema)
        if attempt + 1 < attempts:
            logger.warning("LLM call chart=%s attempt %d of %d failed (%s); retrying in %.0fs",
                           chart_id, attempt + 1, attempts, last, wait)
            time.sleep(wait)
    # 2026-12-12 (user: "Don't try more than once"): attempts 1 in llm_canon.json; a failure is logged
    # and the page keeps its rules' value.
    logger.warning("LLM call chart=%s failed after %d attempt(s): %s", chart_id, attempts, last or "failed")
    return {"error": last or "failed", "failed": True}


def _answer(data: dict[str, Any], deployment: str, schema: Any) -> dict[str, Any]:
    """The reply as {"json", "tokens", "model"} (+ "error"): the JSON, validated against ``schema`` when given."""
    from common import llm_usage
    from modules.llm_assist import schemas

    content = (((data.get("choices") or [{}])[0].get("message") or {}).get("content")) or ""
    out: dict[str, Any] = {"tokens": llm_usage.tokens_of(data.get("usage")), "model": deployment}
    try:
        found = json.loads(content)
        out["json"] = found if isinstance(found, dict) else None
    except (TypeError, ValueError):
        out["json"] = None
    # 2026-12-19 (user; batched scenarios): the reply before validation, so one bad item fails that item only.
    out["raw_json"] = out["json"]
    if out["json"] is None:
        out["error"] = "the answer was not the JSON asked for"
    elif schema is not None:
        out["json"], problem = schemas.validate(schema, out["json"])
        if problem:
            out["error"] = problem
        else:
            out["validated"] = True
    return out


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


# --- which pages, and how -------------------------------------------------------------------


# 2026-12-08 (user: "average confidence > 80% goes for all metrics"): a page is High when the plain
# average of all its metrics' confidences is above 80%. A Blank / Junk page counts Blank / Junk and
# codability only (as review-ui's Page Confidence).
PAGE_HIGH_ABOVE = 0.80
BLANK_JUNK_FEATURES = ("blank_junk", "codability")


NON_CODABLE_METHOD = "non_codable"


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
        value = min(value, module + _canon_number("raise_max", 0.25))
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


_LAYOUT_PREFIX = re.compile(r"^(?:y=\d+(?:\.\d+)?\s+)?(?:\[[a-z_]+\]\s*)?")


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
    # 2026-12-18 (user: "how are we getting dates in 1979? Please tell LLM"): a date before the floor year is no
    # DOS -- the answer is refused (the Extracted DOS, already floored, stays).
    from modules.dos.dos_logic import below_floor
    if dos_from and below_floor(dos_from):
        return {"refused": f"{dos_from} is before the DOS floor year"}
    dos_to = (cases.iso(raw_to) if raw_to not in (None, "", "null") else None) or dos_from
    if dos_to and below_floor(dos_to):
        dos_to = dos_from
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


# 2026-12-13 (user: 67997047_56076845 page 6, an eye-measurement table's "Date 11/14/2025" the LLM could
# not overturn; "Date in the footer and all may still be service date ... Date in middle of a table
# isn't"): a bare "Date" (or "dt" / "dd") inside a table -- a column the page repeats on
# TABLE_DATE_ROWS+ lines, away from the header and footer (EDGE_SHARE of the lines at the top and at
# the bottom) -- is no date-of-service proof, so it never keeps the LLM from removing that date. A bare
# "Date" in a header or footer, or on its own, still is.
GENERIC_DOS_KEYS = frozenset({"date", "dt", "dd"})
TABLE_DATE_ROWS = 3
EDGE_SHARE = 0.15


def _table_date_lines(lines: list[str], key_re: "re.Pattern[str]") -> set[int]:
    """The indices of the lines whose only date-of-service key is a bare "Date" inside a table."""
    bare = [i for i, line in enumerate(lines)
            if dates_on_page(line) and (keys := [k.casefold() for k in key_re.findall(line)])
            and all(k in GENERIC_DOS_KEYS for k in keys)]
    if len(bare) < TABLE_DATE_ROWS:
        return set()
    edge = max(1, int(len(lines) * EDGE_SHARE))
    return {i for i in bare if edge <= i < len(lines) - edge}


def dos_removal_refused(own_from: str, page_text: str) -> Optional[str]:
    """Why the LLM may not remove the Extracted DOS (None when it may): the date is printed on the page
    on a line with a date-of-service key (the extractor's key lists; a bare "Date" inside a table not
    counted) and no never-DOS word (DOB, print, fax, amended, next / follow-up visit, signature)."""
    key_re = _dos_key_re()
    lines = (page_text or "").splitlines()
    in_table = _table_date_lines(lines, key_re)
    for i, line in enumerate(lines):
        if i in in_table:
            continue
        if own_from in dates_on_page(line) and key_re.search(line) and not _NEVER_DOS_RE.search(line):
            return f"the Extracted date is on the page beside a date-of-service key: {line.strip()[:120]!r}"
    return None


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


LOG_COLUMNS = ("page", "page_name", "question", "cases", "flag_numbers", "sent", "not_sent_why", "extracted",
               "llm_answer", "llm_reason", "kept", "method", "agrees", "error", "image", "engine", "model",
               "input_tokens", "output_tokens")
QUESTION_ORDER = ("rotation", "readability", "blank_junk", "page_type", "dos", "member", "provider")


