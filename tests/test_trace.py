import json
import subprocess
from pathlib import Path

import pytest
from typer.testing import CliRunner

from copilotx_trace.cli import app
from copilotx_trace.hook import normalize
from copilotx_trace.store import events, record, sessions

runner = CliRunner()


def test_generated_hooks_store_only_metadata(tmp_path, monkeypatch):
    home = tmp_path / "test traces"
    monkeypatch.setenv("COPILOTX_TRACE_HOME", str(home))
    result = runner.invoke(app, ["init"])
    assert result.exit_code == 0, result.output
    path = Path(result.stdout.strip())
    hooks = json.loads(path.read_text(encoding="utf-8"))["hooks"]
    sample = {
        "session_id": "private-session",
        "prompt_id": "private-prompt",
        "agent_id": "private-agent",
        "agent_type": "Explore",
        "prompt": "private-content",
        "cwd": "private-path",
        "last_assistant_message": "private-response",
        "tool_input": {"file": "private-file"},
    }
    for name in ("SessionStart", "UserPromptSubmit", "SubagentStart", "SubagentStop", "SessionEnd"):
        command = hooks[name][0]["hooks"][0]
        result = subprocess.run(
            [command["command"], *command["args"]],
            input=json.dumps({**sample, "hook_event_name": name}),
            cwd=tmp_path,
            text=True,
            capture_output=True,
            check=True,
        )
        assert not result.stdout and not result.stderr
    (summary,) = json.loads(runner.invoke(app, ["sessions", "--json"]).stdout)
    assert summary["agents"] == summary["submissions"] == 1
    assert summary["events"] == 5
    history = runner.invoke(app, ["events", summary["session"], "--json", "--limit", "3"])
    start, stop, end = json.loads(history.stdout)
    assert start["agent_type"] == "Explore"
    assert start["agent"] == stop["agent"] and start["agent"] is not None
    assert end["kind"] == "session.end"
    assert b"private-" not in (home / "trace.db").read_bytes()


def test_session_scoping_and_parent_correlation(tmp_path):
    base = {"hook_event_name": "SubagentStart", "agent_id": "A", "session_id": "one"}
    first = normalize(base)
    child = normalize({**base, "agent_id": "B", "parent_agent_id": "A"})
    other = normalize({**base, "session_id": "two"})
    for event in (first, child, other):
        record(tmp_path, event)
    assert first.agent == child.parent != other.agent
    assert sessions(tmp_path, 1)[0]["session"] == other.session
    assert len(events(tmp_path, first.session, 5)) == 2
    assert events(tmp_path, other.session, 5)[0]["prompt"] is None


def test_init_preserves_existing_settings(tmp_path, monkeypatch):
    monkeypatch.setenv("COPILOTX_TRACE_HOME", str(tmp_path))
    path = tmp_path / "claude-hooks.json"
    path.write_text("custom", encoding="utf-8")
    assert runner.invoke(app, ["init"]).exit_code == 1
    assert path.read_text(encoding="utf-8") == "custom"


@pytest.mark.parametrize(
    "event",
    [
        {"session_id": "s", "hook_event_name": "Unknown"},
        {"session_id": "s", "hook_event_name": "SubagentStart"},
        {"session_id": "../../outside", "hook_event_name": "SessionStart"},
    ],
)
def test_rejects_invalid_identifiers_and_events(event):
    with pytest.raises(ValueError):
        normalize(event)
