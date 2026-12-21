"""Standalone CLI, also exposed by the optional CopilotX integration."""

from __future__ import annotations

import json
import re
import shutil
import sqlite3
import subprocess
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import typer
from rich.console import Console
from rich.table import Table

from . import store
from .hook import KINDS
from .project import Project, ProjectError, project_home
from .sync import origin_host

app = typer.Typer(help="Inspect local agent metadata.", no_args_is_help=True)


@contextmanager
def local_errors() -> Iterator[None]:
    try:
        yield
    except (OSError, sqlite3.Error, ProjectError, subprocess.TimeoutExpired) as exc:
        typer.echo(f"Trace error: {exc}", err=True)
        raise typer.Exit(1) from exc


def settings(
    home: Path,
    origin: str = "",
    user: str = "",
    *,
    name: str = "",
    roles: str = "",
    owner: str = "",
) -> dict:
    command = {
        "type": "command",
        "command": sys.executable,
        "args": ["-I", "-m", "copilotx_trace.hook", str(home), *([origin, user] if origin else [])],
        "timeout": 5,
    }
    if name:
        command["args"].extend(["--local", name, roles, owner])
    hooks = {kind: [{"hooks": [command]}] for kind in KINDS}
    if roles:
        hooks["PostToolUse"] = [{"matcher": "^Agent$", "hooks": [command]}]
    return {"hooks": hooks}


@app.command()
def init(
    project: bool = typer.Option(False, "--project", help="Configure Claude in this directory."),
    origin: str = typer.Option("", "--sync-origin", help="Opt in to same-origin HTTPS sync."),
    user: str = typer.Option("", "--user", help="Gateway user ID for scoped digests."),
    name: str = typer.Option("", "--name", help="Local project alias."),
    roles: str = typer.Option("", "--roles", help="Allowed role prefixes, separated by commas."),
    owner: str = typer.Option("", "--local-owner", help="Local gateway user for digest matching."),
) -> None:
    """Create a standalone --settings file, or merge local settings with --project."""
    if bool(origin) != bool(user.strip()):
        raise typer.BadParameter("Supply --sync-origin and --user together.")
    if name or roles or owner:
        if not project or origin or not re.fullmatch(r"[\w.-]{1,64}", name):
            raise typer.BadParameter("Use --project --name ALIAS without remote sync.")
        if roles and not all(
            re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{0,39}", r) for r in roles.split(",")
        ):
            raise typer.BadParameter("Use comma-separated role names without spaces.")
        if owner and not re.fullmatch(r"[\w.@-]{1,128}", owner):
            raise typer.BadParameter("Invalid local owner.")
    if origin:
        try:
            origin_host(origin)
        except ValueError as exc:
            raise typer.BadParameter("Expected an HTTPS origin without a path.") from exc
    with local_errors():
        target = Project() if project else None
        home = target.home if target else store.trace_home()
        with store.database(home):
            pass
        if target:
            backup = target.enable(
                settings(home, origin, user, name=name, roles=roles, owner=owner)
            )
            if backup:
                typer.echo(f"Backup: {backup}")
            typer.echo(f"Project settings: {target.path}")
            typer.echo(f"Trace directory: {home}")
            typer.echo("HTTPS sync enabled." if origin else "Local metadata only.")
            typer.echo("Start a new Claude Code session to load the hooks.")
            return
        path = home / "claude-hooks.json"
        content = json.dumps(settings(home, origin, user), ensure_ascii=False, indent=2) + "\n"
        if path.exists():
            if path.read_text(encoding="utf-8") != content:
                typer.echo(f"Refusing to overwrite different settings: {path}", err=True)
                raise typer.Exit(1)
        else:
            with path.open("x", encoding="utf-8") as file:
                file.write(content)
    typer.echo(str(path))


