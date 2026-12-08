"""Authoring and dispatch for inline and Activity evals."""

from __future__ import annotations

import inspect
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import timedelta
from functools import wraps
from typing import (
    Any,
    Generic,
    Literal,
    Protocol,
    Self,
    TypeVar,
    get_type_hints,
    overload,
)

from pydantic import BaseModel, ConfigDict, JsonValue, ValidationError, model_validator
from temporalio import activity, workflow
from temporalio.common import RetryPolicy
from temporalio.exceptions import ApplicationError

from temporal_agent_kit.agent_protocol import AgentEvent
from temporal_agent_kit.evals.agent_events import AgentEvents

__all__ = [
    "EvaluatorInput",
    "EvaluatorResult",
    "activity_evaluator_defn",
    "evaluator_defn",
]


@dataclass(frozen=True)
class EvaluatorInput:
    """The requested turn, its retained events, and an optional reference output."""

    turn_id: str
    events: AgentEvents
    expected_output: JsonValue = None

    @property
    def turn_events(self) -> AgentEvents:
        """Events for the requested turn, including its subagents in merged order."""
        return self.events._for_turn_tree(self.turn_id)


_Value = TypeVar("_Value")


class EvaluatorResult(BaseModel, Generic[_Value]):
    """The status and typed value returned by an evaluator."""

    model_config = ConfigDict(allow_inf_nan=False)

    status: Literal["completed", "skipped", "error"]
    value: _Value | None = None
    reasoning: str | None = None
    error_kind: Literal["reported", "execution"] | None = None

    @classmethod
    def __class_getitem__(cls, typevar_values: type[Any] | tuple[type[Any], ...]):
        # Pydantic registers module-level specializations for pickling. Specialize
        # from a function so this also works when the sandbox only imported the package.
        return super().__class_getitem__(typevar_values)

    @model_validator(mode="after")
    def _validate_outcome(self) -> Self:
        if self.status == "completed" and self.value is None:
            raise ValueError("completed outcomes require a value")
        if self.status != "completed" and (
            self.value is not None or not (self.reasoning or "").strip()
        ):
            raise ValueError(
                "skipped and error outcomes require reasoning and cannot include a value"
            )
        if self.status != "error" and self.error_kind is not None:
            raise ValueError("error_kind is only allowed for error outcomes")
        return self


class Evaluator(Protocol[_Value]):
    @property
    def __name__(self) -> str: ...

    def __call__(self, evaluation: EvaluatorInput, /) -> Awaitable[EvaluatorResult[_Value]]: ...


_EvaluatorKind = Literal["inline", "activity"]
_EVALUATOR_ATTR = "__agent_evaluator__"
_EVALUATOR_RETRY = RetryPolicy(maximum_attempts=3)


class _EvaluatorContext(BaseModel):
    turn_id: str
    expected_output: JsonValue = None


def _get_evaluator_name(evaluator: object) -> str | None:
    name = getattr(evaluator, _EVALUATOR_ATTR, None)
    return name if callable(evaluator) and isinstance(name, str) else None


@overload
def evaluator_defn(fn: Evaluator[_Value], /, *, name: str | None = None) -> Evaluator[_Value]: ...


@overload
def evaluator_defn(
    *, name: str | None = None
) -> Callable[[Evaluator[_Value]], Evaluator[_Value]]: ...


def evaluator_defn(
    fn: Evaluator[_Value] | None = None, /, *, name: str | None = None
) -> Evaluator[_Value] | Callable[[Evaluator[_Value]], Evaluator[_Value]]:
    """Define an async evaluator that runs inline as deterministic eval suite Workflow code."""
    return _define_evaluator(fn, kind="inline", name=name)


@overload
def activity_evaluator_defn(
    fn: Evaluator[_Value],
    /,
    *,
    name: str | None = None,
    activity_config: workflow.ActivityConfig | None = None,
) -> Evaluator[_Value]: ...


@overload
def activity_evaluator_defn(
    *,
    name: str | None = None,
    activity_config: workflow.ActivityConfig | None = None,
) -> Callable[[Evaluator[_Value]], Evaluator[_Value]]: ...


def activity_evaluator_defn(
    fn: Evaluator[_Value] | None = None,
    /,
    *,
    name: str | None = None,
    activity_config: workflow.ActivityConfig | None = None,
) -> Evaluator[_Value] | Callable[[Evaluator[_Value]], Evaluator[_Value]]:
    """Return a Workflow dispatcher with the registered Activity body on `.activity`.

    The evaluator name defaults to the function name. Pass `name` to override
    the result key and the Activity type. Use `activity_config` to override
    Activity options. The start-to-close timeout defaults to five minutes and
    the retry policy defaults to three attempts.
    """
    return _define_evaluator(fn, kind="activity", name=name, activity_config=activity_config)


