"""Fit the confidence scores and page buckets to the accuracy (2026-12-14, user: "Distribution seems skewed").

Reads the Accuracy tab's "Download Page Level Accuracy" Excel (any option; the Pages tab) and
review-ui/frontend/src/confidenceScores.json, and prints:

1. per metric, its accuracy at each current score (5..1) and the confidence cut-offs that would make a 5 mean
   >= 95% accurate, a 4 >= 90%, a 3 >= 80%, a 2 >= 65% (score_from_accuracy), pooled from the top so a higher
   cut-off is never less accurate;
2. the page buckets now (Very High / High / Medium / Low: pages, accuracy) and the page_zones that would give
   Very High >= 90%, High >= 80%, Medium >= 60% accuracy with as many pages as possible in the higher buckets,
   on the current metric scores and on the suggested ones;
3. the JSON to paste into confidenceScores.json (both copies: review-ui/frontend/src and the backend's).

Nothing is written. Run from the repo root:

    python utilities/fit_confidence_buckets.py "accuracy_with_values_2026-12-14.xlsx"
"""
from __future__ import annotations

import argparse
import json
import re
from pathlib import Path

FIELDS = [("member", "Member Verification"), ("dos", "DOS"), ("blank_junk", "Blank / Junk"),
          ("page_type", "Page Type"), ("codability", "Codability"), ("provider", "Provider Signature"),
          ("orientation", "Orientation")]
MATCH = {"match": True, "partial": True, "no match": False}  # a Partial counts as a match (2026-12-14, user)
TARGETS = {"very_high": 0.90, "high": 0.80, "medium": 0.60}


def fold(text: object) -> str:
    return re.sub(r"[^a-z0-9]", "", str(text or "").lower())


def pct(value: object) -> float | None:
    """0-1 from 0.846 (the Excel stores "84.6%" as a number) or "84.6%" / 84.6."""
    raw = str(value if value is not None else "").strip()
    try:
        number = float(raw.rstrip("%"))
    except ValueError:
        return None
    return number / 100 if raw.endswith("%") or number > 1.0 else number


def score_of(table: list[list[float]], confidence: float) -> int:
    value = round(confidence * 10000) / 100
    for lowest, score in table:
        if value >= lowest:
            return int(score)
    return 1


def read_pages(path: Path) -> list[dict]:
    from openpyxl import load_workbook

    book = load_workbook(path, read_only=True, data_only=True)
    sheet = book["Pages"] if "Pages" in book.sheetnames else book.worksheets[0]
    rows = sheet.iter_rows(values_only=True)
    header = [fold(h) for h in next(rows)]
    at = {h: i for i, h in enumerate(header)}

    def col(*names: str) -> int | None:
        for name in names:
            if fold(name) in at:
                return at[fold(name)]
        return None

    overall_at = col("Overall")
    value_at = col("Page Confidence %")
    verdict_at = {key: col(label) for key, label in FIELDS}
    conf_at = {key: col(f"Conf {label}") for key, label in FIELDS}
    missing = [n for n, c in (("Overall", overall_at), ("Page Confidence %", value_at)) if c is None]
    if missing:
        raise SystemExit(f"columns not found: {missing}; headers: {header}")
    pages = []
    for row in rows:
        overall = MATCH.get(str(row[overall_at] or "").strip().lower())
        value = pct(row[value_at])
        metrics = {}
        for key, _label in FIELDS:
            c = conf_at[key]
            confidence = pct(row[c]) if c is not None else None
            v = verdict_at[key]
            verdict = MATCH.get(str(row[v] or "").strip().lower()) if v is not None else None
            if confidence is not None:
                metrics[key] = (confidence, verdict)
        pages.append({"overall": overall, "value": value, "metrics": metrics})
    return pages


def acc(items: list[bool]) -> str:
    return f"{100 * sum(items) / len(items):.0f}%" if items else "-"


def suggest_table(scored: list[tuple[float, bool]], score_from_accuracy: list[list[float]]) -> list[list[float]]:
    """[lowest confidence %, score] rows: for each score's accuracy bar, the lowest cut-off whose pages at or
    above it reach the bar (pooled from the top)."""
    ordered = sorted(scored, key=lambda x: -x[0])
    out = []
    for bar, score in score_from_accuracy:
        if score <= 1:
            continue
        hits = n = 0
        best = None
        for confidence, ok in ordered:
            n += 1
            hits += ok
            if hits / n >= bar and n >= 20:
                best = confidence
        if best is not None:
            out.append([round(best * 100, 1), int(score)])
    out.append([0, 1])
    # cut-offs must fall as the score falls
    for i in range(1, len(out)):
        out[i][0] = min(out[i][0], out[i - 1][0])
    return out


def bucket(value: float, lowest: int, zones: dict) -> str:
    if value >= zones["very_high_at"]:
        return "Very High"
    if value >= zones["high_at"] and lowest >= zones["high_min_score"]:
        return "High"
    if value >= zones["medium_at"] and lowest >= zones["medium_min_score"]:
        return "Medium"
    return "Low"


