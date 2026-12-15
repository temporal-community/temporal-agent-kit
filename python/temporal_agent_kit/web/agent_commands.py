"""``temporal-agent-kit agents`` and ``eval-suites``: register, list, retire and delete a running
server's agents and eval suites.

Each command is one call to the server's HTTP API, the same one the console uses, so the server
applies its registry's rules and its ``TASK_QUEUE_PREFIX`` to the CLI's requests as to anyone's.
"""

from __future__ import annotations

import json
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import Request, urlopen

from pydantic import JsonValue

from temporal_agent_kit.web.registry import load_agent_registry, load_registrations

DEFAULT_SERVER = "http://localhost:8000"
_TIMEOUT_SECONDS = 30


class AgentCommandError(Exception):
    """A request the server refused or could not be reached for."""


def add_registry(path: Path, server: str = DEFAULT_SERVER) -> list[str]:
    """Register the agents of the ``agents.toml`` at ``path``, all or none, then its eval suites,
    all or none, and return their keys.

    The file is checked on its own first, so one the registry's rules refuse registers nothing.
    The server can still refuse the suites after taking the agents, when one conflicts with what
    it already holds.
    """
    load_agent_registry(path)
    registrations = load_registrations(path)
    keys: list[str] = []
    if registrations.agents:
        body: dict[str, JsonValue] = {
            "agents": [
                registration.model_dump(mode="json", by_alias=True)
                for registration in registrations.agents
            ]
        }
        reply = _request(server, "POST", "/api/agents", body)
        keys += [str(agent["key"]) for agent in _entries(reply, "agents")]
    if registrations.eval_suites:
        body = {
            "eval_suites": [
                registration.model_dump(mode="json", by_alias=True)
                for registration in registrations.eval_suites
            ]
        }
        reply = _request(server, "POST", "/api/eval-suites", body)
        keys += [str(suite["key"]) for suite in _entries(reply, "eval_suites")]
    return keys


def list_agents(server: str = DEFAULT_SERVER) -> list[dict[str, JsonValue]]:
    """Every agent the server's registry holds, retired ones included."""
    return _entries(_request(server, "GET", "/api/agents"), "agents")


def retire_agent(key: str, server: str = DEFAULT_SERVER) -> None:
    _request(server, "POST", f"/api/agents/{quote(key, safe='')}/retire")


def delete_agent(key: str, server: str = DEFAULT_SERVER) -> None:
    _request(server, "DELETE", f"/api/agents/{quote(key, safe='')}")


def list_eval_suites(server: str = DEFAULT_SERVER) -> list[dict[str, JsonValue]]:
    """Every eval suite the server's registry holds, retired ones included."""
    return _entries(_request(server, "GET", "/api/eval-suites"), "eval_suites")


def retire_eval_suite(key: str, server: str = DEFAULT_SERVER) -> None:
    _request(server, "POST", f"/api/eval-suites/{quote(key, safe='')}/retire")


def delete_eval_suite(key: str, server: str = DEFAULT_SERVER) -> None:
    _request(server, "DELETE", f"/api/eval-suites/{quote(key, safe='')}")


def format_agents(agents: list[dict[str, JsonValue]]) -> str:
    """One line per agent: its key, state, workflow type and task queue."""
    return _format(agents) if agents else "No agents are registered."


def format_eval_suites(suites: list[dict[str, JsonValue]]) -> str:
    """One line per eval suite: its key, state, workflow type and task queue."""
    return _format(suites) if suites else "No eval suites are registered."


def _format(entries: list[dict[str, JsonValue]]) -> str:
    rows = [
        (
            str(entry["key"]),
            "retired" if entry.get("retired") else "active",
            str(entry["workflow_type"]),
            str(entry["task_queue"]),
        )
        for entry in entries
    ]
    widths = [max(len(row[i]) for row in rows) for i in range(3)]
    return "\n".join(
        "  ".join([*(cell.ljust(width) for cell, width in zip(row, widths)), row[3]])
        for row in rows
    )


def _entries(reply: JsonValue, field: str) -> list[dict[str, JsonValue]]:
    entries = reply.get(field) if isinstance(reply, dict) else None
    if not isinstance(entries, list):
        raise AgentCommandError(f"The server's reply has no {field} list: {reply!r}")
    return [entry for entry in entries if isinstance(entry, dict)]


def _request(
    server: str, method: str, path: str, body: dict[str, JsonValue] | None = None
) -> JsonValue:
    url = server.rstrip("/") + path
    request = Request(
        url,
        method=method,
        data=None if body is None else json.dumps(body).encode(),
        headers={"Content-Type": "application/json"} if body is not None else {},
    )
    try:
        with urlopen(request, timeout=_TIMEOUT_SECONDS) as response:
            return json.loads(response.read() or b"null")
    except HTTPError as e:
        raise AgentCommandError(f"{method} {url} -> {e.code}: {_message(e)}") from None
    except URLError as e:
        raise AgentCommandError(
            f"Cannot reach the Agent Kit server at {server} ({e.reason}). Is "
            "`temporal-agent-kit serve` running there?"
        ) from None


def _message(error: HTTPError) -> str:
    text = error.read().decode(errors="replace")
    try:
        content = json.loads(text)
    except json.JSONDecodeError:
        return text
    if isinstance(content, dict):
        message = content.get("message", content.get("detail"))
        if message is not None:
            return message if isinstance(message, str) else json.dumps(message)
    return text
