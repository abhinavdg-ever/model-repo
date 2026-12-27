"""Page sequencing against its ground truth (review-ui/frontend/src/sequencing.ts): two series, Main
1, 2, 3 ... and blank / junk J1, J2 ...; a chart's sequencing tally and each page's mark."""
from __future__ import annotations

import re
from typing import Any

from ._js import js_number, rx, trim

_INVOICE = rx(r"^\s*invoice\b", re.I)


def _yes_no(value: Any) -> str | None:
    folded = trim(value).lower()
    if folded in ("yes", "y", "true"):
        return "yes"
    if folded in ("no", "n", "false"):
        return "no"
    return None


def is_blank_junk_page(page: dict) -> bool:
    """Blank / junk; a duplicate is not (it shows its original's values)."""
    if page.get("isDuplicate") is True:
        return False
    # 2026-12-02 (user): a Junk / Invoice page is read as any other page.
    if _INVOICE.search(page.get("finalPageType") or page.get("pageType") or ""):
        return False
    if trim(page.get("blankOrJunk") or "").lower().startswith("yes"):
        return True
    pt = trim(page.get("pageType") or "").lower()
    return pt in ("blank", "duplicate")


def _seq_string(value: Any) -> str:
    """String(value ?? "")."""
    if value is None:
        return ""
    if isinstance(value, float) and value == int(value):
        return str(int(value))
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


_JUNK = rx(r"^j\s*0*([1-9]\d*)$", re.I)
_NUM = rx(r"^\d+(\.0+)?$")
_WHOLE = rx(r"^[1-9]\d*$")
_J_VALUE = rx(r"^J([1-9]\d*)$")
SEQUENCE_VALUE = rx(r"^J?[1-9]\d*$")


def normalize_sequence(value: Any) -> str:
    """"3", "3.0" and "03" are "3"; "j 2" is "J2"; anything else trimmed."""
    t = trim(_seq_string(value))
    junk = _JUNK.search(t)
    if junk:
        return f"J{junk[1]}"
    if _NUM.search(t) and js_number(t) >= 1:
        return str(int(js_number(t)))
    return t


def sequence_number(value: Any) -> int | None:
    t = normalize_sequence(value)
    return int(t) if _WHOLE.search(t) else None


def gt_duplicate_yes(value: Any) -> bool:
    folded = trim(value).lower()
    return folded in ("1", "y", "true") or folded.startswith("yes")


def is_junk_sequence_page(page: dict) -> bool:
    """Blank, junk, or a complete duplicate (2026-10-25, user: duplicates are junk for sequencing)."""
    return is_blank_junk_page(page) or page.get("isDuplicate") is True


def gt_junk_flag(page: dict) -> str | None:
    gt = page.get("groundTruth") or {}
    if _yes_no(gt.get("blankPage")) == "yes":
        return "Blank = Yes"
    if _yes_no(gt.get("junkPage")) == "yes":
        return "Junk = Yes"
    if _yes_no(gt.get("isInvoice")) == "yes":
        return "Invoice = Yes"
    if gt_duplicate_yes(gt.get("isDuplicate")):
        return "Duplicate = Yes"
    return None


def in_j_main_form(values: list[Any]) -> bool:
    return any(_J_VALUE.search(normalize_sequence(v)) for v in values)


def ground_truth_sequences(pages: list[dict]) -> dict[int, str]:
    """The client's 1..N sheet read into the two series (a blank / junk / invoice / duplicate page -> J);
    a chart already in J / Main form stands as saved (2026-12-22, user)."""
    out: dict[int, str] = {}
    main: list[tuple[int, int, int]] = []
    junk: list[tuple[int, int, int]] = []
    explicit = in_j_main_form([(p.get("groundTruth") or {}).get("pageSequence") for p in pages])
    for page in pages:
        value = normalize_sequence((page.get("groundTruth") or {}).get("pageSequence"))
        j = _J_VALUE.search(value)
        n = int(j[1]) if j else sequence_number(value)
        if n is None:
            out[page["pageNumber"]] = value
            continue
        if bool(j) or (not explicit and gt_junk_flag(page) is not None):
            junk.append((0 if j else 1, n, page["pageNumber"]))
        else:
            main.append((0, n, page["pageNumber"]))
    for items, prefix in ((main, ""), (junk, "J")):
        for i, (_, _, page_number) in enumerate(sorted(items)):
            out[page_number] = f"{prefix}{i + 1}"
    return out


def sequence_breaks(pages: list[dict], truth) -> tuple[set[int], int]:
    """Breaks in the Algo. sequence against the ground truth, Main pages only."""
    both = [p for p in pages
            if not is_junk_sequence_page(p) and sequence_number(p.get("actualSequence")) is not None
            and truth(p) is not None]
    rank = {p["pageNumber"]: i for i, p in enumerate(sorted(both, key=lambda p: (truth(p), p["pageNumber"])))}
    algo = sorted(both, key=lambda p: (sequence_number(p.get("actualSequence")), p["pageNumber"]))
    breaks: set[int] = set()
    for i, p in enumerate(algo):
        expected = 0 if i == 0 else rank[algo[i - 1]["pageNumber"]] + 1
        if rank.get(p["pageNumber"]) != expected:
            breaks.add(p["pageNumber"])
    return breaks, len(both)


def page_sequence_marks(pages: list[dict]) -> dict[int, dict]:
    out: dict[int, dict] = {}
    truth = ground_truth_sequences(pages)
    for page in pages:
        value = truth.get(page["pageNumber"], "")
        if not SEQUENCE_VALUE.search(value):
            continue
        gt_junk = value.startswith("J")
        algo_junk = is_junk_sequence_page(page)
        own = sequence_number(page.get("actualSequence"))
        if gt_junk:
            match: bool | None = algo_junk
        elif algo_junk:
            match = False
        else:
            match = None if own is None else own == sequence_number(value)
        out[page["pageNumber"]] = {"gtJunk": gt_junk, "algoJunk": algo_junk, "match": match}
    return out


def chart_sequencing(pages: list[dict]) -> dict:
    out = {"joins": 0, "breaks": 0, "inOrder": None, "pages": 0, "same": 0, "main": 0, "mainSame": 0,
           "junk": 0, "junkSame": 0}
    truth = ground_truth_sequences(pages)
    marked = 0
    all_match = True
    for page in pages:
        value = truth.get(page["pageNumber"], "")
        if not SEQUENCE_VALUE.search(value):
            continue
        out["pages"] += 1
        gt_junk = value.startswith("J")
        algo_junk = is_junk_sequence_page(page)
        if gt_junk:
            out["junk"] += 1
            mark: bool | None = algo_junk
            if algo_junk:
                out["junkSame"] += 1
        else:
            out["main"] += 1
            own = sequence_number(page.get("actualSequence"))
            mark = False if algo_junk else (None if own is None else own == sequence_number(value))
            if mark:
                out["mainSame"] += 1
        if mark:
            out["same"] += 1
        if mark is not None:
            marked += 1
            if not mark:
                all_match = False
    breaks, compared = sequence_breaks(pages, lambda p: sequence_number(truth.get(p["pageNumber"])))
    out["joins"] = max(0, compared - 1)
    out["breaks"] = min(len(breaks), out["joins"])
    out["inOrder"] = all_match if marked else None
    return out
