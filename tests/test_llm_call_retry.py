"""LLM assist call (2026-12-08, user's VM log: HTTP 429 / 400 on every page): wait as Azure asks on
429, name Azure's error code, and a failed call keeps Extracted ('extracted', not 'rejected')."""
from __future__ import annotations

import io
import json
import sys
import urllib.error
from email.message import Message
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "core-pipeline"))

from modules.llm_assist import stage  # noqa: E402


def _http(code: int, body: dict | None = None, headers: dict | None = None) -> urllib.error.HTTPError:
    msg = Message()
    for k, v in (headers or {}).items():
        msg[k] = v
    raw = json.dumps(body or {}).encode("utf-8")
    return urllib.error.HTTPError("https://x", code, "err", msg, io.BytesIO(raw))


def test_error_names_azure_code():
    exc = _http(400, {"error": {"code": "BadRequest", "message": "The response was filtered",
                                "innererror": {"code": "ResponsibleAIPolicyViolation"}}})
    assert stage.http_error(exc) == "HTTP 400 (ResponsibleAIPolicyViolation: The response was filtered)"


def test_retry_after_read_from_headers():
    assert stage.retry_after(_http(429, headers={"retry-after-ms": "1500"})) == 1.5
    assert stage.retry_after(_http(429, headers={"Retry-After": "12"})) == 12.0
    assert stage.retry_after(_http(429)) is None


def test_429_waits_then_succeeds(monkeypatch):
    from modules.blank_junk import llm_judge

    calls, slept = [], []

    def post(url, key, body):
        calls.append(1)
        if len(calls) < 3:
            raise _http(429, headers={"Retry-After": "7"})
        return {"choices": [{"message": {"content": "{\"dos\": {}}"}}], "usage": {}}

    monkeypatch.setattr(llm_judge, "_post", post)
    monkeypatch.setattr(stage, "settings", lambda: {"endpoint": "https://x", "deployment": "gpt-5.4-mini",
                                                    "api_version": "v", "key": "k", "reasoning_effort": "minimal"})
    monkeypatch.setattr("time.sleep", lambda s: slept.append(s))
    got = stage.call([{"role": "user", "content": "x"}])
    assert got.get("json") == {"dos": {}} and len(calls) == 3
    assert slept == [7.5, 7.5]


def test_failed_call_is_marked_failed(monkeypatch):
    from modules.blank_junk import llm_judge

    monkeypatch.setattr(llm_judge, "_post", lambda *a: (_ for _ in ()).throw(_http(400)))
    monkeypatch.setattr(stage, "settings", lambda: {"endpoint": "https://x", "deployment": "gpt-5.4-mini",
                                                    "api_version": "v", "key": "k", "reasoning_effort": "minimal"})
    got = stage.call([{"role": "user", "content": "x"}])
    assert got == {"error": "HTTP 400", "failed": True}
    parts = stage.split_answer(got, ["dos", "provider"])
    assert all(p.get("failed") and p["error"] == "HTTP 400" for p in parts.values())
