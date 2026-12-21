"""Opt-in, same-origin transmission of a closed set of trace fields."""

from __future__ import annotations

import hashlib
import http.client
import json
import os
from urllib.parse import urlsplit

from .store import Event

AGENT_TYPES = (
    "Explore",
    "Plan",
    "general-purpose",
    "claude-code-guide",
    "statusline-setup",
    "custom",
)


def origin_host(origin: str) -> str:
    url = urlsplit(origin)
    if (
        url.scheme != "https"
        or not url.hostname
        or url.username is not None
        or url.path
        or url.query
        or url.fragment
        or url.port == 0
    ):
        raise ValueError("Expected an HTTPS origin without a path")
    return url.netloc


def metadata(event: Event, source: dict, user: str) -> dict:
    # Match the gateway's existing per-user namespace without transmitting raw IDs.
    def digest(scope: str, kind: str, value: str) -> str:
        return hashlib.sha256(f"{scope}\0{kind}\0{value}".encode()).hexdigest()

    session = digest(user, "session", source["session_id"])
    data = {"session": session, "kind": event.kind, "timestamp": event.timestamp}
    if event.prompt:
        data["prompt"] = digest(session, "prompt", source["prompt_id"])
    if event.agent:
        data["agent"] = digest(session, "agent", source["agent_id"])
        data["agent_type"] = event.agent_type if event.agent_type in AGENT_TYPES else "custom"
        if event.parent:
            data["parent"] = digest(session, "agent", source["parent_agent_id"])
    return data


def upload(origin: str, payload: dict) -> None:
    host = origin_host(origin)
    base = urlsplit(os.environ.get("ANTHROPIC_BASE_URL", ""))
    token = os.environ.get("ANTHROPIC_AUTH_TOKEN")
    if not token or base.scheme != "https" or base.netloc != host:
        raise ValueError("Missing credentials or mismatched origin")
    conn = http.client.HTTPSConnection(host, timeout=1.5)
    try:
        conn.request(
            "POST",
            "/trace/v1/events",
            json.dumps(payload).encode(),
            {
                "Authorization": "Bearer " + token,
                "Content-Type": "application/json",
            },
        )
        response = conn.getresponse()
        if response.status != 204:
            raise http.client.HTTPException(f"Trace HTTP {response.status}")
    finally:
        conn.close()
