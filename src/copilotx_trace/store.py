"""Local event storage. Only normalized metadata crosses this boundary."""

from __future__ import annotations

import os
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path


def trace_home() -> Path:
    value = os.getenv("COPILOTX_TRACE_HOME")
    return Path(value).expanduser().resolve() if value else Path.home() / ".copilotx-trace"


@dataclass(frozen=True)
class Event:
    timestamp: str
    framework: str
    session: str
    kind: str
    prompt: str | None
    agent: str | None
    parent: str | None
    agent_type: str | None


@contextmanager
def database(home: Path) -> Iterator[sqlite3.Connection]:
    home.mkdir(mode=0o700, parents=True, exist_ok=True)
    db = sqlite3.connect(home / "trace.db", timeout=2)
    db.row_factory = sqlite3.Row
    try:
        with db:
            db.execute(
                """CREATE TABLE IF NOT EXISTS events (
                    id INTEGER PRIMARY KEY, timestamp TEXT NOT NULL,
                    framework TEXT NOT NULL, session TEXT NOT NULL, kind TEXT NOT NULL,
                    prompt TEXT, agent TEXT, parent TEXT, agent_type TEXT
                )"""
            )
            db.execute("CREATE INDEX IF NOT EXISTS by_session ON events(session, id)")
            yield db
    finally:
        db.close()


def record(home: Path, event: Event) -> None:
    with database(home) as db:
        db.execute(
            """INSERT INTO events
               (timestamp, framework, session, kind, prompt, agent, parent, agent_type)
               VALUES (:timestamp, :framework, :session, :kind, :prompt, :agent, :parent, :agent_type)""",
            vars(event),
        )


def sessions(home: Path, limit: int) -> list[dict]:
    with database(home) as db:
        rows = db.execute(
            """SELECT session, framework, MAX(timestamp) AS last_event,
                      SUM(kind='prompt.submit') AS submissions, COUNT(DISTINCT agent) AS agents,
                      COUNT(*) AS events
               FROM events GROUP BY session, framework ORDER BY MAX(id) DESC LIMIT ?""",
            (limit,),
        )
        return [dict(row) for row in rows]


def events(home: Path, session: str, limit: int) -> list[dict]:
    with database(home) as db:
        rows = db.execute(
            """SELECT timestamp, kind, prompt, agent, parent, agent_type FROM events
               WHERE session=? ORDER BY id DESC LIMIT ?""",
            (session, limit),
        )
        return [dict(row) for row in reversed(rows.fetchall())]
