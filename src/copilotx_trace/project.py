"""Reversible, current-directory-only Claude Code configuration."""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
from pathlib import Path

from .hook import KINDS
from .store import trace_home

HINT = "CLAUDE_CODE_GATEWAY_HINT_HEADERS"


class ProjectError(Exception):
    """Configuration cannot be safely modified."""


def project_home() -> Path:
    identity = os.path.normcase(str(Path.cwd().resolve()))
    return trace_home() / "projects" / hashlib.sha256(identity.encode()).hexdigest()[:24]


def _read(path: Path) -> dict:
    def unique(pairs):
        result = dict(pairs)
        if len(result) != len(pairs):
            raise ProjectError(f"Duplicate JSON keys in {path}; no changes made.")
        return result

    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"), object_pairs_hook=unique)
    except FileNotFoundError:
        return {}
    except (ValueError, RecursionError) as exc:
        raise ProjectError(f"Invalid JSON in {path}; no changes made.") from exc
    if not isinstance(data, dict):
        raise ProjectError(f"Expected a JSON object in {path}.")
    return data


def _write(path: Path, data: dict) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    content = json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as temp:
        name = Path(temp.name)
    try:
        name.write_text(content, encoding="utf-8")
        name.replace(path)
    finally:
        name.unlink(missing_ok=True)


def _trace_commands(config: dict) -> dict:
    hooks = config.get("hooks", {})
    if not isinstance(hooks, dict) or not isinstance(config.get("env", {}), dict):
        raise ProjectError("Expected hooks and env to be JSON objects.")
    found = {}
    for kind in (*KINDS, "PostToolUse"):
        groups = hooks.get(kind, [])
        if not isinstance(groups, list):
            raise ProjectError(f"Expected an array of {kind} hooks.")
        for group in groups:
            if not isinstance(group, dict) or not isinstance(group.get("hooks"), list):
                raise ProjectError(f"Malformed {kind} hook group.")
            for action in group["hooks"]:
                if not isinstance(action, dict):
                    raise ProjectError(f"Malformed {kind} hook.")
                args = action.get("args", [])
                if not isinstance(args, list):
                    raise ProjectError(f"Malformed {kind} hook arguments.")
                if "copilotx_trace.hook" in args or "copilotx_trace.hook" in str(
                    action.get("command", "")
                ):
                    if kind in found or len(group["hooks"]) != 1:
                        raise ProjectError(f"Ambiguous Trace hooks in {kind}; inspect manually.")
                    found[kind] = group
    return found


def check_runtime() -> None:
    # Never run a command taken from project settings during diagnostics.
    check = subprocess.run(
        [sys.executable, "-I", "-c", "import copilotx_trace.hook"],
        capture_output=True,
        timeout=10,
        check=False,
    )
    if check.returncode:
        raise ProjectError("Hook unavailable in isolated Python. Install in a virtual environment.")


