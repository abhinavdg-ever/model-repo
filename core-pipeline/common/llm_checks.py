"""What each stage's own LLM checks did (2026-12-12, user; overhaul doc): ``staging/llm_checks.csv``,
one row per page and check -- the stage, the check (rotation, readability, bj_spill_over, page_type,
continuity, final_dos ...), its case, whether it was sent (or why not), what the stage had, the LLM's
answer and reason, the value kept, its method and confidence, the model, the prompt version and the
call's tokens. No page text. Each stage replaces its own rows, so a re-run never keeps stale ones.
"""
from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any, Iterable, Optional

logger = logging.getLogger(__name__)

FILE = "llm_checks.csv"
COLUMNS = ("stage", "page", "page_name", "check", "case", "sent", "not_sent_why", "extracted", "llm_answer",
           "llm_reason", "kept", "method", "confidence", "agrees", "error", "model", "prompt_version",
           "input_tokens", "output_tokens", "llm_confidence")


def path_for(chart_name: str) -> Path:
    from common.config import staging_dir

    return staging_dir(chart_name) / FILE


def _text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, dict):
        return "; ".join(f"{k}={v}" for k, v in value.items() if v not in (None, "", [], {}))
    if isinstance(value, (list, tuple)):
        return json.dumps(value, default=str, ensure_ascii=False)
    return str(value)


NOT_FOUND = "Not Found"
_NOISE = ("reason", "confidence", "proof", "scenario", "encounter_confidence", "wrong_because", "id")


def _found(value: Any) -> str:
    if isinstance(value, (list, tuple)):
        items = [str(v.get("value") if isinstance(v, dict) else v) for v in value if v not in (None, "")]
        return ", ".join(items) if items else NOT_FOUND
    if value in (None, ""):
        return NOT_FOUND
    if isinstance(value, bool):
        return "Yes" if value else "No"
    return str(value)


def needed_answer(check: str, found: dict[str, Any]) -> str:
    """The answer a question needs, as field=value (2026-12-20, user)."""
    if not found:
        return ""
    name = check.lower()
    if name == "dos":
        if found.get("not_found") or not found.get("dos_from"):
            return f"dos={NOT_FOUND}"
        return f"dos_from={found.get('dos_from')}; dos_to={found.get('dos_to') or found.get('dos_from')}"
    if name == "member":
        return f"member_name={_found(found.get('names'))}; member_dob={_found(found.get('dobs'))}"
    if name == "signature":
        return (f"signed={_found(found.get('signed'))}; provider_name={_found(found.get('provider_name'))}; "
                f"credentials={_found(found.get('credentials'))}")
    if name == "page_type":
        out = f"page_type={_found(found.get('leaf') or found.get('path'))}"
        return out + (f"; encounter_type={found['encounter_type']}" if found.get("encounter_type") else "")
    if name == "readability":
        if found.get("blank") is True:
            return "readable=Blank"
        return f"readable={_found(found.get('readable'))}"
    if name == "rotation":
        return f"turn={_found(found.get('rotation', found.get('turn')))}"
    if name.startswith(("bj", "blank_junk")):
        verdict = found.get("verdict") or found.get("flag")
        sub = found.get("junk_subtype")
        return f"verdict={_found(verdict)}" + (f"; junk_subtype={sub}" if sub and str(verdict) == "junk" else "")
    return _text({k: v for k, v in found.items() if k not in _NOISE})


