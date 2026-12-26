"""Stage: final OCR 2 (Azure Document Intelligence, prebuilt-read).

This is the only stage that costs money per page, so it is the one that most
needs the resume behaviour: a page already ``completed`` is never re-sent.

One ``DocumentIntelligenceClient`` is built per process and shared; v6 built a
new client (and a new TLS handshake) for every page.
"""
from __future__ import annotations

import json
import logging
import re
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Optional

from common.config import (
    AZURE_DI_CONNECTION_POOL_SIZE,
    AZURE_DI_FEATURES,
    AZURE_DI_MAX_CONCURRENT,
    AZURE_DOCUMENT_INTELLIGENCE_ENDPOINT,
    AZURE_DOCUMENT_INTELLIGENCE_KEY,
    AZURE_POLL_TIMEOUT_SECONDS,
    AZURE_RETRY_ATTEMPTS,
    AZURE_RETRY_BASE_DELAY,
    AZURE_RETRY_MAX_DELAY,
    STAGE_WORKERS,
    page_image_path,
)
from common.config import page_image_path
from common.db import (
    connect,
    get_ocr_texts,
    get_quality_map,
    page_type,
    set_quality_tag,
    upsert_ocr_result,
)
from common.db.paths import write_final2_json
from apps.worker.stages._support import (
    mark_completed,
    mark_failed,
    mark_processing,
    mark_skipped,
    stage_run,
)

logger = logging.getLogger(__name__)

STAGE = "ocr_final2"

_client_lock = threading.Lock()
_client: Any = None
_di_semaphore: Optional[threading.Semaphore] = None
_di_semaphore_lock = threading.Lock()


def _azure_configured() -> bool:
    return bool(
        AZURE_DOCUMENT_INTELLIGENCE_ENDPOINT and AZURE_DOCUMENT_INTELLIGENCE_KEY
    )


def _di_features() -> Optional[list[str]]:
    """Parse AZURE_DI_FEATURES into a list, or None when disabled."""
    raw = (AZURE_DI_FEATURES or "").strip()
    if not raw or raw in {"0", "false", "off", "none", "-"}:
        return None
    features = [p.strip() for p in raw.split(",") if p.strip()]
    return features or None


def _get_di_semaphore() -> threading.Semaphore:
    """Process-wide cap on concurrent DI analyzes across all in-flight charts."""
    global _di_semaphore
    if _di_semaphore is not None:
        return _di_semaphore
    with _di_semaphore_lock:
        if _di_semaphore is None:
            _di_semaphore = threading.Semaphore(max(1, AZURE_DI_MAX_CONCURRENT))
        return _di_semaphore


def _get_client() -> Any:
    global _client
    if _client is not None:
        return _client
    with _client_lock:
        if _client is None:
            from azure.ai.documentintelligence import DocumentIntelligenceClient
            from azure.core.credentials import AzureKeyCredential

            from common.azure_retry import azure_sdk_retry_kwargs

            _client = DocumentIntelligenceClient(
                endpoint=AZURE_DOCUMENT_INTELLIGENCE_ENDPOINT,
                credential=AzureKeyCredential(AZURE_DOCUMENT_INTELLIGENCE_KEY),
                **azure_sdk_retry_kwargs(
                    connection_pool_maxsize=AZURE_DI_CONNECTION_POOL_SIZE
                ),
            )
        return _client


def _barcode_dict(barcode: Any) -> dict[str, Any]:
    return {
        "kind": getattr(barcode, "kind", None),
        "value": getattr(barcode, "value", None),
        "confidence": getattr(barcode, "confidence", None),
    }


def _flatten_polygon(raw: Any) -> list[float]:
    """Azure DI polygon → flat ``[x1,y1,…,x4,y4]`` (pixels, top-left origin)."""
    if raw is None:
        return []
    out: list[float] = []
    if isinstance(raw, (list, tuple)):
        for item in raw:
            if hasattr(item, "x") and hasattr(item, "y"):
                out.extend([float(item.x), float(item.y)])
            else:
                try:
                    out.append(float(item))
                except (TypeError, ValueError):
                    return []
    return out if len(out) >= 8 and len(out) % 2 == 0 else []


def _polygon_bbox(polygon: list[float]) -> tuple[float, float, float, float] | None:
    if len(polygon) < 8:
        return None
    xs = polygon[0::2]
    ys = polygon[1::2]
    return min(xs), min(ys), max(xs), max(ys)


def _css_norm_topleft(
    l: float, t: float, r: float, b: float, page_w: float, page_h: float
) -> dict[str, float] | None:
    """Azure Read coordinates are top-left pixel space → CSS fractions 0–1."""
    if page_w <= 0 or page_h <= 0:
        return None

    def clip(v: float) -> float:
        return max(0.0, min(1.0, float(v)))

    left = min(l, r)
    right = max(l, r)
    top = min(t, b)
    bottom = max(t, b)
    return {
        "left": round(clip(left / page_w), 5),
        "top": round(clip(top / page_h), 5),
        "width": round(clip((right - left) / page_w), 5),
        "height": round(clip((bottom - top) / page_h), 5),
    }


