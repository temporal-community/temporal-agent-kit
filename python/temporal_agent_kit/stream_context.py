# ABOUTME: Internal harness models for activity-side stream publishing. These are NOT protocol
# wire types (not events, not signal/update/query payloads) — they're plumbing the harness uses
# to let an activity publish stream events back to its workflow's turn. Kept in their own module
# (pydantic and the protocol's event models only) so BOTH the workflow-side runner
# (``harness/agent_workflow.py``) AND the sandbox-safe activity contracts in
# ``harness/agent_protocol`` (e.g. ``RunSubagentTurnInput``) can embed them without a circular
# import — and without leaking internal machinery into the public ``agent_protocol`` surface.

from __future__ import annotations

import asyncio
import contextvars
import inspect
from collections.abc import Callable, Coroutine, Mapping
from dataclasses import dataclass, field
from functools import wraps
from typing import Any, TypeVar, cast, overload

from pydantic import BaseModel, ConfigDict, Field

from temporal_agent_kit.agent_protocol.events import (
    ModelInteraction as ModelInteractionRef,
    Tool as ToolRef,
)


class ToolScope(BaseModel):
    model_config = ConfigDict(frozen=True)

    parent: ToolRef | ModelInteractionRef | None = None
    current: ToolRef | None = None
    injections: Mapping[str, Any] = Field(default={}, exclude=True)

    @classmethod
    def get(cls) -> ToolScope:
        """The scope of the in-flight tool call, or raise if there is none."""
        scope = _SCOPE.get()
        if not isinstance(scope, cls):
            raise RuntimeError(
                "no current tool — ToolScope.get() must be called within a tool scope"
            )

        return scope


class ModelInteractionScope(BaseModel):
    model_config = ConfigDict(frozen=True)

    parent: ToolRef | None = None
    current: ModelInteractionRef | None = None

    @classmethod
    def get(cls) -> ModelInteractionScope:
        """The scope of the in-flight model calls, or raise if a tool call is in flight."""
        scope = _SCOPE.get()
        if not isinstance(scope, cls):
            raise RuntimeError(
                "no current model interaction scope — ModelInteractionScope.get() must be "
                "called within run_with_scope(...) invocation"
            )

        return scope


Scope = ModelInteractionScope | ToolScope

_SCOPE: contextvars.ContextVar[Scope] = contextvars.ContextVar(
    "agent_scope", default=ModelInteractionScope()  # noqa: B039 -- frozen
)

_R = TypeVar("_R")
_F = TypeVar("_F", bound=Callable[..., Any])


@dataclass(frozen=True, kw_only=True)
class ToolScopeOptions:
    injections: Mapping[str, Any] = field(default_factory=dict)
    parent: ToolRef | ModelInteractionRef | None = None


@dataclass(frozen=True, kw_only=True)
class ModelInteractionScopeOptions:
    parent: ToolRef | None = None


@overload
def run_with_scope(
    work: Coroutine[Any, Any, _R],
    *,
    options: ToolScopeOptions | ModelInteractionScopeOptions,
) -> asyncio.Task[_R]: ...


@overload
def run_with_scope(
    work: Callable[[], _R],
    *,
    options: ToolScopeOptions | ModelInteractionScopeOptions,
) -> _R: ...


def run_with_scope(
    work: Coroutine[Any, Any, _R] | Callable[[], _R],
    *,
    options: ToolScopeOptions | ModelInteractionScopeOptions,
) -> asyncio.Task[_R] | _R:
    parent = options.parent or _SCOPE.get().current

    child: Scope
    if isinstance(options, ToolScopeOptions):
        child = ToolScope(parent=parent, injections=options.injections)
    else:
        assert parent is None or isinstance(parent, ToolRef)
        child = ModelInteractionScope(parent=parent)

    context = contextvars.copy_context()
    context.run(_SCOPE.set, child)

    if callable(work):
        return context.run(work)

    return asyncio.create_task(work, context=context)


def with_scope(
    *, options: ToolScopeOptions | ModelInteractionScopeOptions = ModelInteractionScopeOptions()
) -> Callable[[_F], _F]:
    def decorate(fn: _F) -> _F:
        if inspect.iscoroutinefunction(fn):

            @wraps(fn)
            async def scoped_async(*args: Any, **kwargs: Any) -> Any:
                return await run_with_scope(fn(*args, **kwargs), options=options)

            return cast(_F, scoped_async)

        @wraps(fn)
        def scoped(*args: Any, **kwargs: Any) -> Any:
            return run_with_scope(lambda: fn(*args, **kwargs), options=options)

        return cast(_F, scoped)

    return decorate


class TurnStreamContext(BaseModel):
    """The bits an activity needs to publish stream events back to a specific turn.

    Read on the workflow side from ``AgentWorkflowRunner.current_stream_context``, serialized
    across the activity boundary in the activity's request payload, and unpacked on the activity
    side by ``AgentWorkflowRunner.publisher_from_activity`` (which targets the activity's own
    parent workflow). Callers thread it as one opaque value rather than the individual fields.
    """

    turn_id: str = Field(description="The id of the turn to publish against.")
    turn_number: int = Field(description="The monotonic number of that turn.")
    message_id: str | None = Field(
        default=None,
        description="The id of the inbound message whose dispatch this activity is part of — "
        "stamped onto every event the activity publishes (``AgentEvent.message_id``) so a "
        "streamed delta or tool call is attributable to the message that caused it, not merely "
        "to the turn. Resolved workflow-side from the ambient per-participant context when the "
        "carrier is built (``AgentWorkflowRunner.current_stream_context``), so an activity "
        "threads it without knowing it exists. ``None`` when the work belongs to no single "
        "message.",
    )
    scope: Scope = Field(
        description="The scope the carrier was built in, read workflow-side.",
    )
    agent_id: str = Field(
        description="The short id of the agent that owns this turn — stamped onto every event the "
        "activity publishes (``AgentEvent.agent_id``). Threaded here because an activity can't "
        "derive it from ``activity.info()`` (which only knows the workflow_id), and the agent's id "
        "is no longer its workflow_id but a short, parent-assignable handle."
    )
    stream_model_deltas: bool = Field(
        default=True,
        description="Whether the activity publishes model text deltas (``reply_delta``, "
        "``thought_summary``, ``text_annotation``). Set from the caller's "
        "``AgentConfig.stream_model_deltas``, else the runner's ``stream_model_deltas_default``; "
        "when ``False`` the activity-side publisher drops them before they reach the stream "
        "client, so they add no Signals to workflow History. "
        "Defaults to ``True`` so a payload written before this field existed keeps streaming.",
    )
