"""The registry's formats: ``agents.toml`` files, registrations, and the server's view.

The registry holds agents and eval suites. A client registers agents by sending
:class:`AgentRegistration` objects and eval suites by sending :class:`EvalSuiteRegistration`
objects, each carrying its schema document itself. An ``agents.toml`` file is one way to write
both down: :func:`load_registrations` reads one and inlines the schema files its entries name. The
server checks each registration with :func:`registered_agent` or :func:`registered_eval_suite`
before it reaches the registry store, and reads the stored registry through :func:`registry_view`,
which puts each task queue under this process's ``TASK_QUEUE_PREFIX``.
"""

from __future__ import annotations

import json
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Annotated, Any

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    JsonValue,
    StringConstraints,
    ValidationError,
    model_validator,
)
from pydantic.json_schema import SkipJsonSchema

from temporal_agent_kit.agent_protocol import MidTurn
from temporal_agent_kit.agent_schema import (
    agent_handlers_from_document,
    agent_init_data_schema_from_document,
)
from temporal_agent_kit.utils.task_queue import task_queue_name
from temporal_agent_kit.web.registry_changes import registered, registered_eval_suites
from temporal_agent_kit.web.registry_store import (
    AgentStart,
    RegisteredAgent,
    RegisteredEvalSuite,
    RegistrySnapshot,
)


@dataclass
class AgentHandler:
    """One ``@agent.accepts`` handler, as the agent's schema document declares it."""

    name: str
    description: str
    mid_turn: MidTurn | None
    # The handler's input model as JSON Schema, self-contained with its own ``$defs``.
    input: dict[str, Any]


@dataclass
class AgentDescriptor:
    """One agent in the server's view of its registry."""

    key: str
    workflow_type: str
    # Under this process's TASK_QUEUE_PREFIX, as the agent's workers poll it.
    task_queue: str
    label: str
    description: str
    # The agent's start interface, read from its schema document. ``None`` when it was
    # registered without one; the agent still validates its start.
    start: AgentStart | None = None
    # A retired agent cannot be started, but its sessions are still listed.
    retired: bool = False
    # Its handlers in name order, read from its schema document. ``None`` when it was
    # registered without one.
    handlers: list[AgentHandler] | None = None


@dataclass
class EvalSuiteDescriptor:
    """One eval suite in the server's view of its registry."""

    key: str
    workflow_type: str
    # Under this process's TASK_QUEUE_PREFIX, as the suite's workers poll it.
    task_queue: str
    label: str
    description: str
    # Evaluator names by role, in declaration order.
    checks: list[str]
    observations: list[str]
    # A retired suite cannot be started, but its runs are still listed.
    retired: bool = False
    # The JSON Schema of the suite's params, from its schema document. ``None`` when the
    # document has none, so the suite takes no params from the web route.
    params_schema: dict[str, JsonValue] | None = None


@dataclass
class AgentRegistry:
    """The agents a server launches and lists sessions of, and the eval suites it runs and lists
    runs of, as one request reads them."""

    agents: list[AgentDescriptor] = field(default_factory=list)
    eval_suites: list[EvalSuiteDescriptor] = field(default_factory=list)

    def by_workflow_type(self, workflow_type: str) -> AgentDescriptor | None:
        return next(
            (agent for agent in self.agents if agent.workflow_type == workflow_type),
            None,
        )

    def by_key(self, key: str) -> AgentDescriptor | None:
        return next((agent for agent in self.agents if agent.key == key), None)

    def eval_suite(self, key: str) -> EvalSuiteDescriptor | None:
        return next((suite for suite in self.eval_suites if suite.key == key), None)

    def eval_suite_of_type(self, workflow_type: str) -> EvalSuiteDescriptor | None:
        return next(
            (suite for suite in self.eval_suites if suite.workflow_type == workflow_type), None
        )