class Project:
    def __init__(self):
        self.home = project_home()
        self.path = Path.cwd() / ".claude" / "settings.local.json"
        self.state_path = self.home / "installation.json"
        if Path.cwd().resolve() == Path.home().resolve():
            raise ProjectError("Run --project from a project directory, not your home directory.")
        if self.path.resolve() != Path.cwd().resolve() / ".claude" / "settings.local.json":
            raise ProjectError("Refusing to follow a linked Claude configuration.")
        if self.home.is_relative_to(Path.cwd().resolve()):
            raise ProjectError("Choose a private COPILOTX_TRACE_HOME outside the project.")
        self.state = _read(self.state_path)
        if self.state and not {
            "groups",
            "hint",
            "existed",
            "had_hooks",
            "had_env",
            "existing_lists",
        }.issubset(self.state):
            raise ProjectError("Incomplete Trace installation state; inspect the private backup.")
        self.original = self.path.read_bytes() if self.path.exists() else None
        self.config = _read(self.path)
        self.found = _trace_commands(self.config)

    def status(self) -> str:
        if not self.state:
            return "unmanaged hooks" if self.found else "not initialized"
        if self.state.get("disabled"):
            return "conflict" if self.found else "disabled"
        if self.found != self.state.get("groups") or not KINDS.keys() <= self.found.keys():
            return "configuration changed"
        return "enabled"

    def doctor(self) -> None:
        if self.status() != "enabled":
            raise ProjectError(
                f"Project hooks: {self.status()}. Run init --project or inspect settings."
            )
        if self.config.get("disableAllHooks") or self.config.get("env", {}).get(HINT) != "1":
            raise ProjectError("Hooks or gateway hint headers are disabled.")
        shared = _read(self.path.with_name("settings.json"))
        if shared.get("disableAllHooks") or _trace_commands(shared):
            raise ProjectError("Shared Claude settings disable hooks or duplicate Trace.")
        if any(g["hooks"][0]["command"] != sys.executable for g in self.found.values()):
            raise ProjectError("Interpreter changed. Use the original Trace environment.")
        check_runtime()
        db = sqlite3.connect((self.home / "trace.db").as_uri() + "?mode=ro", uri=True)
        try:
            db.execute("SELECT timestamp FROM events LIMIT 1")
        finally:
            db.close()

    def _save(self) -> Path | None:
        current = self.path.read_bytes() if self.path.exists() else None
        if current != self.original:
            raise ProjectError("Settings changed during setup; retry.")
        backup = None
        if current is not None:
            with tempfile.NamedTemporaryFile(
                dir=self.home, prefix="settings-", suffix=".bak", delete=False
            ) as file:
                file.write(current)
                backup = Path(file.name)
        if not self.config and not self.state["existed"]:
            self.path.unlink(missing_ok=True)
        else:
            _write(self.path, self.config)
        return backup

    def enable(self, settings: dict) -> Path | None:
        check_runtime()
        shared = _read(self.path.with_name("settings.json"))
        if _trace_commands(shared):
            raise ProjectError(
                "Trace already configured in project settings.json; avoid duplicates."
            )
        if shared.get("disableAllHooks") or self.config.get("disableAllHooks"):
            raise ProjectError("Claude hooks are disabled; no changes made.")
        groups = {name: values[0] for name, values in settings["hooks"].items()}
        if self.status() == "enabled":
            if groups != self.found:
                raise ProjectError(
                    "Different Trace configuration. Disable it before reconfiguring."
                )
            self.doctor()
            return None
        if self.status() not in ("not initialized", "disabled"):
            raise ProjectError("Unmanaged or changed Trace hooks; inspect before enabling.")
        env = self.config.get("env", {})
        if HINT in env and not isinstance(env[HINT], str):
            raise ProjectError("Expected a string for the gateway hint setting.")
        self.state = {
            "groups": groups,
            "existed": self.original is not None,
            "hint": env.get(HINT),
            "had_env": "env" in self.config,
            "had_hooks": "hooks" in self.config,
            "existing_lists": list(self.config.get("hooks", {})),
        }
        self.config.setdefault("env", {})[HINT] = "1"
        hooks = self.config.setdefault("hooks", {})
        for name, group in groups.items():
            hooks.setdefault(name, []).append(group)
        backup = self._save()
        _write(self.state_path, self.state)
        return backup

    def remove(self, uninstall: bool) -> Path | None:
        status = self.status()
        backup = None
        if status == "enabled":
            hooks = self.config["hooks"]
            for name, group in self.found.items():
                hooks[name].remove(group)
                if not hooks[name] and name not in self.state["existing_lists"]:
                    del hooks[name]
            if not hooks and not self.state["had_hooks"]:
                del self.config["hooks"]
            env = self.config.get("env", {})
            if env.get(HINT) == "1":
                if self.state["hint"] is None:
                    del env[HINT]
                else:
                    env[HINT] = self.state["hint"]
                if not env and not self.state["had_env"]:
                    del self.config["env"]
            backup = self._save()
            self.state["disabled"] = True
            _write(self.state_path, self.state)
        elif status not in ("disabled", "not initialized"):
            raise ProjectError("Trace hooks were changed or are unmanaged; no settings removed.")
        if uninstall:
            self.state_path.unlink(missing_ok=True)
        return backup