def row(stage: str, page: dict[str, Any], check: str, *, case: str = "", sent: bool, not_sent_why: str = "",
        extracted: Any = None, answer: Optional[dict[str, Any]] = None, kept: Any = None,
        method: Optional[str] = None, confidence: Optional[float] = None, agrees: Optional[bool] = None,
        error: Optional[str] = None) -> dict[str, Any]:
    """One row. ``answer``: what caller.ask returned (its JSON, model, prompt version, tokens)."""
    answer = answer or {}
    found = answer.get("json") if isinstance(answer.get("json"), dict) else {}
    tokens = answer.get("tokens") or {}
    return {
        "stage": stage, "page": page.get("page_number"), "page_name": page.get("page_name"), "check": check,
        "case": case, "sent": "yes" if sent else "no", "not_sent_why": not_sent_why,
        "extracted": _text(extracted),
        # 2026-12-20 (user: "llm_answer should show the answer we need. Not found should come in answer"): the
        # field values the question asks for, Not Found when the LLM found none; its confidence has its own column.
        "llm_answer": needed_answer(check, found or {}),
        "llm_confidence": "" if not isinstance((found or {}).get("confidence"), (int, float))
        else round(float(found["confidence"]), 4),
        "llm_reason": str((found or {}).get("reason") or "")[:200],
        "kept": _text(kept), "method": method or "",
        "confidence": "" if confidence is None else round(float(confidence), 4),
        "agrees": "" if agrees is None else ("yes" if agrees else "no"),
        "error": error or answer.get("error") or "",
        "model": answer.get("model") or "", "prompt_version": answer.get("prompt_version") or "",
        "input_tokens": tokens.get("in", ""), "output_tokens": tokens.get("out", ""),
    }


def record(chart_name: str, stage: str, rows: Iterable[dict[str, Any]]) -> Optional[Path]:
    """Replace ``stage``'s rows in the chart's llm_checks.csv. Never raises."""
    from common.csv_file import read_rows, write_rows

    try:
        path = path_for(chart_name)
        kept = [r for r in read_rows(path) if r.get("stage") != stage]
        ordered = sorted(kept + list(rows), key=lambda r: (_page_key(r.get("page")), str(r.get("stage")), str(r.get("check"))))
        write_rows(path, COLUMNS, ordered)
        write_assist(chart_name, ordered)
        return path
    except Exception as exc:  # noqa: BLE001 - the file is for people, not the run
        logger.warning("llm_checks.csv not written for %s: %s", chart_name, exc)
        return None


# 2026-12-12 (user: "I need the llm_assist and all to be written, all the same staging files"): the
# one LLM stage's staging/llm_assist.csv, in its columns, now rebuilt from every stage's checks each
# time one records -- one row per page and question (``stage`` says which stage asked), the case's
# numbers from llm_flags.csv, then a SUMMARY row.
ASSIST_FILE = "llm_assist.csv"
# 2026-12-20 (user: "llm_confidence and the final confidence side by side").
ASSIST_COLUMNS = ("page", "page_name", "question", "cases", "flag_numbers", "sent", "not_sent_why", "extracted",
                  "llm_answer", "llm_confidence", "final_confidence", "llm_reason", "kept", "method", "agrees",
                  "error", "image", "engine", "model", "input_tokens", "output_tokens", "stage", "prompt_version")


# 2026-12-20 (user: "case number ... why that missing?"): the rows name scenarios (dos.low, mem.missed_first), the
# flags file the stages' codes (D1, M2): the numbers are matched by page and the question's module instead.
_FLAG_MODULE = {"dos": "dos", "member": "member", "signature": "provider", "page_type": "page_type",
                "readability": "readability", "continuity": "continuity"}


def _flag_numbers(chart_name: str) -> dict[tuple[str, str], str]:
    """(page, module) -> "CODE: numbers | ..." from llm_flags.csv."""
    from common import llm_flags
    from common.csv_file import read_rows

    out: dict[tuple[str, str], str] = {}
    try:
        for r in read_rows(llm_flags.path_for(chart_name)):
            key = (str(r.get("page") or ""), str(r.get("module") or ""))
            numbers = str(r.get("numbers") or "")
            conf = r.get("confidence")
            one = f"{r.get('code')}: " + (numbers or (f"confidence {conf}" if conf not in (None, "") else ""))
            out[key] = " | ".join(x for x in (out.get(key), one.strip()) if x)
    except Exception:  # noqa: BLE001 - numbers are a nicety
        pass
    return out