def registry_view(snapshot: RegistrySnapshot) -> AgentRegistry:
    """``snapshot`` as this server routes to it: each task queue under ``TASK_QUEUE_PREFIX``,
    ordered by key."""
    return AgentRegistry(
        agents=[
            AgentDescriptor(
                key=agent.key,
                workflow_type=agent.workflow_type,
                task_queue=task_queue_name(agent.task_queue),
                label=agent.label,
                description=agent.description,
                start=agent.start,
                retired=agent.retired,
                handlers=_handlers(agent.schema_document),
            )
            for agent in sorted(snapshot.agents.values(), key=lambda agent: agent.key)
        ],
        eval_suites=[
            EvalSuiteDescriptor(
                key=suite.key,
                workflow_type=suite.workflow_type,
                task_queue=task_queue_name(suite.task_queue),
                label=suite.label,
                description=suite.description,
                checks=list(suite.checks),
                observations=list(suite.observations),
                retired=suite.retired,
                params_schema=_params_schema(suite.schema_document),
            )
            for suite in sorted(snapshot.eval_suites.values(), key=lambda suite: suite.key)
        ],
    )


_Required = Annotated[str, StringConstraints(min_length=1)]


class AgentRegistration(BaseModel):
    """One agent to register, as a client sends it to ``POST /api/agents``."""

    model_config = ConfigDict(populate_by_name=True)

    key: _Required = Field(description="Unique within the registry.")
    workflow_type: _Required = Field(description="The agent's workflow type.")
    task_queue: _Required = Field(
        description="The task queue the agent's worker polls, without TASK_QUEUE_PREFIX."
    )
    label: _Required = Field(description="The name the UI shows.")
    description: _Required = Field(description="What the agent does, for the UI.")
    # `schema` would shadow BaseModel.schema.
    schema_document: dict[str, JsonValue] | None = Field(
        default=None,
        alias="schema",
        description="The agent's schema document (`temporal-agent-kit schema`). Its init data "
        "becomes the agent's start interface.",
    )


class EvalSuiteRegistration(BaseModel):
    """One eval suite to register, as a client sends it to ``POST /api/eval-suites``."""

    model_config = ConfigDict(populate_by_name=True)

    key: _Required = Field(description="Unique among the registry's eval suites.")
    workflow_type: _Required = Field(description="The suite's workflow type.")
    task_queue: _Required = Field(
        description="The task queue the suite's worker polls, without TASK_QUEUE_PREFIX."
    )
    label: _Required = Field(description="The name the UI shows.")
    description: _Required = Field(description="What the suite evaluates, for the UI.")
    schema_document: dict[str, JsonValue] = Field(
        alias="schema",
        description="The suite's schema document (`temporal-agent-kit schema` on the suite "
        "class). Its checks and observations name the suite's evaluators.",
    )


class InvalidRegistration(ValueError):
    """A registration whose contents do not describe what it registers."""


def registered_agent(registration: AgentRegistration) -> RegisteredAgent:
    """``registration`` as the registry stores it, with its init data extracted from its schema
    document.

    Raises :class:`InvalidRegistration` when the schema document describes another workflow or
    has no readable init data.
    """
    document = registration.schema_document
    start: AgentStart | None = None
    if document is not None:
        if document.get("agent") != registration.workflow_type:
            raise InvalidRegistration(
                f"{registration.key!r}: the schema document describes the workflow "
                f"{document.get('agent')!r}, but the registration's workflow_type is "
                f"{registration.workflow_type!r}."
            )
        try:
            start = AgentStart(init_data=agent_init_data_schema_from_document(document))
        except (KeyError, TypeError, AttributeError) as e:
            raise InvalidRegistration(
                f"{registration.key!r}: the schema document's init_data cannot be read ({e!r})."
            ) from e
        try:
            _handlers(document)
        except (KeyError, TypeError, AttributeError, ValueError) as e:
            raise InvalidRegistration(
                f"{registration.key!r}: the schema document's handlers cannot be read ({e!r})."
            ) from e
    return RegisteredAgent(
        key=registration.key,
        workflow_type=registration.workflow_type,
        task_queue=registration.task_queue,
        label=registration.label,
        description=" ".join(registration.description.split()),
        schema_document=document,
        start=start,
    )