def _line_dict(line: Any) -> dict[str, Any]:
    content = getattr(line, "content", None)
    if content is None and isinstance(line, dict):
        content = line.get("content")
    polygon = _flatten_polygon(
        getattr(line, "polygon", None)
        if not isinstance(line, dict)
        else line.get("polygon")
    )
    return {
        "content": str(content or ""),
        "polygon": polygon,
    }


def _word_dict(word: Any) -> dict[str, Any]:
    content = getattr(word, "content", None)
    if content is None and isinstance(word, dict):
        content = word.get("content")
    conf = getattr(word, "confidence", None)
    if conf is None and isinstance(word, dict):
        conf = word.get("confidence")
    polygon = _flatten_polygon(
        getattr(word, "polygon", None)
        if not isinstance(word, dict)
        else word.get("polygon")
    )
    return {
        "content": str(content or ""),
        "confidence": conf,
        "polygon": polygon,
    }


def candidates_from_lines(
    lines: list[dict[str, Any]],
    *,
    page_w: float,
    page_h: float,
    unit: str | None = None,
    image_size: tuple[float, float] | None = None,
) -> list[dict[str, Any]]:
    """OCR lines → raw header candidates (no canon filter).

    Every non-empty line is a candidate. Maps OCR coords → image pixels via
    ``scale = image / page``, then stores fractions of the image. The
    ``section_headers`` stage filters these against the canon list.
    """
    iw = ih = 0.0
    if image_size:
        iw, ih = image_size
    use_w = iw if iw > 0 else page_w
    use_h = ih if ih > 0 else page_h
    sx = (iw / page_w) if (iw > 0 and page_w > 0) else 1.0
    sy = (ih / page_h) if (ih > 0 and page_h > 0) else 1.0

    candidates: list[dict[str, Any]] = []
    seen: set[str] = set()
    for line in lines:
        text = str(line.get("content") or "").strip()
        if not text:
            continue
        key = re.sub(r"\s+", " ", text).casefold()
        if key in seen:
            continue
        seen.add(key)
        polygon = list(line.get("polygon") or [])
        box = _polygon_bbox(polygon)
        norm = None
        bbox: list[float] = []
        if box is not None:
            l, t, r, b = box
            l, t, r, b = l * sx, t * sy, r * sx, b * sy
            bbox = [round(l, 2), round(t, 2), round(r, 2), round(b, 2)]
            norm = _css_norm_topleft(l, t, r, b, use_w, use_h)
        candidates.append(
            {
                "text": text,
                "level": 2,
                "bbox": bbox,
                "polygon": polygon,
                "page_width": use_w or None,
                "page_height": use_h or None,
                "unit": "pixel" if iw > 0 else unit,
                "coord_origin": "TOPLEFT",
                "norm": norm,
            }
        )
    return candidates


