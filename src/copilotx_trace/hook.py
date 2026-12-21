"""Claude Code stdin adapter. Do not log payloads or include them in errors."""

from __future__ import annotations

import hashlib
import http.client
import json
import re
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path

from .store import Event, record

KINDS = {
    "SessionStart": "session.start",
    "UserPromptSubmit": "prompt.submit",
    "SubagentStart": "agent.start",
    "SubagentStop": "agent.stop",
    "SessionEnd": "session.end",
}


def identifier(scope: str, value: object) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[\w.:-]{1,128}", value, re.ASCII):
        raise ValueError("Invalid identifier")
    return hashlib.sha256(f"{scope}\0{value}".encode()).hexdigest()[:24]


def normalize(data: object) -> Event:
    if not isinstance(data, dict):
        raise TypeError("Expected object")
    name = data.get("hook_event_name")
    if not isinstance(name, str) or name not in KINDS:
        raise ValueError("Unknown event")
    session = identifier("claude-code", data.get("session_id"))
    agent = parent = agent_type = None
    if name in ("SubagentStart", "SubagentStop"):
        agent = identifier(session + ":agent", data.get("agent_id"))
        if data.get("parent_agent_id"):
            parent = identifier(session + ":agent", data["parent_agent_id"])
        label = data.get("agent_type")
        if isinstance(label, str) and re.fullmatch(r"[\w.:-]{1,100}", label, re.ASCII):
            agent_type = label
    prompt = identifier(session + ":prompt", data["prompt_id"]) if data.get("prompt_id") else None
    return Event(
        datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
        "claude-code",
        session,
        KINDS[name],
        prompt,
        agent,
        parent,
        agent_type,
    )


def main() -> int:
    if len(sys.argv) not in (2, 4) or not Path(sys.argv[1]).is_absolute():
        print("Expected an absolute trace directory.", file=sys.stderr)
        return 1
    try:
        payload = sys.stdin.buffer.read(4 * 1024 * 1024 + 1)
        if len(payload) > 4 * 1024 * 1024:
            raise ValueError("Oversized event")
        data = json.loads(payload)
        event = normalize(data)
    except (TypeError, ValueError, RecursionError):
        print("CopilotX Trace: invalid or oversized Claude event.", file=sys.stderr)
        return 1
    try:
        record(Path(sys.argv[1]), event)
    except (OSError, sqlite3.Error) as exc:
        print(f"CopilotX Trace: local write failed ({type(exc).__name__}).", file=sys.stderr)
        return 1
    if len(sys.argv) == 4:
        from .sync import metadata, upload

        try:
            upload(sys.argv[2], metadata(event, data, sys.argv[3]))
        except (ValueError, OSError, http.client.HTTPException) as exc:
            print(
                f"CopilotX Trace: saved locally; sync failed ({type(exc).__name__}).",
                file=sys.stderr,
            )
            return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
