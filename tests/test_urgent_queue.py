"""The emergency lane (2026-12-26, user: "an emergency queue chart-fast-lane where if I send using a key it runs
through that, else that queue is always free"): X-Urgent-Key = URGENT_API_KEY -> SERVICEBUS_QUEUE_URGENT, which
every worker reads first."""
from __future__ import annotations


import pytest

from test_queue_worker import _spill
from test_register_first_run import _register, api  # noqa: F401 - the fixture

KEY = "test-urgent-key"


@pytest.fixture
def lane(api, monkeypatch):  # noqa: F811
    import apps.orchestrator_api.main as main
    from common import config
    from common import queue as q

    client, mem, _sent = api
    queues: list[str] = []

    class Client:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def get_queue_sender(self, queue_name):
            class Sender:
                def __enter__(self):
                    return self

                def __exit__(self, *exc):
                    return False

                def send_messages(self, message):
                    queues.append(queue_name)
            return Sender()

    monkeypatch.setattr(q, "get_client", lambda: Client())
    for mod in (main, config):
        monkeypatch.setattr(mod, "SERVICEBUS_QUEUE_URGENT", "chart-fast-lane")
        monkeypatch.setattr(mod, "URGENT_API_KEY", KEY)
    _register(client)
    return client, queues


def _first_run(client, **headers):
    return client.post("/api/charts/first-run", json={"chart_names": ["C_100", "C_200"]}, headers=headers)


def test_the_right_key_queues_on_the_urgent_queue(lane):
    client, queues = lane
    r = _first_run(client, **{"X-Urgent-Key": KEY})
    assert r.status_code == 202, r.text
    assert queues == ["chart-fast-lane", "chart-fast-lane"]
    assert {run["queue"] for run in r.json()["runs"]} == {"chart-fast-lane"}


def test_no_key_leaves_the_urgent_queue_free(lane):
    client, queues = lane
    assert _first_run(client).status_code == 202
    assert queues and "chart-fast-lane" not in queues


def test_a_wrong_key_is_refused_and_nothing_is_queued(lane):
    client, queues = lane
    r = _first_run(client, **{"X-Urgent-Key": "nope"})
    assert r.status_code == 403 and not queues


def test_no_urgent_lane_configured_is_a_400(lane, monkeypatch):
    import apps.orchestrator_api.main as main

    client, queues = lane
    monkeypatch.setattr(main, "SERVICEBUS_QUEUE_URGENT", "")
    assert _first_run(client, **{"X-Urgent-Key": KEY}).status_code == 400 and not queues


def test_every_worker_reads_the_urgent_queue_first_and_briefly(monkeypatch):
    from apps.worker import queue_worker
    from common import config

    monkeypatch.setattr(config, "SERVICEBUS_QUEUE", "chart-runs")
    monkeypatch.setattr(config, "SERVICEBUS_QUEUE_SPARE", "")
    monkeypatch.setattr(config, "SERVICEBUS_QUEUE_URGENT", "chart-fast-lane")
    assert queue_worker.queues_to_read() == ["chart-fast-lane", "chart-runs"]
    monkeypatch.setattr(config, "SERVICEBUS_QUEUE", "chart-runs-large")
    monkeypatch.setattr(config, "SERVICEBUS_QUEUE_SPARE", "chart-runs")
    order = queue_worker.queues_to_read()
    assert order == ["chart-fast-lane", "chart-runs-large", "chart-runs"]

    got, opened = _spill({"chart-fast-lane": 1, "chart-runs-large": 1}, order)
    assert got == "chart-fast-lane" and [name for name, _ in opened] == ["chart-fast-lane"]
    got, opened = _spill({"chart-runs": 1}, order)  # urgent empty: a short look, then the usual order
    assert got == "chart-runs"
    assert opened == [("chart-fast-lane", config.URGENT_WAIT_SECONDS),
                      ("chart-runs-large", queue_worker.SESSION_WAIT_SECONDS),
                      ("chart-runs", queue_worker.MESSAGE_WAIT_SECONDS)]


def test_without_an_urgent_queue_the_order_is_unchanged(monkeypatch):
    from apps.worker import queue_worker
    from common import config

    monkeypatch.setattr(config, "SERVICEBUS_QUEUE_URGENT", "")
    monkeypatch.setattr(config, "SERVICEBUS_QUEUE", "chart-runs")
    monkeypatch.setattr(config, "SERVICEBUS_QUEUE_SPARE", "")
    assert queue_worker.queues_to_read() == ["chart-runs"]


def test_swagger_shows_the_fast_lane_key_on_each_run_api(monkeypatch):
    import apps.orchestrator_api.main as main

    monkeypatch.setattr(main, "RUN_MODE", "queue")
    monkeypatch.setattr(main, "SERVICEBUS_QUEUE_URGENT", "chart-fast-lane")
    monkeypatch.setattr(main, "URGENT_API_KEY", "k")
    main.app.openapi_schema = None
    schema = main.app.openapi()
    for path in ("/api/charts/run", "/api/charts/batch-run", "/api/charts/first-run", "/api/charts/rerun"):
        names = [p["name"] for p in schema["paths"][path]["post"].get("parameters", [])]
        assert names.count("X-Urgent-Key") == 1, path
    assert "X-Urgent-Key" not in str(schema["paths"]["/api/charts/register"]["post"].get("parameters", []))
    assert schema["components"]["securitySchemes"]["ApiKey"]["name"] == "X-API-Key"
    assert "security" not in schema["paths"]["/health"]["get"]
    main.app.openapi_schema = None


def test_swagger_has_no_fast_lane_key_without_the_lane(monkeypatch):
    """2026-12-31 (user: AKS shows it but has no fast lane): no SERVICEBUS_QUEUE_URGENT / URGENT_API_KEY -> no field."""
    import apps.orchestrator_api.main as main

    monkeypatch.setattr(main, "RUN_MODE", "queue")
    monkeypatch.setattr(main, "SERVICEBUS_QUEUE_URGENT", "")
    monkeypatch.setattr(main, "URGENT_API_KEY", "")
    main.app.openapi_schema = None
    assert "X-Urgent-Key" not in str(main.app.openapi())
    main.app.openapi_schema = None


def test_the_fast_lane_can_have_its_own_key(monkeypatch):
    """2026-12-29, user: a key scoped to chart-runs (EntityPath) cannot read the fast lane, so it may have its own."""
    from common import config
    from common import queue as q

    monkeypatch.setattr(config, "SERVICEBUS_CONNECTION_STRING", "Endpoint=sb://ns/;EntityPath=chart-runs")
    monkeypatch.setattr(config, "SERVICEBUS_QUEUE", "chart-runs")
    monkeypatch.setattr(config, "SERVICEBUS_QUEUE_URGENT", "chart-fast-lane")
    monkeypatch.setattr(config, "SERVICEBUS_CONNECTION_STRING_URGENT", "Endpoint=sb://ns/;EntityPath=chart-fast-lane")
    assert q.connection_for("chart-fast-lane").endswith("=chart-fast-lane")
    assert q.connection_for("chart-runs").endswith("=chart-runs")
    monkeypatch.setattr(config, "SERVICEBUS_CONNECTION_STRING_URGENT", "")
    assert q.connection_for("chart-fast-lane").endswith("=chart-runs")