def assist_rows(chart_name: str, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    numbers = _flag_numbers(chart_name)
    out = []
    for r in rows:
        codes = [c for c in str(r.get("case") or "").replace(",", " ").split() if c]
        out.append({
            "page": r.get("page"), "page_name": r.get("page_name"), "question": r.get("check"),
            "cases": " ".join(codes),
            "flag_numbers": numbers.get((str(r.get("page") or ""),
                                         _FLAG_MODULE.get(str(r.get("check") or ""), str(r.get("check") or ""))), ""),
            "sent": r.get("sent"), "not_sent_why": r.get("not_sent_why"), "extracted": r.get("extracted"),
            "llm_answer": r.get("llm_answer"), "llm_confidence": r.get("llm_confidence"),
            "final_confidence": r.get("confidence"), "llm_reason": r.get("llm_reason"), "kept": r.get("kept"),
            "method": r.get("method"), "agrees": r.get("agrees"), "error": r.get("error"),
            "image": "", "engine": "", "model": r.get("model"),
            "input_tokens": r.get("input_tokens"), "output_tokens": r.get("output_tokens"),
            "stage": r.get("stage"), "prompt_version": r.get("prompt_version"),
        })
    sent = [r for r in rows if r.get("sent") == "yes"]
    answered = [r for r in sent if r.get("agrees") in ("yes", "no")]
    changed = [r for r in answered if r.get("agrees") == "no"]
    failed = [r for r in sent if r.get("error")]

    def total(key: str) -> int:
        return sum(int(r.get(key) or 0) for r in rows if str(r.get(key) or "").strip().isdigit())

    out.append({"page": "SUMMARY", "question": "all",
                "cases": f"{len({(r.get('page'), r.get('check')) for r in rows})} check(s) on "
                         f"{len({r.get('page') for r in rows})} page(s)",
                "sent": f"{len(sent)} sent", "not_sent_why": f"{len(rows) - len(sent)} not sent",
                "kept": f"{len(changed)} value(s) changed", "agrees": f"{len(answered)} answered",
                "error": f"{len(failed)} failed or rejected" if failed else "",
                "model": next((r.get("model") for r in sent if r.get("model")), ""),
                "input_tokens": total("input_tokens"), "output_tokens": total("output_tokens"),
                "stage": " ".join(sorted({str(r.get("stage")) for r in rows if r.get("stage")}))})
    return out


def write_assist(chart_name: str, rows: Optional[list[dict[str, Any]]] = None) -> Optional[Path]:
    """staging/llm_assist.csv from llm_checks.csv's rows. Never raises."""
    from common.config import staging_dir
    from common.csv_file import read_rows, write_rows

    try:
        if rows is None:
            rows = read_rows(path_for(chart_name))
        path = staging_dir(chart_name) / ASSIST_FILE
        write_rows(path, ASSIST_COLUMNS, assist_rows(chart_name, list(rows)))
        return path
    except Exception as exc:  # noqa: BLE001 - the file is for people, not the run
        logger.warning("llm_assist.csv not written for %s: %s", chart_name, exc)
        return None


def _page_key(value: Any) -> tuple[int, str]:
    try:
        return int(value), ""
    except (TypeError, ValueError):
        return 10 ** 9, str(value or "")


def usage_rows(rows: Iterable[dict[str, Any]], module: str, step: str) -> list[dict[str, Any]]:
    """llm_usage.csv rows for the sent checks (common/llm_usage.py)."""
    from common import llm_usage

    out = []
    for r in rows:
        if r.get("sent") != "yes" or r.get("input_tokens") in ("", None):
            continue
        tokens = {"in": int(r.get("input_tokens") or 0), "out": int(r.get("output_tokens") or 0)}
        out.append(llm_usage.row(r.get("page") or r.get("page_name"), module, step, str(r.get("model") or ""), tokens,
                                 modules=str(r.get("check") or "")))
    return out