def report(pages: list[dict], zones: dict, title: str) -> None:
    groups: dict[str, list[bool]] = {"Very High": [], "High": [], "Medium": [], "Low": []}
    for page in pages:
        groups[bucket(page["value"], page["lowest"], zones)].append(page["overall"])
    total = sum(len(v) for v in groups.values())
    print(f"\n{title}  {json.dumps({k: v for k, v in zones.items() if k != 'comment'})}")
    for name, items in groups.items():
        share = f"{100 * len(items) / total:.0f}%" if total else "-"
        print(f"  {name:10} pages {len(items):6}  ({share:>4})  accuracy {acc(items)}")


def fit_zones(pages: list[dict], current: dict) -> dict:
    """Greedy: Very High = the lowest page value whose pages reach 90%; then High, then Medium, each the
    (value, lowest metric score) rule that keeps the most pages at its bar."""
    cuts = [round(0.40 + i / 100, 2) for i in range(61)]
    left = list(pages)

    def best(rule_pages: list[dict], bar: float, with_min: bool) -> tuple[float, int, int]:
        chosen = (1.01, 6, 0)
        for cut in cuts:
            for minimum in (range(1, 6) if with_min else [0]):
                hit = [p["overall"] for p in rule_pages if p["value"] >= cut and p["lowest"] >= minimum]
                if len(hit) >= 20 and sum(hit) / len(hit) >= bar and len(hit) > chosen[2]:
                    chosen = (cut, minimum, len(hit))
        return chosen

    # a bucket no cut-off can bring to its bar keeps its current rule
    vh_at, _, n = best(left, TARGETS["very_high"], False)
    if not n:
        vh_at = current["very_high_at"]
    left = [p for p in left if p["value"] < vh_at]
    high_at, high_min, n = best(left, TARGETS["high"], True)
    if not n:
        high_at, high_min = current["high_at"], current["high_min_score"]
    left = [p for p in left if not (p["value"] >= high_at and p["lowest"] >= high_min)]
    medium_at, medium_min, n = best(left, TARGETS["medium"], True)
    if not n:
        medium_at, medium_min = current["medium_at"], current["medium_min_score"]
    return {"very_high_at": vh_at, "high_at": high_at, "high_min_score": high_min,
            "medium_at": medium_at, "medium_min_score": medium_min}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("xlsx", type=Path)
    parser.add_argument("--scores", type=Path, default=Path("review-ui/frontend/src/confidenceScores.json"))
    parser.add_argument("--very-high", type=float, default=TARGETS["very_high"], help="Very High accuracy bar (0.90)")
    parser.add_argument("--high", type=float, default=TARGETS["high"], help="High accuracy bar (0.80)")
    parser.add_argument("--medium", type=float, default=TARGETS["medium"], help="Medium accuracy bar (0.60)")
    args = parser.parse_args()
    TARGETS.update(very_high=args.very_high, high=args.high, medium=args.medium)
    canon = json.loads(args.scores.read_text(encoding="utf-8"))
    pages = [p for p in read_pages(args.xlsx) if p["overall"] is not None and p["value"] is not None]
    print(f"{len(pages)} scored pages")

    suggested: dict[str, list[list[float]]] = {}
    print("\nPER METRIC: accuracy by current score, and the suggested cut-offs")
    for key, label in FIELDS:
        table = canon["metrics"][key]
        scored = [(c, ok) for p in pages for k, (c, ok) in p["metrics"].items() if k == key and ok is not None]
        if not scored:
            continue
        by_score = {s: [ok for c, ok in scored if score_of(table, c) == s] for s in (5, 4, 3, 2, 1)}
        line = "  ".join(f"{s}: {len(v)} @ {acc(v)}" for s, v in by_score.items())
        suggested[key] = suggest_table(scored, canon["score_from_accuracy"])
        print(f"  {label:20} {line}")
        print(f"  {'':20} now {table}  ->  suggested {suggested[key]}")

    for name, tables in (("CURRENT metric scores", canon["metrics"]), ("SUGGESTED metric scores", {**canon["metrics"], **suggested})):
        weights = {k: v for k, v in canon.get("weights", {}).items() if isinstance(v, (int, float))}
        for page in pages:
            scores = {k: score_of(tables[k], c) for k, (c, _ok) in page["metrics"].items()}
            page["lowest"] = min(scores.values() or [5])
            if scores:  # the page's value: weighted points over the most (confidenceLevel.ts)
                w = {k: weights.get(k, 1) for k in scores}
                page["value"] = sum(w[k] * s for k, s in scores.items()) / sum(5 * w[k] for k in scores)
        report(pages, canon["page_zones"], f"{name}, current page_zones")
        fitted = fit_zones(pages, canon["page_zones"])
        report(pages, fitted, f"{name}, fitted page_zones")
        if name.startswith("SUGGESTED"):
            print("\nPaste into confidenceScores.json (both copies) if these look right:")
            print(json.dumps({"metrics": suggested, "page_zones": fitted}, indent=1))
    print("\nNote: a page's value is recomputed from its metric scores (weights from the JSON); short-page and"
          " review-field rules of the app are not applied, so counts can differ slightly from the screen.")


if __name__ == "__main__":
    main()