def _section_headers_from_lines(
    lines: list[dict[str, Any]],
    *,
    page_w: float,
    page_h: float,
    unit: str | None = None,
    image_size: tuple[float, float] | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """OCR lines → ``(candidates, filtered section_headers)``.

    Filtering is best-effort here so Final2 JSON is usable before the
    standalone ``section_headers`` stage runs; that stage re-derives from
    candidates / ``pagesMeta`` when the canon list changes.
    """
    candidates = candidates_from_lines(
        lines,
        page_w=page_w,
        page_h=page_h,
        unit=unit,
        image_size=image_size,
    )
    try:
        from modules.ocr.section_headers_io import apply_header_filter

        return candidates, apply_header_filter(candidates, use_minilm=False)
    except Exception:
        return candidates, []


def _page_meta(page: Any) -> dict[str, Any]:
    lines_raw = getattr(page, "lines", None) or []
    words_raw = getattr(page, "words", None) or []
    barcodes = getattr(page, "barcodes", None) or []
    width = getattr(page, "width", None)
    height = getattr(page, "height", None)
    unit = getattr(page, "unit", None)
    if unit is not None and hasattr(unit, "value"):
        unit = getattr(unit, "value", unit)
    lines = [_line_dict(ln) for ln in lines_raw]
    # Words carry polygons too — useful for precise boxes, but large. Keep them.
    words = [_word_dict(w) for w in words_raw]
    return {
        "pageNumber": getattr(page, "page_number", None),
        "angle": getattr(page, "angle", None),
        "width": width,
        "height": height,
        "unit": str(unit) if unit is not None else None,
        "lineCount": len(lines),
        "wordCount": len(words),
        "lines": lines,
        "words": words,
        "barcodes": [_barcode_dict(b) for b in barcodes],
    }


def _languages_meta(result: Any) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for lang in getattr(result, "languages", None) or []:
        out.append(
            {
                "locale": getattr(lang, "locale", None),
                "confidence": getattr(lang, "confidence", None),
            }
        )
    return out


def _ocr_azure(image_path: Path) -> dict[str, Any]:
    from common.azure_retry import call_with_retry

    features = _di_features()

    def _image_size() -> tuple[float, float] | None:
        try:
            from PIL import Image

            with Image.open(image_path) as im:
                w, h = im.size
                if w > 0 and h > 0:
                    return float(w), float(h)
        except Exception:
            return None
        return None

    def _call() -> dict[str, Any]:
        client = _get_client()
        kwargs: dict[str, Any] = {
            "content_type": "application/octet-stream",
        }
        if features:
            kwargs["features"] = features
        with image_path.open("rb") as fh:
            poller = client.begin_analyze_document(
                "prebuilt-read", body=fh, **kwargs
            )
        result = poller.result(timeout=AZURE_POLL_TIMEOUT_SECONDS)
        pages_meta = [
            _page_meta(p) for p in (getattr(result, "pages", None) or [])
        ]
        image_size = _image_size()
        section_headers: list[dict[str, Any]] = []
        section_header_candidates: list[dict[str, Any]] = []
        for meta in pages_meta:
            try:
                pw = float(meta.get("width") or 0)
                ph = float(meta.get("height") or 0)
            except (TypeError, ValueError):
                pw = ph = 0.0
            unit = meta.get("unit")
            if unit is not None and hasattr(unit, "value"):
                unit = getattr(unit, "value", unit)
            cands, kept = _section_headers_from_lines(
                list(meta.get("lines") or []),
                page_w=pw,
                page_h=ph,
                unit=str(unit) if unit is not None else None,
                image_size=image_size,
            )
            section_header_candidates.extend(cands)
            section_headers.extend(kept)
        return {
            "content": getattr(result, "content", None) or "",
            "pages_meta": pages_meta,
            "section_header_candidates": section_header_candidates,
            "section_headers": section_headers,
            "languages": _languages_meta(result),
            "features": features or [],
        }

    with _get_di_semaphore():
        return call_with_retry(
            _call,
            attempts=AZURE_RETRY_ATTEMPTS,
            base_delay=AZURE_RETRY_BASE_DELAY,
            max_delay=AZURE_RETRY_MAX_DELAY,
            label=f"azure.di:{image_path.name}",
        )


def _ocr_one(args: tuple[dict[str, Any], Path, bool]) -> dict[str, Any]:
    page, image_path, use_azure = args
    out: dict[str, Any] = {
        "page_id": page["id"],
        "page_name": page["page_name"],
        "page_number": page.get("page_number"),
        "content": "",
        "pages_meta": [],
        "section_header_candidates": [],
        "section_headers": [],
        "languages": [],
        "features": [],
        "error": "",
        "engine": "azure" if use_azure else "fallback",
        # True only when Azure analysed the page (a billed call): the run's Doc Intel count.
        "sent": False,
    }
    try:
        if use_azure and image_path.is_file():
            extracted = _ocr_azure(image_path)
            out["content"] = extracted.get("content") or ""
            out["pages_meta"] = extracted.get("pages_meta") or []
            out["section_header_candidates"] = (
                extracted.get("section_header_candidates") or []
            )
            out["section_headers"] = extracted.get("section_headers") or []
            out["languages"] = extracted.get("languages") or []
            out["features"] = extracted.get("features") or []
            out["sent"] = True
            return out
        if use_azure:
            logger.warning("Final2: no page image for %s, not sent to Azure", page["page_name"])
        out["content"] = ""
    except Exception as exc:
        logger.exception("Final2 OCR failed for %s", page["page_name"])
        out["error"] = str(exc)
    return out


def _docling_content(raw: str) -> str:
    try:
        parsed = json.loads(raw)
    except (ValueError, TypeError):
        return raw
    return str(parsed.get("content") or "") if isinstance(parsed, dict) else str(parsed)


def _docling_edges(raw: str) -> Optional[dict[str, str]]:
    """Docling's top / bottom row check against Tesseract (stage 4, modules/ocr/edge_check.py)."""
    try:
        parsed = json.loads(raw)
    except (ValueError, TypeError):
        return None
    edges = parsed.get("edge_check") if isinstance(parsed, dict) else None
    return edges if isinstance(edges, dict) else None


ROUTING_CSV_COLUMNS = [
    "chart_name", "page_name", "row", "type", "hw_pct", "quality", "tesseract", "docling",
    "overlap_ocr", "overlap_3", "final_quality", "doc_intel", "final_ocr", "edge_top", "edge_bottom",
]


def _detail(row: dict[str, Any]) -> dict[str, Any]:
    detail = row.get("quality_detail") or {}
    if isinstance(detail, str):
        detail = json.loads(detail or "{}")
    return dict(detail)


def _stage1_grade(row: dict[str, Any], detail: dict[str, Any]) -> Optional[str]:
    """The grade stage 1 measured: a re-run starts from it, so a page is never re-graded twice."""
    for key in ("routing", "ocr_overlap"):
        before = detail.get(key) or {}
        if "quality_before" in before:
            return before["quality_before"]
        if "tag_before" in before:
            return before["tag_before"]
    return row.get("quality_tag")


def _edge_checked(conn: Any, chart_id: int, page_id: int, raw: Optional[str], tesseract: Optional[str],
                  quality_row: Optional[dict[str, Any]]) -> Optional[str]:
    """The Docling JSON with its edge check done (modules/ocr/edge_check.py), stored, when it
    had none (Docling text from a run before the check, reused by skip_ocr); else None."""
    from apps.worker.stages._support import unwrap_ocr_content
    from common.db import page_blocks_prelim
    from modules.ocr.edge_check import check as edge_check, fix_text

    try:
        page_doc = json.loads(raw or "")
    except (ValueError, TypeError):
        return None
    if not isinstance(page_doc, dict) or (isinstance(page_doc.get("edge_check"), dict) and "spacing_fixed" in page_doc):
        return None
    tess = unwrap_ocr_content(tesseract)
    content = str(page_doc.get("content") or "")
    if not tess.strip() or not content.strip() or page_blocks_prelim(quality_row):
        return None
    if not isinstance(page_doc.get("edge_check"), dict):
        fixed, edges = edge_check(content, tess)
        page_doc["edge_check"] = edges
        if fixed != content:
            page_doc["content"] = fixed
            page_doc["markdown"] = fix_text(str(page_doc.get("markdown") or content), tess)
    # 2026-12-06 (user): the spacing-only fix, on Docling text an earlier run made too.
    from modules.ocr.edge_check import spacing_fix

    spaced, n = spacing_fix(str(page_doc["content"]), tess)
    page_doc["spacing_fixed"] = n
    if n:
        page_doc["content"] = spaced
        page_doc["markdown"] = spacing_fix(str(page_doc.get("markdown") or spaced), tess)[0]
    new_raw = json.dumps(page_doc)
    upsert_ocr_result(conn, chart_id=chart_id, page_id=page_id, ocr_type="docling", raw_text=new_raw)
    return new_raw


def route_pages(conn: Any, chart_id: int) -> dict[int, dict[str, Any]]:
    """Every page's row of the Azure rule (modules/ocr/routing.py), before Doc Intel. Stores the
    Final Quality (provisional for row 4) and quality_detail.routing."""
    from modules.ocr.routing import route

    docling = get_ocr_texts(conn, chart_id, "docling")
    tesseract = get_ocr_texts(conn, chart_id, "tesseract")
    decisions: dict[int, dict[str, Any]] = {}
    for page_id, row in get_quality_map(conn, chart_id).items():
        # 2026-11-20 (user): Docling text an earlier run made (Reuse OCR) never had its first /
        # last row checked against Tesseract: check it now, and store the fixed text.
        fixed_raw = _edge_checked(conn, chart_id, page_id, docling.get(page_id), tesseract.get(page_id), row)
        if fixed_raw is not None:
            docling[page_id] = fixed_raw
        detail = _detail(row)
        grade = _stage1_grade(row, detail)
        decision = route(
            row, quality=grade,
            docling=_docling_content(docling.get(page_id) or ""), tesseract=tesseract.get(page_id),
            edges=_docling_edges(docling.get(page_id) or ""),
        )
        decisions[page_id] = decision
        _store_route(conn, page_id, row, detail, decision)
    return decisions


def _store_route(conn: Any, page_id: int, row: dict[str, Any], detail: dict[str, Any],
                 decision: dict[str, Any]) -> None:
    from modules.ocr.routing import BLANK_ROW

    review = row.get("review_required")
    before = (detail.get("routing") or {}).get("review_required_before", review)
    final = decision.get("final_quality")
    new_review = True if final == "low" and page_type(row) != "blank" and decision["row"] != BLANK_ROW else before
    detail.pop("ocr_overlap", None)
    # Readability (2026-11-29, user: the rules R0-R6 are the only logic; docs/specials/
    # READABILITY_V2_LOGIC.md). Before Doc Intel (route_pages) there is no profile yet: nothing is
    # set, and the after-Doc-Intel pass writes it.
    extra: dict[str, Any] = {}
    v2 = decision.get("readability") or {}
    if "rule" in v2:
        decision["is_readable"], decision["readability_why"] = v2["is_readable"], v2["reason"]
        extra = {"readability_score": v2.get("score"), "readability_confidence": v2.get("confidence"),
                 "readability_rule": v2.get("rule"), "readability_review_required": v2.get("review")}
    detail["routing"] = {**{k: v for k, v in decision.items()}, "review_required_before": before}
    # 2026-12-06 (user; Overview stage 1): a grade flip (a match-rate downgrade, a Low page raised
    # after Azure) caps the score into the new band; the analyzer's raw score stays in the detail.
    from modules.image_preprocess.quality_label_postprocess import score_in_band

    raw = detail.get("raw_quality_score", row.get("quality_score"))
    detail.setdefault("raw_quality_score", raw)
    score = score_in_band(None if raw is None else float(raw), final)
    set_quality_tag(conn, page_id=page_id, quality_tag=final, quality_detail=detail,
                    review_required=new_review, is_readable=decision.get("is_readable"), readability=extra,
                    quality_score=None if score is None else round(score, 4))


def _routing_csv(chart_name: str, pages: list[dict[str, Any]], decisions: dict[int, dict[str, Any]],
                 texts: dict[str, dict[int, str]]) -> Path:
    """<chart>_ocr_routing.csv: one row per page, rebuilt from this run's decisions."""
    import csv

    from common.config import imaging_dir

    out = imaging_dir(chart_name) / f"{chart_name}_ocr_routing.csv"
    out.parent.mkdir(parents=True, exist_ok=True)
    yes = lambda v: "Yes" if v else "No"  # noqa: E731
    pct = lambda v: "" if v is None else f"{float(v) * 100:.0f}%"  # noqa: E731
    with open(out, "w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=ROUTING_CSV_COLUMNS)
        writer.writeheader()
        for page in pages:
            d = decisions.get(page["id"])
            if d is None:
                continue
            writer.writerow({
                "chart_name": chart_name, "page_name": page["page_name"], "row": d["row"],
                "type": d["type"], "hw_pct": "" if d.get("hw_pct") is None else f"{d['hw_pct']:.0f}%",
                "quality": (d.get("quality_before") or "").capitalize(),
                "tesseract": yes((texts["tesseract"].get(page["id"]) or "").strip()),
                "docling": yes(_docling_content(texts["docling"].get(page["id"]) or "").strip()),
                "overlap_ocr": pct(d.get("overlap")), "overlap_3": pct(d.get("overlap_3")),
                "final_quality": (d.get("final_quality") or "").capitalize(),
                "doc_intel": yes(d.get("docintel")), "final_ocr": d.get("final_ocr", ""),
                "edge_top": (d.get("edges") or {}).get("top", ""), "edge_bottom": (d.get("edges") or {}).get("bottom", ""),
            })
    return out


def _write_readability(conn: Any, chart_id: int, by_id: dict[int, dict[str, Any]], cases: dict[int, dict[str, Any]],
                       answers: dict[int, dict[str, Any]], decisions: dict[int, dict[str, Any]],
                       quality: dict[int, dict[str, Any]], rows: list[dict[str, Any]]) -> int:
    """Store the readability LLM's answers (and clear an earlier run's on a page not asked); add the
    staging rows. Returns how many pages the LLM changed."""
    from common import llm_checks
    from common.db import set_readability_llm
    from modules.ocr import readability_llm

    changed = 0
    for pid, page in by_id.items():
        q = quality.get(pid) or {}
        old = _detail(q).get("readability_llm") if q else None
        v2 = (decisions.get(pid) or {}).get("readability") or {}
        if pid not in answers:
            if isinstance(old, dict) and old.get("method"):
                set_readability_llm(conn, chart_id=chart_id, page_id=pid, value={})
            if pid in cases:
                rows.append(llm_checks.row("ocr_final2", page, "readability",
                                           case=cases[pid].get("code") or readability_llm.CODE, sent=False,
                                           not_sent_why="LLM_READABILITY off or not configured",
                                           extracted={"readable": v2.get("is_readable"), "rule": v2.get("rule")}))
            continue
        got = answers[pid]
        value = readability_llm.checked(got.get("json")) if "error" not in got else None
        if value is not None:
            value.update(model=got.get("model"), prompt_version=got.get("prompt_version"))
            set_readability_llm(conn, chart_id=chart_id, page_id=pid, value=value)
            changed += 0 if value["is_readable"] == v2.get("is_readable") else 1
        else:
            # 2026-12-12 (user): kept as sent-but-not-used, so Final (LLM) can show the field was asked.
            set_readability_llm(conn, chart_id=chart_id, page_id=pid, value={
                "method": "rejected", "error": str(got.get("error") or "answer not usable")[:200],
                "model": got.get("model"), "prompt_version": got.get("prompt_version")})
        rows.append(llm_checks.row(
            "ocr_final2", page, "readability", case=cases[pid].get("code") or readability_llm.CODE, sent=True,
            answer=got,
            extracted={"readable": v2.get("is_readable"), "rule": v2.get("rule"),
                       "match": cases[pid].get("match"), "edge": cases[pid].get("edge")},
            kept=None if value is None else {"readable": value["is_readable"], "cause": value["cause"]},
            method="llm" if value else "rejected", confidence=None if value is None else value["confidence"],
            agrees=None if value is None else value["is_readable"] == v2.get("is_readable"),
            error=None if value is not None else (got.get("error") or "answer not usable (no readable true / false)")))
    return changed


def _ask_readability(chart_id: int, chart_name: str, pages: list[dict[str, Any]],
                     decisions: dict[int, dict[str, Any]], quality: dict[int, dict[str, Any]]) -> dict[str, int]:
    """The readability LLM on this chart's unsure pages, in the stage (2026-12-12, user; overhaul doc
    stage 2): 20-50% match or a broken edge. Each answer goes to ``quality_detail.readability_llm``; a
    page not asked this run has an earlier answer cleared. Rows in staging/llm_checks.csv."""
    from common import llm_checks, llm_flags
    from modules.ocr import readability_llm

    llm_flags.record(chart_name, "readability", {}, {})  # the old LLM stage's Q1 rows (asked here now)
    by_id = {p["id"]: p for p in pages}
    cases: dict[int, dict[str, Any]] = {}
    for page_id, decision in decisions.items():
        v2 = decision.get("readability") or {}
        if page_id in by_id and "rule" in v2:
            found = readability_llm.needs_llm(v2.get("profile") or {}, v2, decision.get("edges"), decision.get("hw_pct"))
            if found:
                cases[page_id] = found
    on = readability_llm.ready()
    answers: dict[int, dict[str, Any]] = {}
    if on and cases:
        # 2026-12-19 (user; LLM design stage 4): the scenario registry's prompts, the chart's pages batched.
        answers = readability_llm.ask_all(chart_id, chart_name, by_id, cases,
                                          {pid: (decisions[pid].get("readability") or {}).get("profile") or {}
                                           for pid in cases})
    rows, changed = [], 0
    with connect() as conn:
        changed = _write_readability(conn, chart_id, by_id, cases, answers, decisions, quality, rows)
    llm_checks.record(chart_name, "ocr_final2", rows)
    from common import llm_usage

    llm_usage.record(chart_name, readability_llm.MODULE, "ocr_final2", llm_checks.usage_rows(rows, readability_llm.MODULE, "ocr_final2"))
    if cases:
        logger.info("readability LLM: %d page(s) unsure (20-50%% match or a broken edge), %d asked, %d changed%s",
                    len(cases), len(answers), changed, "" if on else " (LLM_READABILITY off)")
    return {"cases": len(cases), "asked": len(answers), "changed": changed}


def finish_readability(chart_id: int, chart_name: str, pages: list[dict[str, Any]],
                       decisions: dict[int, dict[str, Any]], stored: dict[int, Any]) -> tuple[dict[str, Any], dict[str, int]]:
    """After Doc Intel: each page's Final Quality, readability profile and rule (stored in
    quality_detail.routing), staging/readability.json, then the readability LLM. No Azure call, so a
    skip_ocr rerun runs it too (``readability_only``). Returns (the engines' texts, the LLM counts)."""
    # Row 4 (and every page Doc Intel read): Final Quality from the engines' overlap, now that Doc Intel ran.
    from modules.ocr.routing import after_docintel, final_ocr

    with connect() as conn:
        texts = {"docling": get_ocr_texts(conn, chart_id, "docling"),
                 "tesseract": get_ocr_texts(conn, chart_id, "tesseract")}
        quality = get_quality_map(conn, chart_id)
        from modules.ocr import readability as readability_mod
        from modules.ocr.routing import final_match_rate as _final_match_rate

        names = {p["id"]: p["page_name"] for p in pages}
        for page_id, decision in list(decisions.items()):
            azure = _docling_content(stored.get(page_id) or "")
            docling = _docling_content(texts["docling"].get(page_id) or "")
            decision = after_docintel(decision, [texts["tesseract"].get(page_id), docling, azure])
            decision["final_ocr"] = final_ocr(decision, bool(azure.strip()), bool(docling.strip()))
            # Readability (2026-11-28, user; docs/specials/READABILITY_V2_LOGIC.md): the profile
            # and R1-R6 on the best text (R0 blank applied in imaging_final).
            q = quality.get(page_id) or {}
            detail_q = _detail(q) if q else {}
            image_path = page_image_path(chart_name, names.get(page_id, "")) if page_id in names else None
            try:
                # 2026-12-05 (user): text cut at the page edge, beside R1-R6 (E1).
                from modules.ocr.edge_cut import measure_page

                edge = measure_page(azure_raw=stored.get(page_id), docling_raw=texts["docling"].get(page_id),
                                    image_path=image_path)
                prof = readability_mod.profile(
                    texts={"azuredocintel": azure, "docling": docling,
                           "tesseract": texts["tesseract"].get(page_id)},
                    azure_raw=stored.get(page_id), is_visible=q.get("is_visible"),
                    visibility_conf=(detail_q.get("confidences") or {}).get("visibility"),
                    final_quality=decision.get("final_quality"), match_rate=_final_match_rate(decision),
                    handwritten_pct=q.get("handwritten_area_pct"),
                    image_path=image_path, edge_cut=edge)
                decision["readability"] = {**readability_mod.decide_v2(prof), "profile": prof}
            except Exception as exc:  # noqa: BLE001 - readability must never stop the stage
                decision["readability"] = {"error": f"{type(exc).__name__}: {str(exc)[:200]}"}
            decisions[page_id] = decision
            row = quality.get(page_id)
            if row is not None:
                _store_route(conn, page_id, row, _detail(row), decision)
        # 2026-11-29 (user): staging/readability.json, one plain-English row per page.
        try:
            readability_mod.write_staging(chart_name, pages, decisions, get_quality_map(conn, chart_id))
        except Exception as exc:  # noqa: BLE001 - a debugging file must never stop the stage
            logger.warning("staging/readability.json not written: %s", exc)
    # 2026-12-12 (user; overhaul doc stage 2): the readability LLM inside this stage, no budget --
    # 20-50% match and every broken edge (modules/ocr/readability_llm.py). Asked with no database
    # connection open; the answers are written after.
    llm_readability = _ask_readability(chart_id, chart_name, pages, decisions, quality)
    return texts, llm_readability


def readability_only(chart_id: int, chart_name: str, pages: list[dict[str, Any]]) -> dict[str, int]:
    """2026-12-12 (user: "rerun is not running all LLM"): a skip_ocr rerun skips this stage, and the
    quality refresh before it rewrites quality_detail -- so the routing, the readability rule and the
    readability LLM were never redone. Rebuilds them from the stored OCR, no Azure call."""
    with connect() as conn:
        decisions = route_pages(conn, chart_id)
        stored = get_ocr_texts(conn, chart_id, "azuredocintel")
    _texts, llm_readability = finish_readability(chart_id, chart_name, pages, decisions, stored)
    return llm_readability


def run(chart_id: int, *, force: bool = False) -> dict[str, Any]:
    use_azure = _azure_configured()
    if not use_azure:
        logger.warning(
            "Azure Document Intelligence is not configured. Final2 will produce no "
            "text; handwritten pages therefore get no blank/junk verdict in pass 2 "
            "and member/DOS fall back to final1/prelim text."
        )

    with stage_run(chart_id, STAGE, force=force) as ctx:
        with connect() as conn:
            # 2026-12-06 (user; Overview stage 4): the Azure rule alone decides. Blank / junk
            # pass 1 no longer keeps a page from Azure; a page with no ink (row 0) is not sent.
            from modules.ocr.routing import BLANK_ROW

            decisions = route_pages(conn, chart_id)
            no_ink = {pid for pid, d in decisions.items() if d["row"] == BLANK_ROW}
            hq_printed = {pid for pid, d in decisions.items() if not d["docintel"]} - no_ink
            mark_skipped(conn, ctx, sorted(no_ink & ctx.todo), "no_ink")
            # Rows 1 and 2: the Docling (Final OCR 1) text is kept -- skip the billed Azure call.
            mark_skipped(conn, ctx, sorted(hq_printed & ctx.todo), "high_quality_printed")

            todo = [p for p in ctx.pages if p["id"] in ctx.todo]
            for page in todo:
                mark_processing(conn, ctx, page["id"])

        def write_page(conn: Any, item: dict[str, Any]) -> None:
            if item["error"]:
                mark_failed(
                    conn, ctx, item["page_id"], item["error"], item["page_name"]
                )
                return
            page_doc = {
                "pageNumber": item["page_number"],
                "fileName": item["page_name"],
                "content": item["content"],
                "pagesMeta": item["pages_meta"],
                "section_header_candidates": item.get("section_header_candidates")
                or [],
                "section_headers": item.get("section_headers") or [],
                "languages": item.get("languages") or [],
                "features": item.get("features") or [],
                # 2026-11-28 (user): True only when Azure analysed the page. An empty row
                # (Azure not configured, no image) is owed Doc Intel on a skip_ocr re-run.
                "sent": bool(item.get("sent")),
            }
            upsert_ocr_result(
                conn,
                chart_id=chart_id,
                page_id=item["page_id"],
                ocr_type="azuredocintel",
                raw_text=json.dumps(page_doc),
            )
            mark_completed(conn, ctx, item["page_id"])

        # 2026-12-26 (memory): each page is written as it comes back (in page order) and dropped; only its
        # id / sent / error are kept for the summary (was every page's Azure layout until the last page).
        results: list[dict[str, Any]] = []
        if todo:
            # Azure DI is a network call, so more workers than CPUs is fine —
            # but the service throttles, so this stays on the same dial.
            workers = max(1, min(STAGE_WORKERS, len(todo)))
            logger.info("Final2 Azure DI workers=%d", workers)
            with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="page") as pool:
                for item in pool.map(
                    _ocr_one,
                    [(p, page_image_path(ctx.chart_name, p["page_name"]), use_azure)
                     for p in todo],
                ):
                    with connect() as conn:
                        write_page(conn, item)
                    results.append({"page_id": item["page_id"], "sent": item.get("sent"),
                                    "error": item.get("error")})
                    del item

        with connect() as conn:
            stored = get_ocr_texts(conn, chart_id, "azuredocintel")

        # Rebuild the combined JSON from the database, covering every page.
        # HQ-printed / blank-junk skips are stamped so review-ui can explain why.
        # 2026-12-26 (memory): one page at a time -- parsed, written, dropped (was every page in one list,
        # then one json.dumps of the whole chart).
        def out_pages():
            for page in ctx.pages:
                raw = stored.get(page["id"])
                content = ""
                pages_meta: list[Any] = []
                languages: list[Any] = []
                section_headers: list[Any] = []
                section_header_candidates: list[Any] = []
                if raw:
                    try:
                        parsed = json.loads(raw)
                        content = str(parsed.get("content") or "")
                        pages_meta = list(parsed.get("pagesMeta") or [])
                        languages = list(parsed.get("languages") or [])
                        section_headers = list(
                            parsed.get("section_headers")
                            or parsed.get("sectionHeaders")
                            or []
                        )
                        section_header_candidates = list(
                            parsed.get("section_header_candidates")
                            or parsed.get("sectionHeaderCandidates")
                            or []
                        )
                    except (ValueError, AttributeError, TypeError):
                        content = raw
                entry: dict[str, Any] = {
                    "pageNumber": page.get("page_number"),
                    "fileName": page["page_name"],
                    "content": content,
                    "pagesMeta": pages_meta,
                    "section_header_candidates": section_header_candidates,
                    "section_headers": section_headers,
                    "languages": languages,
                }
                if not str(content or "").strip():
                    if page["id"] in no_ink:
                        entry["skippedReason"] = "no_ink"
                    elif page["id"] in hq_printed:
                        entry["skippedReason"] = "high_quality_printed"
                yield entry

        out = write_final2_json(ctx.chart_name, out_pages(), page_count=len(ctx.pages))

        azure_page_ids = sorted(int(item["page_id"]) for item in results if item.get("sent"))
        azure_pages = len(azure_page_ids)
        azure_failed = sum(1 for item in results if item.get("error"))

        from collections import Counter

        texts, llm_readability = finish_readability(chart_id, ctx.chart_name, ctx.pages, decisions, stored)
        by_row = Counter(d["row"] for d in decisions.values())
        logger.info(
            "Final2: Doc Intel %d page(s) sent (%d failed); %d page(s) routed to Doc Intel, "
            "%d not (rows 1 / 2), %d no ink (row 0); %d page(s) in the chart",
            azure_pages, azure_failed, sum(1 for d in decisions.values() if d["docintel"]),
            len(hq_printed), len(no_ink), len(ctx.pages),
        )
        logger.info("Final2 routing rows: %s",
                    ", ".join(f"row {r}={n}" for r, n in sorted(by_row.items())) or "none")
        try:
            routing_csv = str(_routing_csv(ctx.chart_name, ctx.pages, decisions, texts))
        except OSError as exc:
            logger.warning("Final2: routing CSV not written: %s", exc)
            routing_csv = ""
        return {
            "chart_id": chart_id,
            "ocr_path": str(out),
            "used_azure": use_azure,
            "pages_done": ctx.done,
            # Pages Azure analysed (billed): what run_stats / run_usage count.
            "azure_pages": azure_pages,
            # 2026-12-06 (user): which pages, for page_usage (apps/worker/usage.py).
            "azure_page_ids": azure_page_ids,
            "azure_failed": azure_failed,
            "routing_rows": {str(r): n for r, n in sorted(by_row.items())},
            "routing_csv": routing_csv,
            "readability_llm": llm_readability,
            "skipped": ctx.skipped,
            "errors": ctx.errors,
        }
