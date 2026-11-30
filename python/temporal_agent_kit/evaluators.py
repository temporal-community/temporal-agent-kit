"""Authoring and dispatch for inline and Activity evals."""

from __future__ import annotations

import inspect
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import timedelta
from functools import wraps
from typing import Literal, get_type_hints, overload

from pydantic import BaseModel, ConfigDict, ValidationError, model_validator
from temporalio import activity, workflow
from temporalio.common import RetryPolicy
from temporalio.exceptions import ApplicationError

from temporal_agent_kit.agent_events import AgentEvents
from temporal_agent_kit.agent_protocol import AgentEvent

__all__ = ["EvaluatorInput", "EvaluatorResult", "activity_evaluator_defn", "evaluator_defn"]


@dataclass(frozen=True)
class EvaluatorInput:
    """The requested turn ID and the retained events captured through that turn."""

    turn_id: str
    events: AgentEvents

    @property
    def turn_events(self) -> AgentEvents:
        """Events for the requested turn, including its subagents in merged order."""
        return self.events._for_turn_tree(self.turn_id)


class EvaluatorResult(BaseModel):
    """The outcome of one evaluator. A numeric value can have an inclusive range."""

    model_config = ConfigDict(allow_inf_nan=False)

    status: Literal["completed", "skipped", "error"]
    value: float | str | None = None
    value_range: tuple[float, float] | None = None
    reasoning: str | None = None
    error_kind: Literal["reported", "execution"] | None = None

    @model_validator(mode="after")
    def _validate_outcome(self) -> EvaluatorResult:
        if self.status == "completed" and self.value is None:
            raise ValueError("completed outcomes require a value")
        if self.status != "completed" and (
            self.value is not None or not (self.reasoning or "").strip()
        ):
            raise ValueError("skipped and error outcomes require reasoning and no score")
        if self.status != "error" and self.error_kind is not None:
            raise ValueError("error_kind is only allowed for error outcomes")
        if self.value_range is None:
            return self
        if self.value is None or isinstance(self.value, str):
            raise ValueError("value_range requires a numeric value")
        lower, upper = self.value_range
        if lower > upper:
            raise ValueError(
                "value_range lower bound must be less than or equal to its upper bound"
            )
        if not lower <= self.value <= upper:
            raise ValueError("value must be within value_range")
        return self


Evaluator = Callable[[EvaluatorInput], Awaitable[EvaluatorResult]]
_EvaluatorKind = Literal["inline", "activity"]
_EVALUATOR_ATTR = "__agent_evaluator__"
_EVALUATOR_RETRY = RetryPolicy(maximum_attempts=3)


@overload
def evaluator_defn(fn: Evaluator, /, *, name: str | None = None) -> Evaluator: ...


@overload
def evaluator_defn(*, name: str | None = None) -> Callable[[Evaluator], Evaluator]: ...


def evaluator_defn(
    fn: Evaluator | None = None, /, *, name: str | None = None
) -> Evaluator | Callable[[Evaluator], Evaluator]:
    """Define an async evaluator that runs inline as deterministic eval suite Workflow code."""
    return _define_evaluator(fn, kind="inline", name=name)


@overload
def activity_evaluator_defn(fn: Evaluator, /, *, name: str | None = None) -> Evaluator: ...


@overload
def activity_evaluator_defn(*, name: str | None = None) -> Callable[[Evaluator], Evaluator]: ...


def activity_evaluator_defn(
    fn: Evaluator | None = None, /, *, name: str | None = None
) -> Evaluator | Callable[[Evaluator], Evaluator]:
    """Return a Workflow dispatcher with the registered Activity body on `.activity`.

    The evaluator name defaults to the function name. Pass `name` to override the
    result key and the suffix of the Activity type.
    """
    return _define_evaluator(fn, kind="activity", name=name)


def _define_evaluator(
    fn: Evaluator | None, *, kind: _EvaluatorKind, name: str | None
) -> Evaluator | Callable[[Evaluator], Evaluator]:
    decorator = "@agent.evaluator_defn" if kind == "inline" else "@agent.activity_evaluator_defn"

    def decorate(evaluator: Evaluator) -> Evaluator:
        if hasattr(evaluator, _EVALUATOR_ATTR):
            raise TypeError(f"{decorator} requires a function with only one evaluator decorator")
        parameters = tuple(inspect.signature(evaluator).parameters.values())
        if (
            not inspect.iscoroutinefunction(evaluator)
            or len(parameters) != 1
            or parameters[0].kind
            not in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)
        ):
            raise TypeError(
                f"{decorator} requires an async function taking one EvaluatorInput"
            )
        hints = get_type_hints(evaluator)
        if (
            hints.get(parameters[0].name) is not EvaluatorInput
            or hints.get("return") is not EvaluatorResult
        ):
            raise TypeError(f"{decorator} requires (EvaluatorInput) -> EvaluatorResult")

        evaluator_name = evaluator.__name__ if name is None else name
        if not evaluator_name.strip():
            raise ValueError(f"{decorator} requires a non-blank name")

        @wraps(evaluator, updated=())
        async def evaluate(evaluation: EvaluatorInput) -> EvaluatorResult:
            result = await evaluator(evaluation)
            try:
                # Validate a fresh snapshot because the author may have mutated the result.
                outcome = EvaluatorResult.model_validate(
                    result.model_dump() if isinstance(result, EvaluatorResult) else result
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
            activity_type = f"agentkit.eval.{evaluator_name}"

            @activity.defn(name=activity_type)
            async def run(events: list[AgentEvent], turn_id: str) -> EvaluatorResult:
                return await evaluate(EvaluatorInput(turn_id=turn_id, events=AgentEvents(events)))

            @wraps(evaluator, updated=())
            async def dispatch(evaluation: EvaluatorInput) -> EvaluatorResult:
                return await workflow.execute_activity(
                    activity_type,
                    args=[evaluation.events.all, evaluation.turn_id],
                    result_type=EvaluatorResult,
                    start_to_close_timeout=timedelta(minutes=5),
                    retry_policy=_EVALUATOR_RETRY,
                )

            vars(dispatch)["activity"] = run
            decorated = dispatch

        vars(decorated)[_EVALUATOR_ATTR] = evaluator_name
        return decorated

    return decorate(fn) if fn is not None else decorate