@app.command()
def status(project: bool = typer.Option(False, "--project")) -> None:
    """Show local storage and hook configuration, without creating files."""
    with local_errors():
        target = Project() if project else None
    home = target.home if target else store.trace_home()
    path = target.path if target else home / "claude-hooks.json"
    typer.echo(f"Trace directory: {home}")
    typer.echo("Database: " + ("present" if (home / "trace.db").is_file() else "missing"))
    typer.echo("Hook settings: " + (str(path) if path.is_file() else "not initialized"))
    if target:
        expected = len(target.state.get("groups", KINDS))
        typer.echo(f"Project hooks: {target.status()} ({len(target.found)}/{expected})")
        if target.status() == "enabled":
            args = target.found["SessionStart"]["hooks"][0]["args"]
            typer.echo("Mode: HTTPS sync" if len(args) == 6 else "Mode: local metadata only")
            if len(args) == 8:
                typer.echo(f"Project: {args[5]}")


@app.command()
def agents(
    project: bool = typer.Option(False, "--project"),
    as_json: bool = typer.Option(False, "--json"),
) -> None:
    """Report local agent lifecycle coverage and role/task attribution."""
    with local_errors():
        rows = store.agents(project_home() if project else store.trace_home())
    if not as_json:
        started = sum(bool(x["starts"]) for x in rows)
        paired = sum(x["state"] == "paired" for x in rows)
        typer.echo(
            f"Paired: {paired}/{started} started IDs | Incomplete or ambiguous: {len(rows) - paired}"
        )
        rows = [
            {k: v for k, v in x.items() if k in ("agent", "role", "task", "state", "seconds")}
            for x in rows
        ]
    display(rows, as_json)


@app.command()
def doctor(project: bool = typer.Option(True, "--project/--standalone")) -> None:
    """Check local setup without executing project commands or sending data."""
    with local_errors():
        if project:
            Project().doctor()
        else:
            from .project import check_runtime

            check_runtime()
            if not (store.trace_home() / "claude-hooks.json").is_file():
                raise ProjectError("Run init first.")
        if not shutil.which("claude"):
            raise ProjectError("Claude Code not found on PATH.")
    typer.echo("Local checks passed. No network or live session was tested.")


def remove_project(project: bool, uninstall: bool) -> None:
    if not project:
        raise typer.BadParameter("Pass --project from the configured directory.")
    with local_errors():
        backup = Project().remove(uninstall)
    if backup:
        typer.echo(f"Backup: {backup}")
    typer.echo("Project hooks removed." if uninstall else "Project hooks disabled.")
    typer.echo("Local events and backups retained. Restart Claude Code.")


@app.command()
def disable(project: bool = typer.Option(False, "--project")) -> None:
    """Pause project tracing. Re-enable with init --project."""
    remove_project(project, False)


@app.command()
def uninstall(project: bool = typer.Option(False, "--project")) -> None:
    """Remove project integration, not the Python package or event history."""
    remove_project(project, True)


def display(rows: list[dict], as_json: bool) -> None:
    if as_json:
        typer.echo(json.dumps(rows, ensure_ascii=False))
    elif rows:
        labels = {"last_event": "Last (UTC)", "timestamp": "Time (UTC)", "submissions": "Submits"}
        table = Table(padding=(0, 1))
        keys = [key for key in rows[0] if key != "framework"]
        for key in keys:
            table.add_column(
                labels.get(key, key.replace("_", " ").title()), no_wrap=key == "session"
            )
        for row in rows:
            cells = []
            for key in keys:
                value = row[key]
                if key in ("timestamp", "last_event"):
                    value = value[5:19].replace("T", " ")
                elif key in ("prompt", "agent", "parent") and value:
                    value = value[:8]
                cells.append(str(value) if value is not None else "-")
            table.add_row(*cells)
        Console(markup=False, highlight=False).print(table)
    else:
        typer.echo("No matching events.")


@app.command()
def sessions(
    project: bool = typer.Option(False, "--project"),
    limit: int = typer.Option(20, min=1, max=500),
    as_json: bool = typer.Option(False, "--json"),
) -> None:
    """List recent sessions, submission events and distinct subagents."""
    with local_errors():
        display(store.sessions(project_home() if project else store.trace_home(), limit), as_json)


@app.command()
def events(
    session: str,
    project: bool = typer.Option(False, "--project"),
    limit: int = typer.Option(100, min=1, max=1000),
    as_json: bool = typer.Option(False, "--json"),
) -> None:
    """List the latest events in chronological order for a local session digest."""
    with local_errors():
        home = project_home() if project else store.trace_home()
        display(store.events(home, session, limit), as_json)
