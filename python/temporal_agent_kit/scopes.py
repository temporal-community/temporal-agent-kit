from __future__ import annotations

import asyncio
import contextvars
import inspect
from collections.abc import Callable, Coroutine, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from functools import wraps
from typing import Any, TypeVar, cast, overload
from uuid import UUID

from pydantic import BaseModel, ConfigDict
from temporalio import workflow

from temporal_agent_kit.agent_protocol.events import ModelInteraction as ModelInteractionRef
from temporal_agent_kit.agent_protocol.events import Tool as ToolRef


class ToolScope(BaseModel):
    model_config = ConfigDict(frozen=True)

    parent: ToolRef | ModelInteractionRef | None = None
    current: ToolRef | None = None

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
    def get(cls) -> ModelInteractionScope | None:
        """The scope of the in-flight model calls, or raise if a tool call is in flight."""
        scope = _SCOPE.get()
        if isinstance(scope, ToolScope):
            raise RuntimeError("no current model interaction scope — use @react_loop() inside a tool")

        return scope

    @classmethod
    @contextmanager
    def use(cls, interaction: ModelInteractionRef) -> Iterator[None]:
        token = _SCOPE.set(cls(current=interaction))
        try:
            yield
        finally:
            _SCOPE.reset(token)


Scope = ModelInteractionScope | ToolScope

_SCOPE: contextvars.ContextVar[Scope | None] = contextvars.ContextVar("agent_scope", default=None)

_R = TypeVar("_R")
_F = TypeVar("_F", bound=Callable[..., Any])


@dataclass(frozen=True, kw_only=True)
class ToolScopeOptions:
    parent: ToolRef | ModelInteractionRef | None = None


@dataclass(frozen=True, kw_only=True)
class ModelInteractionScopeOptions:
    parent: ToolRef | None = None


@overload
def _run_with_scope(
    work: Coroutine[Any, Any, _R],
    *,
    options: ToolScopeOptions | ModelInteractionScopeOptions,
) -> asyncio.Task[_R]: ...


@overload
def _run_with_scope(
    work: Callable[[], _R],
    *,
    options: ToolScopeOptions | ModelInteractionScopeOptions,
) -> _R: ...


def _run_with_scope(
    work: Coroutine[Any, Any, _R] | Callable[[], _R],
    *,
    options: ToolScopeOptions | ModelInteractionScopeOptions,
) -> asyncio.Task[_R] | _R:
    active = _SCOPE.get()
    parent = options.parent or (active.current if active is not None else None)

    child: Scope
    if isinstance(options, ToolScopeOptions):
        child = ToolScope(parent=parent)
    else:
        assert parent is None or isinstance(parent, ToolRef)
        child = ModelInteractionScope(parent=parent)

    context = contextvars.copy_context()
    context.run(_SCOPE.set, child)

    if callable(work):
        return context.run(work)

    return asyncio.create_task(work, context=context)


def _new_scope_id(name: str) -> str:
    instance = workflow.instance()
    attribute = f"__agent_kit_{name.replace('-', '_')}_random"
    stream = getattr(instance, attribute, None)
    if stream is None:
        stream = workflow.new_random(f"agent-kit.{name}")
        setattr(instance, attribute, stream)

    return str(UUID(int=stream.getrandbits(128), version=4))


def _new_model_interaction_id() -> str:
    return _new_scope_id("model-interaction")


def _prepare_tool(tool_id: str) -> None:
    scope = ToolScope.get()
    current = ToolRef(tool_id=tool_id)
    _SCOPE.set(scope.model_copy(update={"current": current}))


def _prepare_model_interaction(model_interaction_id: str | None = None) -> None:
    scope = ModelInteractionScope.get()
    if scope is None:
        raise RuntimeError("no current model interaction scope — use @react_loop()")

    current = ModelInteractionRef(
        model_interaction_id=model_interaction_id or _new_model_interaction_id()
    )
    _SCOPE.set(scope.model_copy(update={"current": current}))


def react_loop() -> Callable[[_F], _F]:
    def decorate(fn: _F) -> _F:
        if inspect.iscoroutinefunction(fn):

            @wraps(fn)
            async def scoped_async(*args: Any, **kwargs: Any) -> Any:
                return await _run_with_scope(
                    fn(*args, **kwargs), options=ModelInteractionScopeOptions()
                )

            return cast(_F, scoped_async)

        @wraps(fn)
        def scoped(*args: Any, **kwargs: Any) -> Any:
            return _run_with_scope(
                lambda: fn(*args, **kwargs), options=ModelInteractionScopeOptions()
            )

        return cast(_F, scoped)

    return decorate


def model_interaction(*, new_scope: bool = False) -> Callable[[_F], _F]:
    def decorate(fn: _F) -> _F:
        if inspect.iscoroutinefunction(fn):

            @wraps(fn)
            async def prepared_async(*args: Any, **kwargs: Any) -> Any:
                _prepare_model_interaction()
                return await fn(*args, **kwargs)

            if not new_scope:
                return cast(_F, prepared_async)

            @wraps(fn)
            async def scoped_async(*args: Any, **kwargs: Any) -> Any:
                return await _run_with_scope(
                    prepared_async(*args, **kwargs), options=ModelInteractionScopeOptions()
                )

            return cast(_F, scoped_async)

        @wraps(fn)
        def prepared(*args: Any, **kwargs: Any) -> Any:
            _prepare_model_interaction()
            return fn(*args, **kwargs)

        if not new_scope:
            return cast(_F, prepared)

        @wraps(fn)
        def scoped(*args: Any, **kwargs: Any) -> Any:
            return _run_with_scope(
                lambda: prepared(*args, **kwargs), options=ModelInteractionScopeOptions()
            )

        return cast(_F, scoped)

    return decorate