def _define_evaluator(
    fn: Evaluator[_Value] | None,
    *,
    kind: _EvaluatorKind,
    name: str | None,
    activity_config: workflow.ActivityConfig | None = None,
) -> Evaluator[_Value] | Callable[[Evaluator[_Value]], Evaluator[_Value]]:
    decorator = "@agent.evaluator_defn" if kind == "inline" else "@agent.activity_evaluator_defn"

    def decorate(evaluator: Evaluator[_Value]) -> Evaluator[_Value]:
        if hasattr(evaluator, _EVALUATOR_ATTR):
            raise TypeError(f"{decorator} requires a function with only one evaluator decorator")
        parameters = tuple(inspect.signature(evaluator).parameters.values())
        if (
            not inspect.iscoroutinefunction(evaluator)
            or len(parameters) != 1
            or parameters[0].kind
            not in (
                inspect.Parameter.POSITIONAL_ONLY,
                inspect.Parameter.POSITIONAL_OR_KEYWORD,
            )
        ):
            raise TypeError(
                f"{decorator} on {evaluator.__name__} requires an async function taking one EvaluatorInput"
            )
        try:
            hints = get_type_hints(evaluator)
        except NameError as exc:
            raise TypeError(
                f"{decorator} on {evaluator.__name__} cannot resolve its annotations: {exc}"
            ) from exc
        result_type = hints.get("return")
        if (
            hints.get(parameters[0].name) is not EvaluatorInput
            or not isinstance(result_type, type)
            or not issubclass(result_type, EvaluatorResult)
        ):
            raise TypeError(
                f"{decorator} on {evaluator.__name__} requires "
                "(EvaluatorInput) -> EvaluatorResult[T]"
            )

        evaluator_name = evaluator.__name__ if name is None else name
        if not isinstance(evaluator_name, str) or not evaluator_name.strip():
            raise ValueError(f"{decorator} on {evaluator.__name__} requires a non-blank name")

        @wraps(evaluator, updated=())
        async def evaluate(evaluation: EvaluatorInput) -> EvaluatorResult[_Value]:
            result = await evaluator(evaluation)
            if not isinstance(result, EvaluatorResult):
                raise ApplicationError(
                    f"{evaluator_name} returned {type(result).__name__}; expected EvaluatorResult",
                    type="InvalidEvaluatorResult",
                    non_retryable=True,
                )
            try:
                # Validate a fresh snapshot because the author may have mutated the result.
                outcome = result_type.model_validate(
                    {
                        "status": result.status,
                        "value": result.value,
                        "reasoning": result.reasoning,
                        "error_kind": result.error_kind,
                    }
                )
            except ValidationError as exc:
                reason = exc.errors(include_input=False, include_url=False)[0]["msg"]
                raise ApplicationError(
                    reason, type="InvalidEvaluatorResult", non_retryable=True
                ) from None
            if outcome.status == "error":
                outcome.error_kind = "reported"
            return outcome

        decorated = evaluate
        if kind == "activity":

            async def run(
                events: list[AgentEvent], turn_id: str | _EvaluatorContext
            ) -> EvaluatorResult[_Value]:
                context = (
                    _EvaluatorContext(turn_id=turn_id)
                    if isinstance(turn_id, str)
                    else turn_id
                )
                return await evaluate(
                    EvaluatorInput(
                        turn_id=context.turn_id,
                        events=AgentEvents(events),
                        expected_output=context.expected_output,
                    )
                )

            # The SDK uses the Activity annotation to decode the result in the Workflow.
            run.__annotations__["return"] = result_type
            activity_body = activity.defn(name=evaluator_name)(run)
            config: workflow.ActivityConfig = {
                "start_to_close_timeout": timedelta(minutes=5),
                "retry_policy": _EVALUATOR_RETRY,
                **(activity_config or {}),
            }

            @wraps(evaluator, updated=())
            async def dispatch(evaluation: EvaluatorInput) -> EvaluatorResult[_Value]:
                context = (
                    evaluation.turn_id
                    if evaluation.expected_output is None
                    else _EvaluatorContext(
                        turn_id=evaluation.turn_id,
                        expected_output=evaluation.expected_output,
                    )
                )
                return await workflow.execute_activity(
                    activity_body,
                    args=[evaluation.events.all, context],
                    **config,
                )

            vars(dispatch)["activity"] = activity_body
            decorated = dispatch

        vars(decorated)[_EVALUATOR_ATTR] = evaluator_name
        return decorated

    return decorate(fn) if fn is not None else decorate
