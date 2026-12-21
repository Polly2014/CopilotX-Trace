import http.client
import json

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from copilotx_trace.hook import normalize
from copilotx_trace.server import Collector
from copilotx_trace.sync import metadata, upload


def sample():
    raw = {
        "hook_event_name": "SubagentStart",
        "session_id": "private-session",
        "agent_id": "private-agent",
        "agent_type": "private-name",
        "parent_agent_id": "private-parent",
        "prompt_id": "private-prompt",
        "cwd": "private-directory",
        "prompt": "private text",
    }
    return metadata(normalize(raw), raw, "alice")


def test_minimized_upload_never_follows_redirects(monkeypatch):
    calls = []

    class Connection:
        def __init__(self, host, timeout):
            assert host == "example.test"

        def request(self, method, path, body, headers):
            assert headers["Authorization"] == "Bearer synthetic"
            assert b"private" not in body and b"synthetic" not in body
            assert json.loads(body)["agent_type"] == "custom"
            calls.append(path)

        def getresponse(self):
            return type("Redirect", (), {"status": 307})()

        def close(self):
            pass

    monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", "synthetic")
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "https://example.test/loki")
    monkeypatch.setattr(http.client, "HTTPSConnection", Connection)
    for origin in ("http://example.test", "https://other.test"):
        with pytest.raises(ValueError):
            upload(origin, sample())
    with pytest.raises(http.client.HTTPException):
        upload("https://example.test", sample())
    assert calls == ["/trace/v1/events"]


def test_collector_owner_boundary_validation_and_deduplication(tmp_path):
    app = FastAPI()
    collector = Collector(tmp_path / "trace.db")
    app.include_router(collector.router())

    @app.middleware("http")
    async def authorize(request: Request, call_next):
        request.state.user_id = "alice"
        request.state.user_role = request.headers.get("role")
        return await call_next(request)

    path = "/trace/v1/events"
    payload = sample()
    with TestClient(app) as client:
        assert client.post(path, json=payload).status_code == 403
        client.headers["role"] = "viewer"
        assert client.post(path, json=payload).status_code == 403
        client.headers["role"] = "user"
        for extra in ({"cwd": "private"}, {"agent_type": "raw"}, {"session": "abc"}):
            response = client.post(path, json={**payload, **extra})
            assert response.status_code == 422 and not response.content
        assert client.post(path, content=b"x" * 2049).status_code == 413
        for _ in range(2):
            assert client.post(path, json=payload).status_code == 204
    query = {"session_id": payload["session"], "agent_id": payload["agent"]}
    rows = [dict(query, user_id=user) for user in ("alice", "bob")]
    collector.enrich(rows)
    assert rows[0]["trace_events"] == 1 and rows[0]["agent_type"] == "custom"
    assert "trace_events" not in rows[1]
    collector.clear()
    cleared = dict(query, user_id="alice")
    collector.enrich([cleared])
    assert "trace_events" not in cleared


def test_titles_work_without_hooks_and_stay_owner_scoped(tmp_path):
    collector = Collector(tmp_path / "trace.db")
    sid = "a" * 64

    def titles():
        rows = [{"user_id": owner, "session_id": sid} for owner in ("alice", "bob")]
        collector.enrich(rows)
        return [row.get("title") for row in rows]

    collector.rename("alice", sid, "  A project  ")
    assert titles() == ["A project", None]
    collector.rename("alice", sid, "   ")
    assert titles() == [None, None]
    with pytest.raises(ValueError):
        collector.rename("alice", sid, "a" * 81)
    collector.rename("bob", sid, "Session")
    collector.clear()
    assert titles() == [None, None]
