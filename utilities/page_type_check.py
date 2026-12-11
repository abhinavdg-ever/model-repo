"""Page type of local page images from two page-leaf models (older v1, newer v2) and the rules.

    core-pipeline/.venv/bin/python utilities/page_type_check.py <image or folder> [options]

Examples:
    core-pipeline/.venv/bin/python utilities/page_type_check.py ~/Desktop/page58.jpg
    core-pipeline/.venv/bin/python utilities/page_type_check.py ~/Desktop/chart_pages --csv out.csv
    core-pipeline/.venv/bin/python utilities/page_type_check.py page.jpg \\
        --v1 core-pipeline/models/page-family/page-leaf_before_2026-12-07 \\
        --v2 core-pipeline/models/page-family/page-leaf

For each page (.jpg / .jpeg / .png / .tif / .tiff; a folder is read in name order):
  1. Text: Tesseract, as the pipeline's ocr_prelim stage reads the page (the page model was
     trained on Tesseract text). --text-dir uses <stem>.txt files instead when they are there.
  2. Model v1 alone and model v2 alone: each model's top page types with its probability.
  3. Rules alone: the keyword canon (resources/canon/page_keywords.json) and the priority rules,
     no model -- what the pipeline decides when no model is installed.
  4. Pipeline decision with v1 and with v2: model + rules together (leaf.predict), the page type
     page_classification would store as Extracted, with its confidence and how it was decided.

No section headings are passed (they come from Docling / Azure OCR, which this does not run), so
a page whose type hangs on a heading can read differently from the chart run. Nothing is written
to the database. --csv writes one row per page.
"""
from __future__ import annotations

import argparse
import csv
import logging
import os
import sys
from pathlib import Path
from typing import Any, Optional

os.environ.setdefault("HF_HUB_DISABLE_PROGRESS_BARS", "1")
os.environ.setdefault("TRANSFORMERS_VERBOSITY", "error")

ROOT = Path(__file__).resolve().parents[1]
CORE = ROOT / "core-pipeline"
sys.path.insert(0, str(CORE))

IMAGES = {".jpg", ".jpeg", ".png", ".tif", ".tiff"}
DEFAULT_V1 = CORE / "models/page-family/page-leaf_before_2026-12-07"
DEFAULT_V2 = CORE / "models/page-family/page-leaf"
NO_MODEL_DIR = CORE / "models/page-family/__no_model__"


def pages(target: Path) -> list[Path]:
    if target.is_file():
        return [target]
    return sorted(p for p in target.iterdir() if p.suffix.lower() in IMAGES and not p.name.startswith("._"))


def ocr(image: Path, text_dir: Optional[Path]) -> str:
    if text_dir is not None and (text_dir / f"{image.stem}.txt").is_file():
        return (text_dir / f"{image.stem}.txt").read_text(encoding="utf-8")
    import pytesseract
    from PIL import Image

    from common.config import TESSERACT_CMD

    if TESSERACT_CMD:
        pytesseract.pytesseract.tesseract_cmd = TESSERACT_CMD
    with Image.open(image) as img:
        return pytesseract.image_to_string(img) or ""


_LOADED: dict[Path, tuple[Any, Any]] = {}
_CURRENT: list[Optional[Path]] = [None]


def use_model(folder: Path) -> None:
    """Point the page-leaf classifier at ``folder``: each folder's model is loaded once and kept."""
    from modules.page_classify import leaf

    if _CURRENT[0] is not None:
        _LOADED[_CURRENT[0]] = (leaf._loaded, leaf._failed)
    leaf.model_dir = lambda: folder  # noqa: E731 - leaf reads its folder through this function
    leaf._loaded, leaf._failed = _LOADED.get(folder, (None, None))
    _CURRENT[0] = folder


def model_top(text: str, folder: Path, k: int) -> tuple[list[tuple[str, float]], str]:
    """The model's own top-k page types with probabilities; (``[]``, why) when it cannot load."""
    from modules.page_classify import leaf

    use_model(folder)
    settings = leaf.leaf_canon.canon().settings
    side = leaf.model_side(text, int(settings["top_k"]), int(settings["per_l1"]))
    if side.source == leaf.NO_MODEL:
        return [], leaf._failed or "no model"
    top = sorted(side.probs.items(), key=lambda kv: kv[1], reverse=True)[:k]
    return [(path, round(p, 4)) for path, p in top], ""


