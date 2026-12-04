"""Declare Workflow-backed eval suites and run their evaluators."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Sequence
from copy import deepcopy
from datetime import timedelta
from typing import Literal, TypeVar, overload

from pydantic import BaseModel, JsonValue
from temporalio import workflow
from temporalio.common import RetryPolicy
from temporalio.exceptions import (
    ActivityError,
    ApplicationError,
    is_cancelled_exception,
)

from temporal_agent_kit.agent_protocol import AgentEvent
from temporal_agent_kit.evals.agent_events import AgentEvents
from temporal_agent_kit.evals.evaluators import (
    Evaluator,
    EvaluatorInput,
    EvaluatorResult,
    PassFail,
    _get_evaluator_metadata,
    _validate_evaluator_result,
)
from temporal_agent_kit.evals.trajectory_activities import (
    AgentTurn,
    TrajectoryActivities,
)

__all__ = ["EvalSuiteInput", "EvalSuiteResult", "eval_suite_defn"]

_RETRY = RetryPolicy(maximum_attempts=3)
_SuiteVerdict = Literal["pass", "fail", "incomplete", "unscored"]


class EvalSuiteInput(BaseModel):
    """An agent turn and optional reference output for its evaluators."""

    source: AgentTurn
    expected_output: JsonValue = None


class EvalSuiteResult(BaseModel):
    """The suite verdict and outcomes keyed by evaluator name for the requested agent turn."""

    schema_version: Literal[1] = 1
    source: AgentTurn
    results: dict[str, EvaluatorResult]
    verdict: _SuiteVerdict


_Suite = TypeVar("_Suite", bound=type)


@overload
def eval_suite_defn(cls: _Suite, /) -> _Suite: ...


@overload
def eval_suite_defn(*, name: str | None = None) -> Callable[[_Suite], _Suite]: ...


def eval_suite_defn(
    cls: _Suite | None = None, /, *, name: str | None = None
) -> _Suite | Callable[[_Suite], _Suite]:
    """Declare an eval suite Workflow from a class that lists its ``evaluators``.

    Register the class in the worker's workflows and pass its evaluators to
    ``AgentKitPlugin(evaluators=...)`` on the client.
    Start its generated ``run`` with an ``AgentTurn``. To supply an expected output, wrap the
    turn in an ``EvalSuiteInput``. The Workflow type defaults to the class name.
    """

    def decorate(suite: _Suite) -> _Suite:
        if hasattr(suite, "run"):
            raise TypeError(f"{suite.__name__} defines run, which @agent.eval_suite_defn provides")
        evaluators = vars(suite).get("evaluators")
        if (
            not isinstance(evaluators, Sequence)
            or isinstance(evaluators, (str, bytes))
            or not evaluators
        ):
            raise TypeError(
                f"@agent.eval_suite_defn requires a non-empty {suite.__name__}.evaluators sequence"
            )
        named_evaluators: dict[str, tuple[Evaluator, bool]] = {}
        for evaluator in evaluators:
            metadata = _get_evaluator_metadata(evaluator)
            if metadata is None:
                raise TypeError(
                    f"{suite.__name__}.evaluators accepts only @agent.evaluator_defn "
                    "and @agent.activity_evaluator_defn functions"
                )
            if metadata.name in named_evaluators:
                raise ValueError(f"duplicate evaluator name {metadata.name!r} in {suite.__name__}")
            named_evaluators[metadata.name] = (evaluator, metadata.pass_fail)
        suite.run = _suite_run(suite, named_evaluators)  # type: ignore[attr-defined]
        return workflow.defn(name=name)(suite)

    return decorate(cls) if cls is not None else decorate


def _suite_run(
    suite: type, evaluators: dict[str, tuple[Evaluator, bool]]
) -> Callable[..., Awaitable[EvalSuiteResult]]:
    async def run(self: object, request: AgentTurn | EvalSuiteInput) -> EvalSuiteResult:
        if isinstance(request, EvalSuiteInput):
            source = request.source
            expected_output = request.expected_output
        else:
            source = request
            expected_output = None
        trajectory = await workflow.execute_activity_method(
            TrajectoryActivities.capture_trajectory,
            source,
            start_to_close_timeout=timedelta(minutes=2),
            retry_policy=_RETRY,
        )
        outcomes = await asyncio.gather(
            *(
                _run_evaluator(
                    evaluator,
                    trajectory.events,
                    trajectory.turn_id,
                    expected_output,
                    pass_fail=pass_fail,
                )
                for evaluator, pass_fail in evaluators.values()
            )
        )
        results = dict(zip(evaluators, outcomes, strict=True))
        return EvalSuiteResult(
            source=source,
            verdict=_determine_suite_verdict(
                [results[name] for name, (_, pass_fail) in evaluators.items() if pass_fail]
            ),
            results=results,
        )

    run.__qualname__ = f"{suite.__qualname__}.run"
    run.__module__ = suite.__module__
    run.__annotations__ = {
        "request": AgentTurn | EvalSuiteInput,
        "return": EvalSuiteResult,
    }
    return workflow.run(run)


def _determine_suite_verdict(checks: Sequence[EvaluatorResult]) -> _SuiteVerdict:
    if any(outcome.verdict is PassFail.FAIL for outcome in checks):
        return "fail"
    if any(outcome.status == "error" for outcome in checks):
        return "incomplete"
    if any(outcome.verdict is PassFail.PASS for outcome in checks):
        return "pass"
    return "unscored"


async def _run_evaluator(
    evaluator: Evaluator,
    events: list[AgentEvent],
    turn_id: str,
    expected_output: JsonValue,
    *,
    pass_fail: bool,
) -> EvaluatorResult:
    try:
        if getattr(evaluator, "activity", None) is None:
            # Isolate mutable inputs across inline evaluators in the same Workflow.
            events = [event.model_copy(deep=True) for event in events]
            expected_output = deepcopy(expected_output)
        outcome = await evaluator(
            EvaluatorInput(
                turn_id=turn_id,
                events=AgentEvents(events),
                expected_output=expected_output,
            )
        )
        # A passed-through dispatcher can decode into the host's EvaluatorResult class.
        if not isinstance(outcome, EvaluatorResult):
            outcome = EvaluatorResult.model_validate(outcome.model_dump())
        return _validate_evaluator_result(outcome, pass_fail=pass_fail)
    except Exception as exc:
        if is_cancelled_exception(exc):
            raise
        cause = exc.cause if isinstance(exc, ActivityError) and exc.cause else exc
        return _execution_error(cause, pass_fail=pass_fail)


def _execution_error(exc: BaseException, *, pass_fail: bool) -> EvaluatorResult:
    error_type = type(exc).__name__
    if isinstance(exc, ApplicationError):
        error_type = exc.type or error_type
        message = exc.message.strip()
    else:
        message = str(exc).strip()
    return EvaluatorResult(
        status="error",
        pass_fail=pass_fail,
        error_kind="execution",
        reasoning=f"{error_type}: {message}" if message else error_type,
    )
