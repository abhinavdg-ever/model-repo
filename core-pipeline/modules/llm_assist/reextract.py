"""Pages the LLM turned from Blank / Junk back to a normal page are extracted again (2026-12-08, user:
"They should be ... Only that page please!").

The member, page type and DOS stages skipped those pages (they were blank / junk when they ran). After
the LLM assist, only those pages are put back to pending in the three stages and the stages run on them
alone (``force=False``); every other page keeps its values and its LLM answers. The member and DOS
stages write their imaging CSV and their ``llm_flags.csv`` rows from the pages they ran on, so those files
are merged afterwards: the new rows for these pages, the earlier rows for every other page. The member
summary the member stage writes from these pages alone is replaced by imaging_final from every page.
Continuity, sequencing and imaging_final then run as usual.
"""
from __future__ import annotations

import csv
import logging
from pathlib import Path
from typing import Any, Callable, Iterable, Optional

logger = logging.getLogger("llm_assist")

# (stage_name, pass_no): the stages that skip a blank / junk page, in chain order.
STAGES = (("member_verify", 1), ("page_subtype", 1), ("dos_extract", 1))
# Imaging CSVs those stages rebuild from the pages they ran on (suffix of <chart>_<suffix>.csv).
CSV_SUFFIXES = ("member_extraction", "member_v1_compare", "dos")
# llm_flags.csv modules those stages replace.
FLAG_MODULES = ("member", "dos")


def _read_csv(path: Path) -> tuple[list[str], list[dict[str, str]]]:
    if not path.is_file():
        return [], []
    with path.open("r", encoding="utf-8-sig", newline="") as fh:
        reader = csv.DictReader(fh)
        return list(reader.fieldnames or []), list(reader)


def _page_order(row: dict[str, str]) -> tuple[int, str]:
    try:
        return int(float(row.get("page_number") or 0)), row.get("page_name") or ""
    except ValueError:
        return 0, row.get("page_name") or ""


def merge_csv_rows(old: list[dict[str, str]], new: list[dict[str, str]], page_names: set[str]) -> list[dict[str, str]]:
    """The new rows of ``page_names`` and the earlier rows of every other page, in page order."""
    kept = [r for r in old if (r.get("page_name") or "") not in page_names]
    fresh = [r for r in new if (r.get("page_name") or "") in page_names]
    return sorted(kept + fresh, key=_page_order)


def merge_flag_rows(old: list[dict[str, Any]], new: list[dict[str, Any]], page_ids: set[int]) -> list[dict[str, Any]]:
    """llm_flags.csv: the re-run modules' new rows for these pages, their earlier rows for the rest,
    and every other module's rows as they are now."""
    def pid(row: dict[str, Any]) -> Optional[int]:
        try:
            return int(row.get("page_id"))  # type: ignore[arg-type]
        except (TypeError, ValueError):
            return None

    out = [r for r in new if r.get("module") not in FLAG_MODULES or pid(r) in page_ids]
    out += [r for r in old if r.get("module") in FLAG_MODULES and pid(r) not in page_ids]
    return out


def reextract(chart_id: int, chart_name: str, page_ids: Iterable[int],
              stage_fns: Optional[dict[str, Callable[..., Any]]] = None) -> dict[str, Any]:
    """Run the member, page type and DOS stages on ``page_ids`` alone. Returns what ran, per stage."""
    from common import csv_file, llm_flags
    from common.db import connect, list_pages, reset_pages_stage
    from common.db.paths import imaging_csv

    ids = sorted({int(p) for p in page_ids})
    if not ids:
        return {}
    if stage_fns is None:
        from modules.dos import stage as dos_stage
        from modules.member import stage as member_stage
        from modules.page_classify import stage as page_stage

        stage_fns = {"member_verify": member_stage.run, "page_subtype": page_stage.run, "dos_extract": dos_stage.run}
    with connect() as conn:
        names = {int(p["id"]): str(p["page_name"]) for p in list_pages(conn, chart_id) if int(p["id"]) in ids}
        for stage_name, pass_no in STAGES:
            reset_pages_stage(conn, chart_id, ids, stage_name, pass_no=pass_no)

    before_csv = {s: _read_csv(imaging_csv(chart_name, s)) for s in CSV_SUFFIXES}
    flags_path = llm_flags.path_for(chart_name)
    before_flags = csv_file.read_rows(flags_path) if flags_path.is_file() else []

    out: dict[str, Any] = {"pages": [names.get(i, str(i)) for i in ids]}
    for stage_name, _pass in STAGES:
        try:
            out[stage_name] = stage_fns[stage_name](chart_id, force=False)
        except Exception as exc:  # noqa: BLE001 -- one stage must not sink the chart
            logger.error("re-extract %s for chart %s failed: %s", stage_name, chart_name, exc)
            out[stage_name] = {"error": str(exc)[:500]}

    page_names = set(names.values())
    for suffix, (columns, old_rows) in before_csv.items():
        path = imaging_csv(chart_name, suffix)
        new_columns, new_rows = _read_csv(path)
        if not old_rows or not new_columns:
            continue  # nothing earlier to keep, or the stage wrote nothing
        with path.open("w", encoding="utf-8", newline="") as fh:
            writer = csv.DictWriter(fh, fieldnames=new_columns, extrasaction="ignore")
            writer.writeheader()
            writer.writerows(merge_csv_rows(old_rows, new_rows, page_names))
    if before_flags:
        now = csv_file.read_rows(flags_path) if flags_path.is_file() else []
        csv_file.write_rows(flags_path, llm_flags.COLUMNS, merge_flag_rows(before_flags, now, set(ids)))
    logger.info("re-extracted %d page(s) the LLM turned back to a normal page: %s (member, page type, DOS)",
                len(ids), ", ".join(out["pages"]))
    return out
