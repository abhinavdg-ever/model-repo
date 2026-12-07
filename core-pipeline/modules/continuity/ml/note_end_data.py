"""Build the note-end training table (2026-12-07).

Reads the labelled note documents (``note_sections_photo.csv``: one row per page of each note document,
``is_note_end`` = the page the provider signs the note on) and the page text (page classification's
``training_data.jsonl``, keyed by image), and writes one row per page with ``note_end.features`` plus the
label and the rules' pick. training/continuity/note-end-model/train.py reads the table; it never
imports this package. Page text is read, never written: the table holds features only.

    python -m modules.continuity.ml.note_end_data \\
        --labels <Training>/segmentation_training_data/continuity/note_sections_photo.csv \\
        --text <Training>/processed/training_data.jsonl --out <dir>/note_end_table.csv
"""
from __future__ import annotations

import argparse
import csv
import json
from pathlib import Path

from modules.continuity import pn_sections
from modules.continuity.ml import note_end
from modules.continuity.ml.rules_score import page_input

META = ("chart_id", "doc_id", "family", "split", "page_index", "image", "label", "section", "unsure",
        "page_mixed", "rule_reason")


def build(labels: Path, text_path: Path, out: Path) -> dict:
    with labels.open(encoding="utf-8", newline="") as f:
        rows = list(csv.DictReader(f))
    images = {r["image"] for r in rows}
    texts: dict[str, dict] = {}
    with text_path.open(encoding="utf-8") as f:
        for line in f:
            rec = json.loads(line)
            if rec.get("image") in images:
                texts[rec["image"]] = {"text": rec.get("text") or "", "L1": rec.get("L1") or "", "L2": rec.get("L2") or ""}
    docs: dict[str, list[dict]] = {}
    for r in rows:
        docs.setdefault(r["doc_id"], []).append(r)
    written, missing = [], 0
    for doc_id, pages in docs.items():
        pages.sort(key=lambda r: int(r["position"]))
        inputs = []
        for k, r in enumerate(pages):
            t = texts.get(r["image"])
            missing += t is None
            t = t or {"text": "", "L1": "", "L2": ""}
            inputs.append(page_input(k, r["image"], t["text"], t["L1"], t["L2"]))
        _k, reason = pn_sections.note_end(inputs)
        for r, feats in zip(pages, note_end.features(inputs)):
            written.append({
                "chart_id": r["chart_id"], "doc_id": doc_id, "family": r["family"], "split": r["split"],
                "page_index": r["page_index"], "image": r["image"], "label": int(r["is_note_end"]),
                "section": r["section"], "unsure": r["unsure"], "page_mixed": r["page_mixed"], "rule_reason": reason,
                **feats,
            })
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(META) + list(note_end.FEATURES))
        w.writeheader()
        w.writerows(written)
    info = {"documents": len(docs), "pages": len(written), "pages_without_text": missing,
            "note_ends": sum(r["label"] for r in written), "features": list(note_end.FEATURES)}
    out.with_suffix(".json").write_text(json.dumps(info, indent=2), encoding="utf-8")
    return info


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--labels", type=Path, required=True)
    ap.add_argument("--text", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    a = ap.parse_args()
    info = build(a.labels, a.text, a.out)
    print(json.dumps({k: v for k, v in info.items() if k != "features"}, indent=2))


if __name__ == "__main__":
    main()
