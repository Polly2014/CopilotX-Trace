import json
import subprocess

import pytest
from typer.testing import CliRunner

from copilotx_trace.cli import app
from copilotx_trace.hook import KINDS
from copilotx_trace.project import HINT, project_home

runner = CliRunner()


@pytest.fixture
def project(tmp_path, monkeypatch):
    root = tmp_path / "project with spaces"
    root.mkdir()
    monkeypatch.chdir(root)
    monkeypatch.setenv("COPILOTX_TRACE_HOME", str(tmp_path / "private"))
    return root / ".claude" / "settings.local.json"


def run(command, *options):
    result = runner.invoke(app, [command, "--project", *options])
    assert result.exit_code == 0, result.output
    return result.stdout


def test_project_merge_backup_reconfigure_and_remove(project, monkeypatch):
    project.parent.mkdir()
    original = {
        "env": {HINT: "0", "OTHER": "unchanged"},
        "enabledPlugins": {"demo": True},
        "hooks": {
            "SessionStart": [{"hooks": [{"type": "command", "command": "other"}]}],
            "SessionEnd": [],
        },
    }
    raw = json.dumps(original).encode("utf-8-sig")
    project.write_bytes(raw)
    run("init")
    first = project.read_bytes()
    data = json.loads(first)
    assert data["env"][HINT] == "1"
    assert data["hooks"]["SessionStart"][0] == original["hooks"]["SessionStart"][0]
    assert set(data["hooks"]) == set(KINDS)
    assert len(data["hooks"]["SessionStart"]) == 2
    run("init")
    assert project.read_bytes() == first
    (backup,) = project_home().glob("*.bak")
    assert backup.read_bytes() == raw
    monkeypatch.setattr("copilotx_trace.cli.shutil.which", lambda name: "claude")
    run("doctor")
    assert "5/5" in run("status")
    run("disable")
    assert json.loads(project.read_bytes()) == original
    assert "disabled" in run("status")
    run("init")
    updated = json.loads(project.read_bytes())
    updated["env"]["manual"] = "later"
    updated["env"][HINT] = "changed"
    project.write_text(json.dumps(updated))
    run("uninstall")
    original["env"].update({"manual": "later", HINT: "changed"})
    assert json.loads(project.read_bytes()) == original
    assert not (project_home() / "installation.json").exists()


def test_new_project_is_local_and_separate(project, monkeypatch):
    run("init")
    action = json.loads(project.read_bytes())["hooks"]["SessionStart"][0]["hooks"][0]
    assert action["args"][-1] == str(project_home())
    subprocess.run(
        [action["command"], *action["args"]],
        input=b'{"session_id":"project-test","hook_event_name":"SessionStart"}',
        check=True,
    )
    (session,) = json.loads(run("sessions", "--json"))
    assert json.loads(run("events", session["session"], "--json"))[0]["kind"] == "session.start"
    run("uninstall")
    assert not project.exists()
    assert len(json.loads(run("sessions", "--json"))) == 1
    other = project.parent.parent.parent / "other"
    other.mkdir()
    monkeypatch.chdir(other)
    assert json.loads(run("sessions", "--json")) == []


@pytest.mark.parametrize(
    "raw",
    [
        "{",
        "[]",
        '{"env":{},"env":{}}',
        '{"hooks":null}',
        '{"disableAllHooks":true}',
        '{"hooks":{"SessionStart":123}}',
    ],
)
def test_invalid_settings_are_untouched(project, raw):
    project.parent.mkdir()
    project.write_text(raw)
    assert runner.invoke(app, ["init", "--project"]).exit_code == 1
    assert project.read_text() == raw


def test_drift_and_unmanaged_hooks_are_not_overwritten(project):
    run("init")
    data = json.loads(project.read_bytes())
    data["hooks"]["SessionStart"][0]["hooks"][0]["timeout"] = 42
    project.write_text(json.dumps(data))
    for cmd in ("init", "doctor", "uninstall", "disable"):
        assert runner.invoke(app, [cmd, "--project"]).exit_code == 1
        assert json.loads(project.read_bytes()) == data
    project.rename(project.with_name("settings.json"))
    assert runner.invoke(app, ["init", "--project"]).exit_code == 1
    assert not project.exists()


def test_local_roles_join_dispatch_out_of_order_and_keep_private_fields_out(project):
    opts = ("--name", "Example", "--roles", "probe,review-bot", "--local-owner", "demo")
    run("init", *opts)
    hooks = json.loads(project.read_bytes())["hooks"]
    assert hooks["PostToolUse"][0]["matcher"] == "^Agent$"
    assert "6/6" in run("status")

    def emit(kind, sid, aid, name="probe-123456789"):
        action = hooks[kind][0]["hooks"][0]
        event = {"hook_event_name": kind, "session_id": sid, "agent_type": "Explore"}
        if kind == "PostToolUse":
            event.update(
                tool_name="Agent",
                tool_input={"name": name, "prompt": "SECRET_PAYLOAD"},
                tool_response={"agentId": aid, "content": "SECRET_RESULT"},
            )
        else:
            event["agent_id"] = aid
        subprocess.run(
            [action["command"], *action["args"]], input=json.dumps(event).encode(), check=True
        )

    emit("SubagentStart", "one", "child")
    emit("SubagentStop", "one", "child")
    emit("PostToolUse", "one", "child")
    emit("PostToolUse", "two", "child", "review-bot-123456789")
    emit("SubagentStart", "two", "child")
    emit("PostToolUse", "two", "other", "private-role-123456789")
    unknown, missing, paired = json.loads(run("agents", "--json"))
    assert paired["role"] == "probe" and paired["state"] == "paired"
    assert missing["role"] == "review-bot" and missing["seconds"] is None
    assert missing["state"] == "missing_stop" and missing["task"] == paired["task"]
    assert unknown["task"] is None and unknown["role"] is None
    assert paired["agent"] != missing["agent"]
    raw = (project_home() / "trace.db").read_bytes()
    for value in (b"123456789", b"SECRET_", b"private-role"):
        assert value not in raw
    emit("PostToolUse", "one", "child", "probe-98765")
    conflict = json.loads(run("agents", "--json"))[0]
    assert conflict["state"] == "conflict" and conflict["task"] is None
    run("uninstall")
    assert not project.exists()


def test_roles_refuse_remote_sync_and_invalid_rules(project):
    for args in (
        ["--roles", "probe"],
        ["--name", "Example", "--roles", "*"],
        ["--name", "Example", "--sync-origin", "https://example.org", "--user", "owner"],
    ):
        assert runner.invoke(app, ["init", "--project", *args]).exit_code != 0
    assert not project.exists()
