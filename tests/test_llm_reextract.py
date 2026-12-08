"""A page the LLM turns from Blank / Junk back to a normal page is extracted again -- that page only
(2026-12-08, user)."""
from __future__ import annotations

import csv
import sys
from contextlib import contextmanager
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "core-pipeline"))

from modules.llm_assist import reextract as rx  # noqa: E402


def test_merge_keeps_other_pages_rows():
    old = [{"page_name": "1.png", "page_number": "1", "v": "a"}, {"page_name": "2.png", "page_number": "2", "v": "old"},
           {"page_name": "3.png", "page_number": "3", "v": "c"}]
    new = [{"page_name": "2.png", "page_number": "2", "v": "new"}]
    got = rx.merge_csv_rows(old, new, {"2.png"})
    assert [(r["page_name"], r["v"]) for r in got] == [("1.png", "a"), ("2.png", "new"), ("3.png", "c")]


def test_merge_flags_only_touches_rerun_modules_and_pages():
    old = [{"module": "dos", "page_id": "1", "code": "D1"}, {"module": "dos", "page_id": "2", "code": "D9"},
           {"module": "provider", "page_id": "1", "code": "P1"}]
    now = [{"module": "dos", "page_id": "2", "code": "D2"}, {"module": "provider", "page_id": "1", "code": "P1"},
           {"module": "blank_junk", "page_id": "2", "code": "B1"}]
    got = {(r["module"], r["page_id"], r["code"]) for r in rx.merge_flag_rows(old, now, {2})}
    assert got == {("dos", "1", "D1"), ("dos", "2", "D2"), ("provider", "1", "P1"), ("blank_junk", "2", "B1")}


def test_reextract_runs_the_three_stages_on_those_pages_only(tmp_path, monkeypatch):
    import common.db as db
    import common.db.paths as paths
    from common import llm_flags

    resets: list[tuple] = []

    @contextmanager
    def fake_connect():
        yield object()

    monkeypatch.setattr(db, "connect", fake_connect)
    monkeypatch.setattr(db, "list_pages", lambda conn, cid: [{"id": 11, "page_name": "1.png"}, {"id": 12, "page_name": "2.png"}])
    monkeypatch.setattr(db, "reset_pages_stage", lambda conn, cid, ids, stage, pass_no=1: resets.append((stage, tuple(ids))))
    monkeypatch.setattr(paths, "imaging_csv", lambda chart, suffix: tmp_path / f"{chart}_{suffix}.csv")
    monkeypatch.setattr(llm_flags, "path_for", lambda chart: tmp_path / "llm_flags.csv")

    def write(path, rows):
        with path.open("w", encoding="utf-8", newline="") as fh:
            w = csv.DictWriter(fh, fieldnames=["page_name", "page_number", "dos_from"])
            w.writeheader()
            w.writerows(rows)

    write(tmp_path / "C_dos.csv", [{"page_name": "1.png", "page_number": 1, "dos_from": "2024-01-01"}])
    ran: list[str] = []

    def dos_run(chart_id, force):
        assert force is False
        ran.append("dos")
        write(tmp_path / "C_dos.csv", [{"page_name": "2.png", "page_number": 2, "dos_from": "2024-02-02"}])
        return {"ok": True}

    fns = {"member_verify": lambda cid, force: ran.append("member"), "page_subtype": lambda cid, force: ran.append("page"),
           "dos_extract": dos_run}
    out = rx.reextract(7, "C", [12], stage_fns=fns)
    assert ran == ["member", "page", "dos"]
    assert resets == [("member_verify", (12,)), ("page_subtype", (12,)), ("dos_extract", (12,))]
    assert out["pages"] == ["2.png"]
    with (tmp_path / "C_dos.csv").open(encoding="utf-8") as fh:
        assert [(r["page_name"], r["dos_from"]) for r in csv.DictReader(fh)] == [("1.png", "2024-01-01"), ("2.png", "2024-02-02")]


def test_nothing_turned_nothing_runs():
    assert rx.reextract(7, "C", []) == {}
