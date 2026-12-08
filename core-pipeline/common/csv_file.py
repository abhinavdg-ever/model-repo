"""Small CSV files for people, written whole and atomically (2026-12-08, user: the LLM outputs as
CSV, not JSON). UTF-8 with a BOM, so Excel opens them with the right letters."""
from __future__ import annotations

import csv
from pathlib import Path
from typing import Any, Iterable, Sequence


def write_rows(path: Path, columns: Sequence[str], rows: Iterable[dict[str, Any]]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with tmp.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(columns), extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow({k: ("" if v is None else v) for k, v in row.items()})
    tmp.replace(path)
    return path


def read_rows(path: Path) -> list[dict[str, str]]:
    if not path.is_file():
        return []
    with path.open(encoding="utf-8-sig", newline="") as handle:
        return list(csv.DictReader(handle))


def drop_old_json(path: Path) -> None:
    """The file's JSON from before 2026-12-08 (same name, .json), so only the CSV is left."""
    old = path.with_suffix(".json")
    try:
        if old.is_file():
            old.unlink()
    except OSError:
        pass
