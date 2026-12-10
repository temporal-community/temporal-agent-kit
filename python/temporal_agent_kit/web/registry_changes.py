"""The rules for changing the registry of agents and eval suites, shared by every registry store.

Registering, retiring and deleting are pure functions from a snapshot to a new snapshot.
:func:`change_registry` applies one to a store: it reads the document, applies the change, and
writes it back with the version it read, reading again when another writer got there first.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from typing import Protocol, TypeVar

from temporal_agent_kit.web.registry_store import (
    AgentRegistryStore,
    RegisteredAgent,
    RegisteredEvalSuite,
    RegistrySnapshot,
    StaleRegistry,
)

# A write that keeps losing to other writers gives up after this many reads.
CHANGE_ATTEMPTS = 5


class RegistryConflict(ValueError):
    """A change the registry's rules refuse, given what it holds."""


class UnknownAgent(LookupError):
    """A change to an agent key the registry does not hold."""

    def __init__(self, key: str) -> None:
        super().__init__(f"No agent {key!r} is registered.")
        self.key = key


class UnknownEvalSuite(LookupError):
    """A change to an eval suite key the registry does not hold."""

    def __init__(self, key: str) -> None:
        super().__init__(f"No eval suite {key!r} is registered.")
        self.key = key


class RegistryBusy(Exception):
    """A change that lost to other writers on every attempt."""


class _Entry(Protocol):
    @property
    def key(self) -> str: ...
    @property
    def workflow_type(self) -> str: ...
    @property
    def task_queue(self) -> str: ...


_E = TypeVar("_E", RegisteredAgent, RegisteredEvalSuite)


def registered(snapshot: RegistrySnapshot, agents: Sequence[RegisteredAgent]) -> RegistrySnapshot:
    """``snapshot`` with every one of ``agents`` added or replaced, active.

    Raises :class:`RegistryConflict` for a key or workflow type used twice in ``agents``, a
    workflow type another key or an eval suite holds, or a change to an existing key's
    ``workflow_type`` or ``task_queue``: that pair is how the server finds an agent's sessions,
    so changing it would hide them.
    """
    return snapshot.model_copy(
        update={
            "agents": _registered(
                snapshot.agents,
                agents,
                kind="agent",
                found="sessions",
                other=_types(snapshot.eval_suites, "the eval suite"),
            )
        }
    )


def registered_eval_suites(
    snapshot: RegistrySnapshot, suites: Sequence[RegisteredEvalSuite]
) -> RegistrySnapshot:
    """``snapshot`` with every one of ``suites`` added or replaced, active, by the rules
    :func:`registered` applies to agents: a suite's runs are found by its workflow type and task
    queue, and no workflow type is both an agent and a suite."""
    return snapshot.model_copy(
        update={
            "eval_suites": _registered(
                snapshot.eval_suites,
                suites,
                kind="eval suite",
                found="runs",
                other=_types(snapshot.agents, "the agent"),
            )
        }
    )


def retired(snapshot: RegistrySnapshot, key: str) -> RegistrySnapshot:
    """``snapshot`` with agent ``key`` retired. Raises :class:`UnknownAgent`."""
    agent = _agent(snapshot, key)
    return snapshot.model_copy(
        update={"agents": {**snapshot.agents, key: agent.model_copy(update={"retired": True})}}
    )


def deleted(snapshot: RegistrySnapshot, key: str) -> RegistrySnapshot:
    """``snapshot`` without agent ``key``. Raises :class:`UnknownAgent`."""
    _agent(snapshot, key)
    return snapshot.model_copy(
        update={"agents": {k: a for k, a in snapshot.agents.items() if k != key}}
    )


def retired_eval_suite(snapshot: RegistrySnapshot, key: str) -> RegistrySnapshot:
    """``snapshot`` with eval suite ``key`` retired. Raises :class:`UnknownEvalSuite`."""
    suite = _eval_suite(snapshot, key)
    return snapshot.model_copy(
        update={
            "eval_suites": {
                **snapshot.eval_suites,
                key: suite.model_copy(update={"retired": True}),
            }
        }
    )


def deleted_eval_suite(snapshot: RegistrySnapshot, key: str) -> RegistrySnapshot:
    """``snapshot`` without eval suite ``key``. Raises :class:`UnknownEvalSuite`."""
    _eval_suite(snapshot, key)
    return snapshot.model_copy(
        update={"eval_suites": {k: s for k, s in snapshot.eval_suites.items() if k != key}}
    )


def _types(entries: Mapping[str, _Entry], holder: str) -> dict[str, str]:
    return {entry.workflow_type: f"{holder} {entry.key!r}" for entry in entries.values()}


def _registered(
    existing: dict[str, _E],
    entries: Sequence[_E],
    *,
    kind: str,
    found: str,
    other: dict[str, str],
) -> dict[str, _E]:
    keys: set[str] = set()
    types: dict[str, str] = {}
    for entry in entries:
        if entry.key in keys:
            raise RegistryConflict(f"The {kind} key {entry.key!r} is given twice.")
        keys.add(entry.key)
        if entry.workflow_type in types:
            raise RegistryConflict(
                f"The workflow type {entry.workflow_type!r} is given for both "
                f"{types[entry.workflow_type]!r} and {entry.key!r}."
            )
        types[entry.workflow_type] = entry.key
        if entry.workflow_type in other:
            raise RegistryConflict(
                f"The workflow type {entry.workflow_type!r} is already registered as "
                f"{other[entry.workflow_type]}, so the {kind} {entry.key!r} cannot have it."
            )

    for current in existing.values():
        if current.key in keys:
            continue
        if current.workflow_type in types:
            raise RegistryConflict(
                f"The workflow type {current.workflow_type!r} is already registered as "
                f"{current.key!r}, so {types[current.workflow_type]!r} cannot have it."
            )

    by_key = dict(existing)
    for entry in entries:
        current = by_key.get(entry.key)
        if current is not None and (
            current.workflow_type != entry.workflow_type or current.task_queue != entry.task_queue
        ):
            raise RegistryConflict(
                f"{entry.key!r} is registered as {current.workflow_type!r} on "
                f"{current.task_queue!r}. Delete it before registering it as "
                f"{entry.workflow_type!r} on {entry.task_queue!r}, since its {found} are found "
                "by its workflow type and task queue."
            )
        by_key[entry.key] = entry.model_copy(update={"retired": False})
    return by_key


async def change_registry(
    store: AgentRegistryStore, change: Callable[[RegistrySnapshot], RegistrySnapshot]
) -> RegistrySnapshot:
    """Apply ``change`` to the registry in ``store`` and return the registry it leaves.

    A change that leaves the registry as it was is not written. Raises what ``change`` raises,
    or :class:`RegistryBusy` when every attempt found the registry changed under it.
    """
    for _ in range(CHANGE_ATTEMPTS):
        current = await store.read()
        changed = change(current.snapshot)
        if changed == current.snapshot:
            return changed
        try:
            await store.write(changed, current.version)
        except StaleRegistry:
            continue
        return changed
    raise RegistryBusy(
        f"The registry changed under this write {CHANGE_ATTEMPTS} times in a row. Try again."
    )


def _agent(snapshot: RegistrySnapshot, key: str) -> RegisteredAgent:
    agent = snapshot.agents.get(key)
    if agent is None:
        raise UnknownAgent(key)
    return agent


def _eval_suite(snapshot: RegistrySnapshot, key: str) -> RegisteredEvalSuite:
    suite = snapshot.eval_suites.get(key)
    if suite is None:
        raise UnknownEvalSuite(key)
    return suite
