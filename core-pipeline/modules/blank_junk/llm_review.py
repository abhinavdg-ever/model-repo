"""LLM review of the pages blank / junk marked ``review_llm_bj`` (2026-12-05, user).

A page is marked in ``staging/blank_junk.json`` (``final.review``, see stage.review_llm_reasons)
when the rules and the model disagree, its confidence is low, or a check flagged it. This module
sends each such page to the LLM with the PREVIOUS and NEXT pages: each page's text (Final OCR 2,
else Final OCR 1) and, unless ``--no-images``, its image. The LLM answers Main / Junk (and the
kind) / Blank, judging handwritten pages and written marks too.

    python -m modules.blank_junk.llm_review <chart_name> [<chart_name> ...]
        [--dry-run] [--input both|image|text] [--limit N]

``--input`` (2026-12-05, user: skip the OCR when the image is sent, if the cost is high): both
(default: each page's OCR text and image), image (the images only; a page with no image falls
back to its text), text (the OCR text only).

* Azure OpenAI, the settings llm_judge reads (``AZURE_OPENAI_ENDPOINT`` / ``_KEY`` /
  ``_DEPLOYMENT`` / ``_API_VERSION``); a vision-capable deployment for the images. It does not
  need ``BLANK_JUNK_LLM`` (that switch is the in-pipeline short-page judge).
* Writes ``staging/blank_junk_llm_review.json``: per page the rules' verdict, the model, the LLM's
  answer and whether they agree. Nothing in the database changes: a reviewer decides.
* No page text in the log or the output file; the LLM is told not to quote names or dates.
* Token usage and cost per page and per chart (2026-12-05, user): the prices are
  ``PRICE_LLM_<DEPLOYMENT>_IN/OUT_PER_1000`` (apps.worker.usage), else LIST_PRICES below.
"""
from __future__ import annotations

import argparse
import base64
import io
import json
import logging
import sys
import urllib.error
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

try:  # a stand-alone run reads core-pipeline/.env, as cli.py does (set variables win)
    from dotenv import load_dotenv

    load_dotenv(Path(__file__).resolve().parents[2] / ".env", override=False)
except ImportError:  # pragma: no cover - python-dotenv is in requirements-basic.txt
    pass

from common.config import page_image_path, staging_dir  # noqa: E402

from . import llm_judge  # noqa: E402

logger = logging.getLogger(__name__)

OUTPUT_FILE = "blank_junk_llm_review.json"
REVIEW_STATUS = "review_llm_bj"
PAGE_CHARS = 3500
IMAGE_SIDE = 1024
# Per-1,000-token prices (USD) when no PRICE_LLM_* is set. gpt-5-mini on the client's Azure
# (2026-12-05, user): $0.28 input, $0.03 cached input, $2.20 output per million tokens.
LIST_PRICES = {"gpt-5-mini": {"in": 0.00028, "cached_in": 0.00003, "out": 0.0022}}
JUNK_KINDS = ("Cover Page", "Cards", "Letter/Fax", "Record Request", "Instructions", "Others")

SYSTEM = (
    "You review pages of scanned medical records for a coding team. You get three pages in order: "
    "PREVIOUS, CURRENT and NEXT, each as OCR text and, when given, the page image. Decide what the "
    "CURRENT page is:\n"
    "- main: it has content of its own that belongs in the medical record -- clinical notes or any "
    "of their sections (diagnoses, assessment, plan, orders, medications, results, vitals), a "
    "section carried on from the previous page, the note's own signing, a lab or imaging report, a "
    "form with clinical answers.\n"
    "- junk: it adds nothing to the record -- only running headers / footers (patient name, DOB, "
    "MRN, page numbers, print or fax stamps) repeated from the neighbouring pages, a cover or "
    "separator sheet, an insurance or ID card, a fax cover or letter, a records request, "
    "instructions, or administrative noise.\n"
    "- blank: nothing meaningful on the page.\n"
    "Judge the page even when it is handwritten or has written marks: read the image. Handwritten "
    "clinical notes, answers, dates or signatures are content (main); stray pen marks, stamps or "
    "scanner noise are not. A block of text that also appears on the next or previous page can "
    "still be this page's own content (a visit's diagnoses are printed on each of its notes); the "
    "running header and footer lines are not content.\n"
    "Answer with JSON only: {\"verdict\": \"main\" | \"junk\" | \"blank\", \"junk_kind\": one of "
    + ", ".join(f'\"{k}\"' for k in JUNK_KINDS) + " or null, \"confidence\": a number 0-1, "
    "\"reason\": \"one short sentence, no patient names, dates or IDs\"}."
)