def _handlers(document: dict[str, JsonValue] | None) -> list[AgentHandler] | None:
    if document is None:
        return None
    return [
        AgentHandler(
            name=handler["name"],
            description=handler["description"],
            mid_turn=MidTurn(handler["mid_turn"]) if handler["mid_turn"] is not None else None,
            input=handler["input"],
        )
        for handler in agent_handlers_from_document(document)
    ]


def registered_eval_suite(registration: EvalSuiteRegistration) -> RegisteredEvalSuite:
    """``registration`` as the registry stores it, with its evaluators read from its schema
    document.

    Raises :class:`InvalidRegistration` when the schema document describes another workflow or
    does not list its checks and observations.
    """
    document = registration.schema_document
    if document.get("eval_suite") != registration.workflow_type:
        raise InvalidRegistration(
            f"{registration.key!r}: the schema document describes the eval suite "
            f"{document.get('eval_suite')!r}, but the registration's workflow_type is "
            f"{registration.workflow_type!r}."
        )
    checks = _names(document.get("checks"))
    observations = _names(document.get("observations"))
    if checks is None or observations is None:
        raise InvalidRegistration(
            f"{registration.key!r}: the schema document's checks and observations must be "
            "lists of evaluator names."
        )
    return RegisteredEvalSuite(
        key=registration.key,
        workflow_type=registration.workflow_type,
        task_queue=registration.task_queue,
        label=registration.label,
        description=" ".join(registration.description.split()),
        schema_document=document,
        checks=checks,
        observations=observations,
    )


def _params_schema(document: dict[str, JsonValue]) -> dict[str, JsonValue] | None:
    params = document.get("params")
    return params if isinstance(params, dict) else None


def _names(value: JsonValue) -> list[str] | None:
    if not isinstance(value, list) or not all(isinstance(name, str) for name in value):
        return None
    return [name for name in value if isinstance(name, str)]


def registration_of(agent: RegisteredAgent) -> AgentRegistration:
    """The registration that registers ``agent`` again as it is."""
    return AgentRegistration(
        key=agent.key,
        workflow_type=agent.workflow_type,
        task_queue=agent.task_queue,
        label=agent.label,
        description=agent.description,
        schema_document=agent.schema_document,
    )


def eval_suite_registration_of(suite: RegisteredEvalSuite) -> EvalSuiteRegistration:
    """The registration that registers ``suite`` again as it is."""
    return EvalSuiteRegistration(
        key=suite.key,
        workflow_type=suite.workflow_type,
        task_queue=suite.task_queue,
        label=suite.label,
        description=suite.description,
        schema_document=suite.schema_document,
    )


class AgentRegistryEntry(BaseModel):
    """One ``[[agents]]`` entry of an ``agents.toml`` registry: a launchable agent.

    Keys this model does not name are ignored, so an SDK may add its own (the TypeScript SDK's
    ``agent`` reference).
    """

    key: _Required = Field(description="Unique within the registry.")
    workflow_type: _Required = Field(description="The agent's workflow type.")
    task_queue: _Required = Field(description="The task queue the agent's worker polls.")
    label: _Required = Field(description="The name the UI shows.")
    description: _Required = Field(description="What the agent does, for the UI.")
    # `schema` would shadow BaseModel.schema. TOML has no null: the key is a string or absent.
    schema_path: str | SkipJsonSchema[None] = Field(
        default=None,
        alias="schema",
        description="The agent's schema document (`temporal-agent-kit schema`), relative "
        "to this file. Its init data becomes the agent's start interface.",
        json_schema_extra=lambda schema: schema.pop("default"),
    )