def decision(text: str, folder: Path) -> dict[str, Any]:
    """leaf.predict with the model at ``folder`` (a missing folder: the rules alone)."""
    from modules.page_classify import leaf

    use_model(folder)
    result = leaf.predict(text)
    if result is None:
        return {"page_type": "(no text)", "confidence": None, "how": "", "codability": ""}
    detail = result.leaf or {}
    page_type = " / ".join(part for part in (result.l1, result.l2, result.l3) if part)
    return {
        "page_type": page_type,
        "confidence": result.page_type_confidence,
        "how": detail.get("how", ""),
        "codability": result.codeability,
        "rule": (detail.get("priority_rule") or {}).get("rule", "") if isinstance(detail.get("priority_rule"), dict) else "",
        "keyword_top": [(k["path"], k["score"]) for k in (detail.get("keyword_top") or [])[:3]],
    }


def fmt_top(top: list[tuple[str, float]]) -> str:
    return "; ".join(f"{path} {p:.0%}" for path, p in top)


def pct(value: Optional[float]) -> str:
    return f"{value:.0%}" if isinstance(value, (int, float)) else "-"


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("target", type=Path, help="a page image, or a folder of them")
    parser.add_argument("--v1", type=Path, default=DEFAULT_V1, help=f"older model folder (default {DEFAULT_V1.relative_to(ROOT)})")
    parser.add_argument("--v2", type=Path, default=DEFAULT_V2, help=f"newer model folder (default {DEFAULT_V2.relative_to(ROOT)})")
    parser.add_argument("--top", type=int, default=3, help="how many of each model's page types to show (default 3)")
    parser.add_argument("--text-dir", type=Path, help="read <stem>.txt from here instead of running Tesseract")
    parser.add_argument("--csv", type=Path, help="also write one row per page here")
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(message)s")
    target = args.target.expanduser()
    if not target.exists():
        parser.error(f"not found: {target}")
    images = pages(target)
    if not images:
        parser.error(f"no page images in {target}")
    for name, folder in (("v1", args.v1), ("v2", args.v2)):
        if not (folder / "heads.pt").is_file():
            print(f"warning: {name} folder {folder} has no heads.pt -- its columns will say why", file=sys.stderr)

    rows = []
    for image in images:
        text = ocr(image, args.text_dir)
        v1_top, v1_why = model_top(text, args.v1, args.top)
        v2_top, v2_why = model_top(text, args.v2, args.top)
        rules = decision(text, NO_MODEL_DIR)
        with_v1 = decision(text, args.v1)
        with_v2 = decision(text, args.v2)
        print(f"\n=== {image.name}  ({len(text.split())} words)")
        print(f"  Model v1 alone : {fmt_top(v1_top) or v1_why}")
        print(f"  Model v2 alone : {fmt_top(v2_top) or v2_why}")
        rule_note = f", priority rule {rules['rule']}" if rules.get("rule") else ""
        print(f"  Rules alone    : {rules['page_type']}  {pct(rules['confidence'])}  ({rules['codability']}{rule_note})")
        if rules.get("keyword_top"):
            print(f"                   keywords: " + "; ".join(f"{p} ({s})" for p, s in rules["keyword_top"]))
        for label, d in (("Pipeline w/ v1 ", with_v1), ("Pipeline w/ v2 ", with_v2)):
            print(f"  {label}: {d['page_type']}  {pct(d['confidence'])}  (how: {d['how']}, {d['codability']})")
        rows.append({
            "image": str(image), "words": len(text.split()),
            "v1_model_top": fmt_top(v1_top) or v1_why, "v2_model_top": fmt_top(v2_top) or v2_why,
            "rules_page_type": rules["page_type"], "rules_confidence": rules["confidence"],
            "rules_codability": rules["codability"], "rules_priority_rule": rules.get("rule", ""),
            "pipeline_v1_page_type": with_v1["page_type"], "pipeline_v1_confidence": with_v1["confidence"],
            "pipeline_v1_how": with_v1["how"],
            "pipeline_v2_page_type": with_v2["page_type"], "pipeline_v2_confidence": with_v2["confidence"],
            "pipeline_v2_how": with_v2["how"],
        })
    if args.csv:
        with args.csv.open("w", newline="", encoding="utf-8") as handle:
            writer = csv.DictWriter(handle, fieldnames=list(rows[0]))
            writer.writeheader()
            writer.writerows(rows)
        print(f"\nwrote {len(rows)} rows to {args.csv}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