def review_pages(votes: dict[str, Any]) -> list[str]:
    """The page names marked review_llm_bj, in page order."""
    return [name for name, page in (votes.get("pages") or {}).items()
            if ((page or {}).get("final") or {}).get("review") == REVIEW_STATUS]


def neighbours(votes: dict[str, Any], page_name: str) -> tuple[Optional[str], Optional[str]]:
    """The previous and next pages of the chart (blank_junk.json keeps them in page order)."""
    names = list((votes.get("pages") or {}).keys())
    at = names.index(page_name)
    return (names[at - 1] if at > 0 else None, names[at + 1] if at + 1 < len(names) else None)


def page_texts(chart_name: str) -> dict[str, str]:
    """Each page's OCR text: Final OCR 2 (Azure), else Final OCR 1 (Docling)."""
    from modules.continuity.layout import load_pages

    out: dict[str, str] = {}
    for engine in ("final1", "final2"):  # final2 last: it wins
        for name, page in load_pages(chart_name, engine).items():
            text = str(page.get("content") or "").strip()
            if text:
                out[name] = text
    return out


def image_part(chart_name: str, page_name: str) -> Optional[dict[str, Any]]:
    """The page image as a chat image part (JPEG, at most IMAGE_SIDE pixels a side), else None."""
    path: Path = page_image_path(chart_name, page_name)
    if not path.is_file():
        return None
    try:
        from PIL import Image

        with Image.open(path) as image:
            image = image.convert("RGB")
            image.thumbnail((IMAGE_SIDE, IMAGE_SIDE))
            buffer = io.BytesIO()
            image.save(buffer, format="JPEG", quality=70)
    except Exception as exc:  # noqa: BLE001 - a page without an image is sent as text only
        logger.warning("llm review: image of a page not read (%s)", type(exc).__name__)
        return None
    data = base64.b64encode(buffer.getvalue()).decode("ascii")
    return {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{data}", "detail": "high"}}


INPUTS = ("both", "image", "text")


def messages(chart_name: str, votes: dict[str, Any], page_name: str, texts: dict[str, str],
             images: bool = True, send: str = "both") -> list[dict[str, Any]]:
    """The system prompt and one user message: PREVIOUS, CURRENT, NEXT, each its text and / or
    image (``send``: both, image, text)."""
    if not images:
        send = "text"
    prev_name, next_name = neighbours(votes, page_name)
    parts: list[dict[str, Any]] = []
    for label, name in (("PREVIOUS", prev_name), ("CURRENT", page_name), ("NEXT", next_name)):
        if name is None:
            parts.append({"type": "text", "text": f"{label} PAGE: none (the chart {'starts' if label == 'PREVIOUS' else 'ends'} here)"})
            continue
        part = image_part(chart_name, name) if send in ("both", "image") else None
        if send != "image" or part is None:
            text = (texts.get(name) or "")[:PAGE_CHARS] or "(no OCR text)"
            parts.append({"type": "text", "text": f"{label} PAGE -- OCR text:\n{text}"})
        if part is not None:
            parts.append({"type": "text", "text": f"{label} PAGE -- image:"})
            parts.append(part)
    parts.append({"type": "text", "text": "Decide what the CURRENT page is."})
    return [{"role": "system", "content": SYSTEM}, {"role": "user", "content": parts}]


def parse(content: str) -> Optional[dict[str, Any]]:
    answer = llm_judge.parse(content)
    if answer is None:
        return None
    try:
        kind = json.loads(content).get("junk_kind")
    except (TypeError, ValueError, AttributeError):
        kind = None
    answer["junk_kind"] = kind if answer["verdict"] == "junk" and kind in JUNK_KINDS else None
    return answer


def ask(messages_: list[dict[str, Any]]) -> dict[str, Any]:
    """One call (retried as llm_judge does). {"verdict", "junk_kind", "confidence", "reason",
    "tokens"} or {"error"}."""
    s = llm_judge.settings()
    missing = [k for k in ("endpoint", "key", "deployment") if not s[k]]
    if missing:
        return {"error": f"missing AZURE_OPENAI_{', AZURE_OPENAI_'.join(m.upper() for m in missing)}"}
    url = f"{s['endpoint']}/openai/deployments/{s['deployment']}/chat/completions?api-version={s['api_version']}"
    body = llm_judge.request_body(messages_, s["deployment"], s.get("reasoning_effort") or "minimal")  # type: ignore[arg-type]
    if not llm_judge.reasoning_model(s["deployment"]):
        body["max_tokens"] = 300
    last = ""
    for _attempt in range(llm_judge.ATTEMPTS):
        try:
            data = llm_judge._post(url, s["key"], body)
        except urllib.error.HTTPError as exc:
            last = f"HTTP {exc.code}"
            if exc.code not in (408, 429, 500, 502, 503, 504):
                break
            continue
        except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
            last = type(exc).__name__
            continue
        content = (((data.get("choices") or [{}])[0].get("message") or {}).get("content")) or ""
        answer = parse(content) or {"error": "the answer was not the JSON asked for"}
        used = data.get("usage") or {}
        answer["tokens"] = {
            "in": int(used.get("prompt_tokens") or 0),
            "cached_in": int(((used.get("prompt_tokens_details") or {}).get("cached_tokens")) or 0),
            "out": int(used.get("completion_tokens") or 0),
            "reasoning": int(((used.get("completion_tokens_details") or {}).get("reasoning_tokens")) or 0),
        }
        return answer
    return {"error": last or "failed"}


def prices(deployment: str) -> tuple[Optional[float], Optional[float], Optional[float], str]:
    """(in, cached in, out) per 1,000 tokens and where they came from."""
    try:
        from apps.worker.usage import llm_prices

        price_in, price_out = llm_prices(deployment)
    except Exception:  # noqa: BLE001 - pricing never stops the review
        price_in = price_out = None
    if price_in is not None and price_out is not None:
        return float(price_in), float(price_in), float(price_out), "PRICE_LLM_* settings"
    listed = LIST_PRICES.get((deployment or "").lower())
    if listed:
        return listed["in"], listed["cached_in"], listed["out"], f"{deployment} Azure price (llm_review.LIST_PRICES)"
    return None, None, None, "no price known: set PRICE_LLM_<DEPLOYMENT>_IN/OUT_PER_1000"


def cost(tokens: dict[str, int], deployment: str) -> Optional[float]:
    price_in, price_cached, price_out, _ = prices(deployment)
    if price_in is None:
        return None
    fresh = tokens.get("in", 0) - tokens.get("cached_in", 0)
    return round((fresh * price_in + tokens.get("cached_in", 0) * price_cached + tokens.get("out", 0) * price_out) / 1000, 6)


def _rules_view(page: dict[str, Any]) -> dict[str, Any]:
    final = page.get("final") or {}
    entry = page.get(f"pass_{final.get('pass')}") if final.get("pass") else None
    model = (entry or {}).get("model") if isinstance(entry, dict) else None
    return {"decision": final.get("decision"), "rule": final.get("rule"), "confidence": final.get("confidence"),
            "review_reasons": final.get("review_reasons") or [],
            "model": {k: (model or {}).get(k) for k in ("p_keep", "p_junk", "p_blank")} if model else None}


def agrees(decision: Optional[str], answer: dict[str, Any]) -> Optional[bool]:
    """Does the LLM agree with the rules' decision (Main / Blank / a junk kind)?"""
    verdict = answer.get("verdict")
    if not verdict or not decision:
        return None
    if decision == "Main":
        return verdict == "main"
    if decision == "Blank":
        return verdict == "blank"
    return verdict == "junk"


def review_chart(chart_name: str, *, dry_run: bool = False, images: bool = True,
                 limit: Optional[int] = None, send: str = "both") -> dict[str, Any]:
    """Review one chart's review_llm_bj pages; writes staging/blank_junk_llm_review.json."""
    path = staging_dir(chart_name) / "blank_junk.json"
    if not path.is_file():
        return {"chart_name": chart_name, "error": "no staging/blank_junk.json (run blank / junk first)"}
    votes = json.loads(path.read_text(encoding="utf-8"))
    names = review_pages(votes)[:limit] if limit else review_pages(votes)
    texts = page_texts(chart_name)
    out_pages: dict[str, Any] = {}
    for name in names:
        page = votes["pages"][name]
        record: dict[str, Any] = {"page_number": page.get("page_number"), "rules": _rules_view(page)}
        prev_name, next_name = neighbours(votes, name)
        record["compared_with"] = {"previous": prev_name, "next": next_name}
        if dry_run:
            record["llm"] = "dry run: not sent"
        else:
            answer = ask(messages(chart_name, votes, name, texts, images=images, send=send))
            record["llm"] = answer
            record["agrees_with_rules"] = agrees(record["rules"]["decision"], answer)
            if answer.get("tokens"):
                record["cost"] = cost(answer["tokens"], llm_judge.settings()["deployment"])
        out_pages[name] = record
    deployment = llm_judge.settings()["deployment"]
    totals = {"calls": 0, "in": 0, "cached_in": 0, "out": 0, "reasoning": 0}
    for record in out_pages.values():
        tokens = (record.get("llm") or {}).get("tokens") if isinstance(record.get("llm"), dict) else None
        if tokens:
            totals["calls"] += 1
            for key in ("in", "cached_in", "out", "reasoning"):
                totals[key] += int(tokens.get(key) or 0)
    price_in, _cached, price_out, price_from = prices(deployment)
    usage = {**totals, "cost": cost(totals, deployment) if totals["calls"] else 0.0,
             "currency": "USD", "price_in_per_1000": price_in, "price_out_per_1000": price_out,
             "price_from": price_from,
             "cost_per_page": round((cost(totals, deployment) or 0.0) / totals["calls"], 6) if totals["calls"] else None}
    result = {
        "chart_name": chart_name,
        "updated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "deployment": llm_judge.settings()["deployment"] or None,
        "images": images,
        "input": send if images else "text",
        "pages_marked": len(review_pages(votes)),
        "pages_reviewed": len(out_pages),
        "disagreements": sum(1 for r in out_pages.values() if r.get("agrees_with_rules") is False),
        "usage": usage,
        "pages": out_pages,
    }
    if not dry_run:
        (staging_dir(chart_name) / OUTPUT_FILE).write_text(json.dumps(result, indent=1), encoding="utf-8")
    return result


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Send blank / junk review_llm_bj pages to the LLM.")
    parser.add_argument("charts", nargs="+", help="chart names")
    parser.add_argument("--dry-run", action="store_true", help="list the pages, send nothing")
    parser.add_argument("--no-images", action="store_true", help="send the OCR text only (= --input text)")
    parser.add_argument("--input", choices=INPUTS, default="both",
                        help="both: OCR text and image (default); image: images only; text: OCR text only")
    parser.add_argument("--limit", type=int, default=None, help="at most N pages per chart")
    args = parser.parse_args(argv)
    grand = {"calls": 0, "in": 0, "out": 0, "cost": 0.0}
    for chart in args.charts:
        result = review_chart(chart, dry_run=args.dry_run, images=not args.no_images, limit=args.limit,
                              send=args.input)
        if result.get("error"):
            print(f"{chart}: {result['error']}")
            continue
        print(f"{chart}: {result['pages_reviewed']} of {result['pages_marked']} review_llm_bj page(s)"
              + ("" if args.dry_run else f", {result['disagreements']} where the LLM disagrees with the rules"))
        for name, record in result["pages"].items():
            llm = record["llm"]
            said = llm if isinstance(llm, str) else (llm.get("error") or
                                                    f"{llm['verdict']}{' / ' + llm['junk_kind'] if llm.get('junk_kind') else ''}"
                                                    f" ({llm['confidence']:.0%})")
            tokens = llm.get("tokens") if isinstance(llm, dict) else None
            spent = (f"  [{tokens['in']} in / {tokens['out']} out tokens, ${record.get('cost') or 0:.4f}]"
                     if tokens else "")
            print(f"  page {record['page_number']}: rules {record['rules']['decision']} ({record['rules']['rule']}) "
                  f"-> LLM {said}{spent}")
        usage = result.get("usage") or {}
        if usage.get("calls"):
            print(f"  usage: {usage['calls']} call(s), {usage['in']} prompt tokens ({usage['cached_in']} cached), "
                  f"{usage['out']} completion tokens ({usage['reasoning']} reasoning); cost ${usage['cost']:.4f} "
                  f"(${usage['cost_per_page']:.4f} a page; {usage['price_from']})")
            for key in ("calls", "in", "out"):
                grand[key] += usage[key]
            grand["cost"] += usage["cost"] or 0.0
    if len(args.charts) > 1 and grand["calls"]:
        print(f"all charts: {grand['calls']} call(s), {grand['in']} prompt / {grand['out']} completion tokens, "
              f"cost ${grand['cost']:.4f}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
