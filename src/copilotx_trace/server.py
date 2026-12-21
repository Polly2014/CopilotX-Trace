"""Optional collector mounted behind CopilotX authentication."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path

from fastapi import APIRouter, Request, Response
from fastapi.concurrency import run_in_threadpool
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, ValidationError

from .hook import KINDS
from .store import lifecycle
from .sync import AGENT_TYPES

DIGEST = r"^[a-f0-9]{64}$"


class LocalProjects:
    """Read opt-in local project DBs on the same host, never via the upload endpoint."""

    def __init__(self, paths: list[Path]):
        self.paths = paths

    def enrich(self, rows: list[dict]) -> None:
        sessions: dict[str, set[str]] = {}
        agents: dict[tuple, list] = {}
        for path in self.paths:
            with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
                db.row_factory = sqlite3.Row
                db.execute("BEGIN")
                for session, project in db.execute(
                    "SELECT DISTINCT session_key, project FROM attribution WHERE session_key IS NOT NULL"
                ):
                    sessions.setdefault(session, set()).add(project)
                for item in lifecycle(db):
                    if item["session_key"] and item["agent_key"]:
                        key = item["session_key"], item["agent_key"]
                        agents.setdefault(key, []).append(item)
        for row in rows:
            session = row["session_id"]
            aliases = sessions.get(session, set())
            if len(aliases) != 1:
                continue
            row["project"] = next(iter(aliases))
            matches = agents.get((session, row.get("agent_id")), [])
            if len(matches) != 1:
                continue
            agent = matches[0]
            row.update(role=agent["role"], task=agent["task"], lifecycle_state=agent["state"])
            if agent["agent_type"] in AGENT_TYPES:
                row["agent_type"] = agent["agent_type"]
            if agent["state"] == "paired":
                row.update(agent_started=agent["started"], agent_stopped=agent["stopped"])
            else:
                row.pop("agent_started", None)
                row.pop("agent_stopped", None)


class Metadata(BaseModel):
    model_config = ConfigDict(extra="forbid")
    timestamp: AwareDatetime
    kind: str
    session: str = Field(pattern=DIGEST)
    prompt: str | None = Field(None, pattern=DIGEST)
    agent: str | None = Field(None, pattern=DIGEST)
    parent: str | None = Field(None, pattern=DIGEST)
    agent_type: str | None = None


class Collector:
    def __init__(self, path: Path):
        self.path = path
        with closing(sqlite3.connect(path)) as db:
            db.execute(
                """CREATE TABLE IF NOT EXISTS lifecycle (
                    owner TEXT NOT NULL, session TEXT NOT NULL, timestamp TEXT NOT NULL,
                    kind TEXT NOT NULL, prompt TEXT, agent TEXT, parent TEXT, agent_type TEXT,
                    PRIMARY KEY (owner, session, timestamp, kind, agent)
                )"""
            )
            db.execute(
                """CREATE UNIQUE INDEX IF NOT EXISTS lifecycle_session_events
                   ON lifecycle(owner, session, timestamp, kind, IFNULL(prompt,''))
                   WHERE agent IS NULL"""
            )
            db.execute(
                """CREATE TABLE IF NOT EXISTS session_titles (
                    owner TEXT NOT NULL, session TEXT NOT NULL, title TEXT NOT NULL,
                    PRIMARY KEY (owner, session)
                )"""
            )

    def rename(self, owner: str, session: str, title: str) -> None:
        """The host must verify session ownership before calling this method."""
        title = title.strip()
        if len(title) > 80 or not title.isprintable():
            raise ValueError("Invalid title")
        with closing(sqlite3.connect(self.path)) as db, db:
            if title:
                db.execute(
                    """INSERT INTO session_titles VALUES (?, ?, ?)
                       ON CONFLICT(owner, session) DO UPDATE SET title=excluded.title""",
                    (owner, session, title),
                )
            else:
                db.execute(
                    "DELETE FROM session_titles WHERE owner=? AND session=?", (owner, session)
                )

    def insert(self, owner: str, event: Metadata) -> None:
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute(
                """INSERT INTO lifecycle(owner, session, timestamp, kind, prompt, agent, parent, agent_type)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT DO NOTHING""",
                (
                    owner,
                    event.session,
                    event.timestamp.isoformat(),
                    event.kind,
                    event.prompt,
                    event.agent,
                    event.parent,
                    event.agent_type,
                ),
            )

    def enrich(self, rows: list[dict]) -> None:
        """Only join sessions already authorized and paged by the gateway."""
        with closing(sqlite3.connect(self.path)) as db:
            for owner, session in {(r["user_id"], r["session_id"]) for r in rows}:
                agents = {}
                count = 0
                for kind, agent, label, stamp in db.execute(
                    """SELECT kind, agent, agent_type, timestamp FROM lifecycle
                       WHERE owner=? AND session=? ORDER BY timestamp""",
                    (owner, session),
                ):
                    count += 1
                    if agent:
                        item = agents.setdefault(agent, {})
                        if label != "custom" or "agent_type" not in item:
                            item["agent_type"] = label
                        item["agent_started" if kind == "agent.start" else "agent_stopped"] = stamp
                title = db.execute(
                    "SELECT title FROM session_titles WHERE owner=? AND session=?", (owner, session)
                ).fetchone()
                for row in rows:
                    if row["user_id"] == owner and row["session_id"] == session:
                        if title:
                            row["title"] = title[0]
                        if count:
                            row["trace_events"] = count
                        row.update(agents.get(row.get("agent_id"), {}))

    def clear(self) -> None:
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("DELETE FROM lifecycle")
            db.execute("DELETE FROM session_titles")

    def router(self) -> APIRouter:
        router = APIRouter()

        @router.post("/trace/v1/events", status_code=204)
        async def ingest(request: Request) -> Response:
            owner = getattr(request.state, "user_id", None)
            if not owner or getattr(request.state, "user_role", None) not in ("admin", "user"):
                return Response(status_code=403)
            raw = bytearray()
            async for chunk in request.stream():
                if len(raw) + len(chunk) > 2048:
                    return Response(status_code=413)
                raw.extend(chunk)
            try:
                event = Metadata.model_validate_json(raw)
            except ValidationError:
                return Response(status_code=422)
            if event.kind not in KINDS.values():
                return Response(status_code=422)
            if event.kind.startswith("agent."):
                if not event.agent or event.agent_type not in AGENT_TYPES:
                    return Response(status_code=422)
            elif any(v is not None for v in (event.agent, event.parent, event.agent_type)):
                return Response(status_code=422)
            await run_in_threadpool(self.insert, owner, event)
            return Response(status_code=204)

        return router
