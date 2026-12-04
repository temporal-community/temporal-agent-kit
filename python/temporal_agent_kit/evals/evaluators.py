"""Authoring and dispatch for inline and Activity evals."""

from __future__ import annotations

import inspect
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import timedelta
from enum import StrEnum
from functools import wraps
from typing import Literal, NamedTuple, get_type_hints, overload

from pydantic import BaseModel, ConfigDict, JsonValue, ValidationError, model_validator
from temporalio import activity, workflow
from temporalio.common import RetryPolicy
from temporalio.exceptions import ApplicationError

from temporal_agent_kit.agent_protocol import AgentEvent
from temporal_agent_kit.evals.agent_events import AgentEvents

__all__ = ["EvaluatorInput", "EvaluatorResult", "PassFail", "activity_evaluator_defn", "evaluator_defn"]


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


class PassFail(StrEnum):
    """A binary verdict from an evaluator."""

    PASS = "pass"
    FAIL = "fail"


class EvaluatorResult(BaseModel):
    """The outcome of one evaluator. A numeric value can have an inclusive range.

    The Kit populates `pass_fail` from the evaluator's decorator when running a suite.
    """

    model_config = ConfigDict(allow_inf_nan=False)

    status: Literal["completed", "skipped", "error"]
    value: float | str | None = None
    value_range: tuple[float, float] | None = None
    verdict: PassFail | None = None
    details: dict[str, JsonValue] | None = None
    pass_fail: bool = False
    reasoning: str | None = None
    error_kind: Literal["reported", "execution"] | None = None

    @model_validator(mode="after")
    def _validate_outcome(self) -> EvaluatorResult:
        if self.verdict is not None:
            self.pass_fail = True
        if self.status == "completed" and self.pass_fail and self.verdict is None:
            raise ValueError("completed pass/fail outcomes require a verdict")
        if self.status == "completed" and self.value is None and self.verdict is None:
            raise ValueError("completed outcomes require a value or verdict")
        if self.status != "completed" and (
            self.value is not None or self.verdict is not None or not (self.reasoning or "").strip()
        ):
            raise ValueError(
                "skipped and error outcomes require reasoning and cannot include a value or verdict"
            )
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


class _EvaluatorMetadata(NamedTuple):
    name: str
    pass_fail: bool


class _EvaluatorContext(BaseModel):
    turn_id: str
    expected_output: JsonValue = None


def _get_evaluator_metadata(evaluator: object) -> _EvaluatorMetadata | None:
    metadata = getattr(evaluator, _EVALUATOR_ATTR, None)
    # A passed-through evaluator can carry a metadata type from outside the Workflow sandbox.
    if not callable(evaluator) or not isinstance(metadata, tuple) or len(metadata) != 2:
        return None
    name, pass_fail = metadata
    if not isinstance(name, str) or not isinstance(pass_fail, bool):
        return None
    return _EvaluatorMetadata(name=name, pass_fail=pass_fail)


def _validate_evaluator_result(outcome: EvaluatorResult, *, pass_fail: bool) -> EvaluatorResult:
    if outcome.status == "completed":
        if pass_fail and outcome.verdict is None:
            raise ApplicationError(
                "pass_fail=True requires a verdict", type="InvalidEvaluatorResult", non_retryable=True
            )
        if not pass_fail and outcome.verdict is not None:
            raise ApplicationError(
                "a verdict requires pass_fail=True", type="InvalidEvaluatorResult", non_retryable=True
            )
    outcome.pass_fail = pass_fail
    return outcome


@overload
def evaluator_defn(
    fn: Evaluator, /, *, name: str | None = None, pass_fail: bool = False
) -> Evaluator: ...


@overload
def evaluator_defn(
    *, name: str | None = None, pass_fail: bool = False
) -> Callable[[Evaluator], Evaluator]: ...


def evaluator_defn(
    fn: Evaluator | None = None, /, *, name: str | None = None, pass_fail: bool = False
) -> Evaluator | Callable[[Evaluator], Evaluator]:
    """Define an async evaluator that runs inline as deterministic eval suite Workflow code."""
    return _define_evaluator(fn, kind="inline", name=name, pass_fail=pass_fail)


@overload
def activity_evaluator_defn(
    fn: Evaluator, /, *, name: str | None = None, pass_fail: bool = False
) -> Evaluator: ...


@overload
def activity_evaluator_defn(
    *, name: str | None = None, pass_fail: bool = False
) -> Callable[[Evaluator], Evaluator]: ...


def activity_evaluator_defn(
    fn: Evaluator | None = None, /, *, name: str | None = None, pass_fail: bool = False
) -> Evaluator | Callable[[Evaluator], Evaluator]:
    """Return a Workflow dispatcher with the registered Activity body on `.activity`.

    The evaluator name defaults to the function name. Pass `name` to override the
    result key and the Activity type.
    """
    return _define_evaluator(fn, kind="activity", name=name, pass_fail=pass_fail)


def _define_evaluator(
    fn: Evaluator | None, *, kind: _EvaluatorKind, name: str | None, pass_fail: bool
) -> Evaluator | Callable[[Evaluator], Evaluator]:
    decorator = "@agent.evaluator_defn" if kind == "inline" else "@agent.activity_evaluator_defn"
    if not isinstance(pass_fail, bool):
        raise TypeError(f"{decorator} requires pass_fail to be a bool")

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
            return _validate_evaluator_result(outcome, pass_fail=pass_fail)

        decorated = evaluate
        if kind == "activity":
            @activity.defn(name=evaluator_name)
            async def run(
                events: list[AgentEvent], turn_id: str | _EvaluatorContext
            ) -> EvaluatorResult:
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

            @wraps(evaluator, updated=())
            async def dispatch(evaluation: EvaluatorInput) -> EvaluatorResult:
                context = (
                    evaluation.turn_id
                    if evaluation.expected_output is None
                    else _EvaluatorContext(
                        turn_id=evaluation.turn_id,
                        expected_output=evaluation.expected_output,
                    )
                )
                return await workflow.execute_activity(
                    run,
                    args=[evaluation.events.all, context],
                    start_to_close_timeout=timedelta(minutes=5),
                    retry_policy=_EVALUATOR_RETRY,
                )

            vars(dispatch)["activity"] = run
            decorated = dispatch

        vars(decorated)[_EVALUATOR_ATTR] = _EvaluatorMetadata(
            name=evaluator_name, pass_fail=pass_fail
        )
        return decorated

    return decorate(fn) if fn is not None else decorate