class EvalSuiteRegistryEntry(BaseModel):
    """One ``[[eval_suites]]`` entry of an ``agents.toml`` registry: an eval suite to run."""

    key: _Required = Field(description="Unique among the registry's eval suites.")
    workflow_type: _Required = Field(description="The suite's workflow type.")
    task_queue: _Required = Field(description="The task queue the suite's worker polls.")
    label: _Required = Field(description="The name the UI shows.")
    description: _Required = Field(description="What the suite evaluates, for the UI.")
    schema_path: _Required = Field(
        alias="schema",
        description="The suite's schema document (`temporal-agent-kit schema` on the suite "
        "class), relative to this file.",
    )


class AgentRegistryFile(BaseModel):
    """An ``agents.toml`` registry: agents and eval suites to register with
    ``temporal-agent-kit``."""

    # At least one of the two lists is nonempty, in JSON Schema as in the validator below.
    model_config = ConfigDict(
        json_schema_extra={
            "anyOf": [
                {"required": ["agents"], "properties": {"agents": {"minItems": 1}}},
                {"required": ["eval_suites"], "properties": {"eval_suites": {"minItems": 1}}},
            ]
        }
    )

    agents: list[AgentRegistryEntry] = Field(default_factory=list)
    eval_suites: list[EvalSuiteRegistryEntry] = Field(default_factory=list)

    @model_validator(mode="after")
    def _registers_something(self) -> AgentRegistryFile:
        if not self.agents and not self.eval_suites:
            raise ValueError("a registry lists at least one agent or eval suite")
        return self


@dataclass
class Registrations:
    """What an ``agents.toml`` file registers."""

    agents: list[AgentRegistration] = field(default_factory=list)
    eval_suites: list[EvalSuiteRegistration] = field(default_factory=list)


def registry_schema() -> dict[str, Any]:
    """The JSON Schema of an ``agents.toml`` registry, which every SDK reads."""
    return AgentRegistryFile.model_json_schema(by_alias=True)


def dump_registry_schema() -> str:
    """:func:`registry_schema` as stable, diffable JSON text."""
    return json.dumps(registry_schema(), indent=2, ensure_ascii=False) + "\n"


def load_registrations(path: Path) -> Registrations:
    """The registrations an ``agents.toml`` file describes, each with the schema document its
    ``schema`` names (relative to the file) read in.

    Raises ``ValueError`` for a file that does not match the format, and ``OSError`` for a schema
    file that cannot be read.
    """
    with path.open("rb") as file:
        raw = tomllib.load(file)
    try:
        registry = AgentRegistryFile.model_validate(raw)
    except ValidationError as e:
        raise ValueError(f"Agent registry {path} is invalid:\n{e}") from e
    return Registrations(
        agents=[
            AgentRegistration(
                key=entry.key,
                workflow_type=entry.workflow_type,
                task_queue=entry.task_queue,
                label=entry.label,
                description=entry.description,
                schema_document=(
                    None
                    if entry.schema_path is None
                    else _schema_document(path.parent / entry.schema_path)
                ),
            )
            for entry in registry.agents
        ],
        eval_suites=[
            EvalSuiteRegistration(
                key=entry.key,
                workflow_type=entry.workflow_type,
                task_queue=entry.task_queue,
                label=entry.label,
                description=entry.description,
                schema_document=_schema_document(path.parent / entry.schema_path),
            )
            for entry in registry.eval_suites
        ],
    )


def load_agent_registry(path: Path) -> AgentRegistry:
    """The registry the ``agents.toml`` file at ``path`` registers on its own, as this server
    would read it. Raises ``ValueError`` for a file the registry's rules refuse."""
    registrations = load_registrations(path)
    agents = [registered_agent(registration) for registration in registrations.agents]
    suites = [registered_eval_suite(registration) for registration in registrations.eval_suites]
    try:
        snapshot = registered_eval_suites(registered(RegistrySnapshot(), agents), suites)
    except ValueError as e:
        raise ValueError(f"Agent registry {path} is invalid: {e}") from e
    return registry_view(snapshot)


def _schema_document(path: Path) -> dict[str, JsonValue]:
    document = json.loads(path.read_text())
    if not isinstance(document, dict):
        raise ValueError(f"{path} is not a JSON object.")
    return document
