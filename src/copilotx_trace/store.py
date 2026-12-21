"""Local event storage. Only normalized metadata crosses this boundary."""

from __future__ import annotations

import hashlib
import os
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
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
            db.execute("""CREATE TABLE IF NOT EXISTS attribution (
                event_id INTEGER PRIMARY KEY, project TEXT NOT NULL, role TEXT, task TEXT,
                session_key TEXT, agent_key TEXT
            )""")
            db.execute("""CREATE TABLE IF NOT EXISTS project_salts (
                project TEXT PRIMARY KEY, salt BLOB NOT NULL
            )""")
            yield db
    finally:
        db.close()


def record(
    home: Path,
    event: Event,
    *,
    project: str | None = None,
    role: str | None = None,
    task: str | None = None,
    session_key: str | None = None,
    agent_key: str | None = None,
) -> None:
    with database(home) as db:
        cursor = db.execute(
            """INSERT INTO events
               (timestamp, framework, session, kind, prompt, agent, parent, agent_type)
               VALUES (:timestamp, :framework, :session, :kind, :prompt, :agent, :parent, :agent_type)""",
            vars(event),
        )
        if project:
            if task:
                db.execute(
                    "INSERT OR IGNORE INTO project_salts VALUES (?, randomblob(32))", (project,)
                )
                salt = db.execute(
                    "SELECT salt FROM project_salts WHERE project=?", (project,)
                ).fetchone()[0]
                task = hashlib.blake2s(task.encode(), key=salt, digest_size=12).hexdigest()
            db.execute(
                "INSERT INTO attribution VALUES (?,?,?,?,?,?)",
                (cursor.lastrowid, project, role, task, session_key, agent_key),
            )


def lifecycle(db: sqlite3.Connection) -> list[dict]:
    rows = db.execute(
        """SELECT e.session, e.agent, MAX(e.agent_type) AS agent_type,
                  COUNT(DISTINCT CASE WHEN kind='agent.start' THEN timestamp END) AS starts,
                  COUNT(DISTINCT CASE WHEN kind='agent.stop' THEN timestamp END) AS stops,
                  MIN(CASE WHEN kind='agent.start' THEN timestamp END) AS started,
                  MAX(CASE WHEN kind='agent.stop' THEN timestamp END) AS stopped,
                  MIN(a.project) AS project, MIN(a.role) AS role, MIN(a.task) AS task,
                  MIN(a.session_key) AS session_key, MIN(a.agent_key) AS agent_key,
                  COUNT(DISTINCT a.project)>1 OR COUNT(DISTINCT a.role)>1
                    OR COUNT(DISTINCT a.task)>1 OR COUNT(DISTINCT a.session_key)>1 AS conflict
           FROM events e LEFT JOIN attribution a ON a.event_id=e.id
           WHERE e.agent IS NOT NULL GROUP BY e.session,e.agent ORDER BY MAX(e.id) DESC"""
    )
    result = []
    for row in rows:
        item = dict(row)
        item["seconds"] = None
        if item.pop("conflict"):
            item.update(role=None, task=None, project=None, state="conflict")
        elif not item["starts"]:
            item["state"] = "missing_start"
        elif not item["stops"]:
            item["state"] = "missing_stop"
        elif item["starts"] != 1 or item["stops"] != 1 or item["stopped"] < item["started"]:
            item["state"] = "ambiguous"
        else:
            item["state"] = "paired"
            item["seconds"] = (
                datetime.fromisoformat(item["stopped"]) - datetime.fromisoformat(item["started"])
            ).total_seconds()
        result.append(item)
    return result


def agents(home: Path) -> list[dict]:
    with database(home) as db:
        return [
            {k: v for k, v in row.items() if k not in ("session_key", "agent_key")}
            for row in lifecycle(db)
        ]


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
