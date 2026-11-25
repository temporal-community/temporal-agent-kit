"""Authoring and dispatch for inline and Activity evals."""

from __future__ import annotations

import inspect
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import timedelta
from enum import StrEnum
from functools import wraps
from typing import Literal, get_type_hints, overload

from pydantic import (
    BaseModel,
    ConfigDict,
    ValidationError,
    ValidationInfo,
    field_validator,
    model_validator,
)
from temporalio import activity, workflow
from temporalio.common import RetryPolicy
from temporalio.exceptions import ApplicationError

from temporal_agent_kit.agent_protocol import AgentEvent
from temporal_agent_kit.evals.agent_events import AgentEvents

__all__ = ["EvaluatorInput", "EvaluatorResult", "PassFail", "activity_evaluator_defn", "evaluator_defn"]


@dataclass(frozen=True)
class EvaluatorInput:
    """The requested turn ID and the retained events captured through that turn."""

    turn_id: str
    events: AgentEvents

    @property
    def turn_events(self) -> AgentEvents:
        """Events for the requested turn, including its subagents in merged order."""
        return self.events._for_turn_tree(self.turn_id)


class PassFail(StrEnum):
    """A binary verdict from an evaluator."""

    PASS = "pass"
    FAIL = "fail"


class EvaluatorResult(BaseModel):
    """The outcome of one evaluator. A numeric value can have an inclusive range."""

    model_config = ConfigDict(allow_inf_nan=False)

    status: Literal["completed", "skipped", "error"]
    value_type: Literal["pass_fail"] | None = None
    value: float | str | PassFail | None = None
    value_range: tuple[float, float] | None = None
    reasoning: str | None = None
    error_kind: Literal["reported", "execution"] | None = None

    @field_validator("value", mode="before")
    @classmethod
    def _decode_value(cls, value: object, info: ValidationInfo) -> object:
        # JSON encodes PassFail as a string. The tag distinguishes it from a string score.
        if info.data.get("value_type") == "pass_fail" and value is not None:
            return PassFail(value)
        return value

    @model_validator(mode="after")
    def _validate_outcome(self) -> EvaluatorResult:
        if isinstance(self.value, PassFail):
            self.value_type = "pass_fail"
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
_EVALUATOR_VALUE_TYPE_ATTR = "__agent_evaluator_value_type__"
_EVALUATOR_RETRY = RetryPolicy(maximum_attempts=3)


@overload
def evaluator_defn(fn: Evaluator, /, *, name: str | None = None) -> Evaluator: ...


@overload
def evaluator_defn(
    *, name: str | None = None, value_type: type[PassFail] | None = None
) -> Callable[[Evaluator], Evaluator]: ...


def evaluator_defn(
    fn: Evaluator | None = None, /, *, name: str | None = None,
    value_type: type[PassFail] | None = None,
) -> Evaluator | Callable[[Evaluator], Evaluator]:
    """Define an async evaluator that runs inline as deterministic eval suite Workflow code."""
    return _define_evaluator(fn, kind="inline", name=name, value_type=value_type)


@overload
def activity_evaluator_defn(fn: Evaluator, /, *, name: str | None = None) -> Evaluator: ...


@overload
def activity_evaluator_defn(
    *, name: str | None = None, value_type: type[PassFail] | None = None
) -> Callable[[Evaluator], Evaluator]: ...


def activity_evaluator_defn(
    fn: Evaluator | None = None, /, *, name: str | None = None,
    value_type: type[PassFail] | None = None,
) -> Evaluator | Callable[[Evaluator], Evaluator]:
    """Return a Workflow dispatcher with the registered Activity body on `.activity`.

    The evaluator name defaults to the function name. Pass `name` to override the
    result key and the Activity type.
    """
    return _define_evaluator(fn, kind="activity", name=name, value_type=value_type)


def _define_evaluator(
    fn: Evaluator | None, *, kind: _EvaluatorKind, name: str | None,
    value_type: type[PassFail] | None,
) -> Evaluator | Callable[[Evaluator], Evaluator]:
    decorator = "@agent.evaluator_defn" if kind == "inline" else "@agent.activity_evaluator_defn"
    if value_type is not None and value_type is not PassFail:
        raise TypeError(f"{decorator} accepts PassFail as value_type")
    result_value_type = "pass_fail" if value_type is PassFail else None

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
            if outcome.status == "completed" and outcome.value_type != result_value_type:
                reason = (
                    "value_type=PassFail requires a PassFail value"
                    if result_value_type == "pass_fail"
                    else "a PassFail value requires value_type=PassFail"
                )
                raise ApplicationError(reason, type="InvalidEvaluatorResult", non_retryable=True)
            outcome.value_type = result_value_type
            if outcome.status == "error":
                outcome.error_kind = "reported"
            return outcome

        decorated = evaluate
        if kind == "activity":
            @activity.defn(name=evaluator_name)
            async def run(events: list[AgentEvent], turn_id: str) -> EvaluatorResult:
                return await evaluate(EvaluatorInput(turn_id=turn_id, events=AgentEvents(events)))

            @wraps(evaluator, updated=())
            async def dispatch(evaluation: EvaluatorInput) -> EvaluatorResult:
                return await workflow.execute_activity(
                    run,
                    args=[evaluation.events.all, evaluation.turn_id],
                    start_to_close_timeout=timedelta(minutes=5),
                    retry_policy=_EVALUATOR_RETRY,
                )

            vars(dispatch)["activity"] = run
            decorated = dispatch

        vars(decorated)[_EVALUATOR_ATTR] = evaluator_name
        vars(decorated)[_EVALUATOR_VALUE_TYPE_ATTR] = result_value_type
        return decorated

    return decorate(fn) if fn is not None else decorate
