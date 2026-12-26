"""Memory redundancies removed (2026-12-26, user): one GLiNER shared by KV extraction and member verification,
the Cosmos cache dropped per chart, garbage + malloc_trim after a chart, the AKS worker refusing to run without
its Blob models, and Final (LLM)'s clear saved to Cosmos."""
from __future__ import annotations

import pytest

from test_cosmos_store import _write_a_chart, containers  # noqa: F401 - the fixture

from common.db.cosmos_store import CosmosStore


def test_one_gliner_per_folder(tmp_path):
    from modules import gliner_shared

    gliner_shared.release()
    loads: list[str] = []

    def load():
        loads.append("x")
        return object()

    first = gliner_shared.get(tmp_path, load)
    assert gliner_shared.get(tmp_path / "." , load) is first  # same folder, however written
    assert loads == ["x"]
    assert gliner_shared.loaded() == [str(tmp_path.resolve())]
    gliner_shared.release()


def test_both_gliner_users_share_one_lock():
    import inspect

    from modules import gliner_shared
    from modules.extraction.util import model as kv_model
    from modules.member.extractors.ner_based import model as member_model

    assert "gliner_shared.LOCK" in inspect.getsource(kv_model._predict_cached)
    assert "gliner_shared.LOCK" in inspect.getsource(member_model._predict_gliner)
    assert "gliner_shared.get" in inspect.getsource(kv_model.get_model)
    assert "gliner_shared.get" in inspect.getsource(member_model._load_gliner)
    assert isinstance(gliner_shared.LOCK, type(__import__("threading").Lock()))


def test_evict_chart_forgets_the_chart_and_reloads_it(containers):  # noqa: F811
    import common.db as db

    store = CosmosStore(containers)
    chart_id, page_ids = _write_a_chart(store)
    assert store.evict_chart("C1") == 2
    assert not store.pages and not store.ocr and not store.charts and "C1" not in store._loaded
    assert not [k for k in store._digests if k[0] == "C1"]
    # The next touch reads it back from Cosmos: nothing was lost.
    assert db.get_ocr_texts(store, chart_id, "tesseract") == {page_ids[0]: "hello page one"}
    assert [p["page_name"] for p in db.list_pages(store, chart_id)] == ["1.jpg", "2.jpg"]
    assert store.evict_chart("unknown") == 0


def test_replace_imaging_final_llm_is_saved_to_cosmos():
    from common.db.cosmos_store import WRITE_PREFIXES

    assert "replace_imaging_final_llm".startswith(WRITE_PREFIXES)


def test_after_chart_evicts_and_collects(monkeypatch, containers):  # noqa: F811
    import common.config as config
    from common import memory_release
    from common.db import cosmos_store

    store = CosmosStore(containers)
    _write_a_chart(store)
    monkeypatch.setattr(cosmos_store, "_STORE", store)
    monkeypatch.setattr(cosmos_store, "_MIRROR", None)
    monkeypatch.setattr(config, "DB_BACKEND", "cosmos")
    out = memory_release.after_chart("C1")
    assert out["cosmos_pages_dropped"] == 2 and "gc_objects" in out and not store.pages
    monkeypatch.setenv("MEMORY_RELEASE", "false")
    assert memory_release.after_chart("C1") == {}


def test_after_chart_leaves_postgres_alone(monkeypatch):
    import common.config as config
    from common import memory_release

    monkeypatch.setattr(config, "DB_BACKEND", "postgres")
    assert memory_release.after_chart("C1")["cosmos_pages_dropped"] == 0


@pytest.mark.parametrize("status, required, stops", [
    ({"enabled": True, "ready": True}, "true", False),
    ({"enabled": True, "ready": False, "reason": "Blob unreachable"}, "true", True),
    ({"enabled": False}, "true", True),
    ({"enabled": True, "ready": False}, "", False),
])
def test_resources_required_stops_the_worker(monkeypatch, status, required, stops):
    import apps.worker.queue_worker as qw
    import common.resources as resources

    monkeypatch.setenv("RESOURCES_REQUIRED", required)
    import common.config as config
    from common import queue as q

    monkeypatch.setattr(config, "RUN_MODE", "queue")
    monkeypatch.setattr(q, "connection_for", lambda queue: "Endpoint=sb://placeholder/")
    monkeypatch.setattr(q, "mask", lambda value: "***")
    monkeypatch.setattr(qw, "queues_to_read", lambda: ["chart-runs"])
    monkeypatch.setattr(resources, "ensure_resources", lambda: status)
    ran: list[bool] = []
    monkeypatch.setattr(qw, "run_forever", lambda: ran.append(True))
    if stops:
        with pytest.raises(SystemExit):
            qw.main()
        assert not ran
    else:
        qw.main()
        assert ran
