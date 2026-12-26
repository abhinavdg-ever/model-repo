"""POST /api/charts/register + POST /api/charts/first-run (2026-12-26, user: register a CSV of charts and their
members, then run them by name from scratch)."""
from __future__ import annotations

from contextlib import contextmanager
from types import SimpleNamespace

import pytest

from test_batch_run_tag import _Client

CSV = (
    "chart_name,input_path,DummyFirstName,DummyMiddleName,DummyLastName,DummyDOB,MemberID,ClientID\n"
    "C_100,Raw_Input/Run3/Batch2/DEID_PNGs,Jane,Q,Placeholder,01/02/1950,M-1,CL9\n"
    "C_100,,John,,Placeholder,1951-03-04,M-2,\n"
    "C_200,Raw_Input/Run3/Batch2/DEID_PNGs,,,,,,\n"
    ",Raw_Input/x,No,,Chart,,,\n"
    "C_300,,Pat,,Example,not-a-date,,\n"
)


@pytest.fixture
def api(monkeypatch):
    from fastapi.testclient import TestClient

    import apps.orchestrator_api.main as main
    import apps.worker.jobs.batch_intake as batch_intake
    import common.db as db
    from common import queue as q
    from common.db.memory_store import MemoryStore

    mem = MemoryStore()

    @contextmanager
    def _connect():
        yield mem

    sent: list = []
    monkeypatch.setattr(db, "connect", _connect)
    monkeypatch.setattr(main, "connect", _connect)
    monkeypatch.setattr(main, "RUN_MODE", "queue")
    monkeypatch.setattr(main, "_require_db", lambda: None)
    monkeypatch.setattr(q, "get_client", lambda: _Client(sent))
    monkeypatch.setattr(q, "new_message", lambda body, sid: SimpleNamespace(body=body, session_id=sid))
    monkeypatch.setattr(batch_intake, "_pre_register", lambda sources, **kw: [
        {"chart_id": mem.charts_by_name[name], "chart_name": name} for _s, name, _m in sources])
    return TestClient(main.app, raise_server_exceptions=False), mem, sent


def _register(client, body=CSV, **params):
    return client.post("/api/charts/register", params={"container_name": "imaging-pipeline", **params},
                       content=body.encode(), headers={"Content-Type": "text/csv"})


def test_register_writes_charts_and_members(api):
    client, mem, _sent = api
    r = _register(client)
    assert r.status_code == 200, r.text
    out = r.json()
    by_name = {c["chart_name"]: c for c in out["charts"]}
    assert sorted(by_name) == ["C_100", "C_200", "C_300"]
    c100 = mem.charts[mem.charts_by_name["C_100"]]
    assert c100["source"] == "manifest" and c100["blob_container"] == "imaging-pipeline"
    assert c100["blob_path"] == "Raw_Input/Run3/Batch2/DEID_PNGs/C_100"
    assert c100["output_path"] == "Processed/Run3/Batch2/C_100"
    assert by_name["C_100"]["runnable"] and not by_name["C_300"]["runnable"]
    assert out["charts_not_runnable"] == ["C_300"]
    # Two members for C_100, none for C_200 (no name), C_300 kept without its bad DOB.
    assert out["members_inserted"] == 3
    members = [mem.manifest_members[i] for i in mem.manifest_by_record["C_100"]]
    jane = next(m for m in members if m["first_name"] == "Jane")
    assert jane["member_dob"] == "1950-01-02" and jane["external_member_id"] == "M-1"
    assert jane["middle_name"] == "Q" and jane["client_id"] == "CL9"
    errors = {(e.get("chart_name"), e["row"]) for e in out["row_errors"]}
    assert (None, 5) in errors and ("C_300", 6) in errors


def test_register_never_downgrades_a_chart_already_run(api):
    client, mem, _sent = api
    mem.upsert_chart(chart_name="C_100", source="blob", blob_container="old", blob_path="Raw_Input/A/C_100",
                     status="completed")
    _register(client)
    row = mem.charts[mem.charts_by_name["C_100"]]
    assert row["source"] == "blob" and row["status"] == "completed"


def test_register_rejects_an_empty_or_nameless_file(api):
    client, _mem, _sent = api
    assert _register(client, body="").status_code == 400
    assert _register(client, body="DummyFirstName\nJane\n").status_code == 400


def test_first_run_runs_registered_charts_with_fresh_ocr(api):
    client, _mem, sent = api
    _register(client)
    r = client.post("/api/charts/first-run", json={"chart_names": "C_100, C_200, C_300, NOPE"})
    assert r.status_code == 202, r.text
    out = r.json()
    assert out["status"] == "queued" and out["charts_queued"] == 2
    assert out["charts_unknown"] == ["NOPE"] and out["charts_no_source"] == ["C_300"]
    assert out["skip_ocr"] is False
    assert out["sources"] == [{"container": "imaging-pipeline", "input_path": "Raw_Input/Run3/Batch2/DEID_PNGs",
                               "output_path": "Processed/Run3/Batch2", "charts": 2}]
    assert sorted(m.session_id for m in sent) == ["C_100", "C_200"]


def test_first_run_unknown_charts_is_404(api):
    client, _mem, _sent = api
    r = client.post("/api/charts/first-run", json={"chart_names": ["NOPE"]})
    assert r.status_code == 404 and "register" in r.json()["detail"]
