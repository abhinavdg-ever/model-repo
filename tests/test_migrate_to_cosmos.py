"""db-utilities/dbutil/copy_to_cosmos.py covers every table CosmosStore keeps per page."""
from __future__ import annotations

import importlib.util
from decimal import Decimal
from pathlib import Path

from common.db import cosmos_store

SPEC = importlib.util.spec_from_file_location(
    "migrate_postgres_to_cosmos",
    Path(__file__).resolve().parents[1] / "db-utilities" / "dbutil" / "copy_to_cosmos.py")
migrate = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(migrate)


def test_every_page_table_of_the_cosmos_store_is_migrated():
    migrated = {attr for attr, _ in migrate.PAGE_TABLES.values()}
    assert migrated == set(cosmos_store.PAGE_FIELDS) | set(cosmos_store.TUPLE_FIELDS)


def test_keys_match_the_store():
    row = {"page_id": 7, "ocr_type": "tesseract", "pass_no": 2, "stage_name": "dos_extract"}
    assert migrate.PAGE_TABLES["ocr_results"][1](row) == (7, "tesseract")
    assert migrate.PAGE_TABLES["blank_junk_classification"][1](row) == (7, 2)
    assert migrate.PAGE_TABLES["page_stage_status"][1](row) == (7, "dos_extract", 2)
    assert migrate.PAGE_TABLES["dos_extraction_results"][1](row) == 7


def test_decimals_become_floats():
    assert migrate.plain({"a": Decimal("0.9500"), "b": [Decimal("1.5")]}) == {"a": 0.95, "b": [1.5]}


def test_manifests_users_copies_the_manifest_without_ground_truth(monkeypatch):
    # 2027-01-01 (user): the manifest alone (--manifest) reads no ground truth.
    seen = []

    def fake_rows(conn, sql, params=()):
        seen.append(sql)
        return [{"id": 1, "record_id": "CHART_A"}] if "manifest_member_list" in sql else []

    monkeypatch.setattr(migrate, "rows", fake_rows)
    monkeypatch.setattr(migrate, "chart_review_doc", lambda *a: (_ for _ in ()).throw(AssertionError("no GT")))
    out = migrate.migrate_manifest_and_ground_truth(None, None, ["CHART_A"], dry_run=True, ground_truth=False)
    assert out == {"manifest_rows": 1, "ground_truth_pages": 0, "chart_reviews": 0}
    assert not any("ground_truth" in s for s in seen)


def test_results_need_charts():
    import pytest

    with pytest.raises(SystemExit):
        migrate.main(["--results"])


def test_no_tag_copies_no_users_and_tags_pick(monkeypatch):
    # 2027-01-02 (user: "dont copy users in all.. have tags for all").
    calls = []
    monkeypatch.setattr(migrate, "migrate_users", lambda conn, dry_run: calls.append("users") or 0)
    monkeypatch.setattr(migrate, "migrate_manifest_and_ground_truth",
                        lambda conn, store, names, dry_run, ground_truth=True, manifest_rows=True:
                        calls.append(("mgt", ground_truth, manifest_rows))
                        or {"manifest_rows": 0, "ground_truth_pages": 0, "chart_reviews": 0})
    monkeypatch.setattr(migrate, "ground_truth_charts", lambda conn: ["A"])
    monkeypatch.setattr(migrate, "migrate_deletions", lambda conn, dry_run, since=None: calls.append("del") or 0)

    class Args:
        dry_run, since_last, changed_since, chart, all, listed = True, False, None, None, False, None

    migrate.copy_without_results(None, None, Args(), {"ground_truth"})
    assert calls == [("mgt", True, False)]
    calls.clear()
    migrate.copy_without_results(None, None, Args(), {"users"})
    assert calls == ["users"]
    assert "users" not in migrate.DEFAULT_WHAT


def test_ground_truth_only_copies_no_manifest(monkeypatch):
    # 2027-01-02 (user: "How to copy only ground truth?"): --ground-truth reads no manifest rows.
    seen = []

    def fake_rows(conn, sql, params=()):
        seen.append(sql)
        return [{"id": 7, "chart_name": "CHART_A", "page_number": 1}] if "FROM page_ground_truth " in sql else []

    monkeypatch.setattr(migrate, "rows", fake_rows)
    monkeypatch.setattr(migrate, "chart_review_doc", lambda *a: {"id": "chart", "chart_name": "CHART_A"})
    out = migrate.migrate_manifest_and_ground_truth(None, None, ["CHART_A"], dry_run=True, manifest_rows=False)
    assert out == {"manifest_rows": 0, "ground_truth_pages": 1, "chart_reviews": 1}
    assert not any("manifest_member_list" in s for s in seen)


def test_ground_truth_charts_unions_the_tables(monkeypatch):
    monkeypatch.setattr(migrate, "has_table", lambda conn, t: t in ("page_ground_truth", "chart_allocation"))
    monkeypatch.setattr(migrate, "rows", lambda conn, sql, params=(): [{"chart_name": "B"}] if "allocation" in sql
                        else [{"chart_name": "A"}, {"chart_name": "B"}])
    assert migrate.ground_truth_charts(None) == ["A", "B"]


def test_progress_streams_counts(capsys):
    # 2027-01-01 (user: "Any code migration should stream progress").
    shown = migrate.Progress("rows", 40)
    for _ in range(40):
        shown.tick()
    lines = capsys.readouterr().out.splitlines()
    assert lines[0] == "rows: 0/40" and lines[-1].startswith("rows: 40/40 (100%), done")
    assert 3 <= len(lines) <= 22


def test_rate_paces_every_cosmos_request(monkeypatch):
    """2027-01-02 (user: "add some delays in copy to cosmos so that rate limits aren't hit"): --rate N spaces the
    requests 1/N s apart across workers; other attributes pass through."""
    waits: list[float] = []
    clock = [100.0]
    import time as _time

    monkeypatch.setattr(_time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(_time, "sleep", lambda s: waits.append(round(s, 3)))

    class Box:
        id = "pages"

        def upsert_item(self, doc):
            return doc

    monkeypatch.setattr(migrate, "PACER", migrate._Pacer(4))
    paced = migrate._Paced(Box())
    assert paced.id == "pages"
    assert [paced.upsert_item({"n": i})["n"] for i in range(3)] == [0, 1, 2]
    assert waits == [0.25, 0.5]
    monkeypatch.setattr(migrate, "PACER", migrate._Pacer(0))
    waits.clear()
    paced.upsert_item({})
    assert waits == []


def test_max_ru_paces_by_what_cosmos_charged(monkeypatch):
    """2027-01-02 (user: a client-managed 100 RU/s database): --max-ru N waits charge / N seconds after each request."""
    waits: list[float] = []
    clock = [50.0]
    import time as _time

    monkeypatch.setattr(_time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(_time, "sleep", lambda s: waits.append(round(s, 3)))

    class Conn:
        last_response_headers = {"x-ms-request-charge": "20"}

    class Box:
        client_connection = Conn()

        def upsert_item(self, doc):
            return doc

    monkeypatch.setattr(migrate, "PACER", migrate._Pacer(0, 40))
    paced = migrate._Paced(Box())
    paced.upsert_item({})
    paced.upsert_item({})
    paced.upsert_item({})
    assert waits == [0.5, 1.0]  # 20 RU at 40 RU/s = 0.5 s each
