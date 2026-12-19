"""Declare Workflow-backed eval suites and run their evaluators."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from datetime import timedelta
from enum import StrEnum
from inspect import Parameter, iscoroutinefunction, signature
from math import isfinite
from typing import Annotated, Any, ClassVar, Generic, Literal, cast, get_args, get_origin, overload

from pydantic import BaseModel, Field, JsonValue, StrictFloat, StrictInt, TypeAdapter
from pydantic_core import to_jsonable_python
from temporalio import workflow
from temporalio.common import RetryPolicy
from typing_extensions import TypeVar
from temporalio.exceptions import (
    ActivityError,
    ApplicationError,
    is_cancelled_exception,
)

from temporal_agent_kit.agent_protocol import AGENT_KIT_MEMO_PREFIX, AgentEvent
from temporal_agent_kit.evals.agent_events import AgentEvents
from temporal_agent_kit.evals.evaluators import (
    Evaluator,
    EvaluatorInput,
    EvaluatorResult,
    _get_evaluator_name,
)
from temporal_agent_kit.evals.suite_params import (
    EvalSuiteParams,
    NoParams,
    _ParamRef,
    _decode_params,
    _encode_params,
    _fill_params_trial_uuid,
)
from temporal_agent_kit.evals.trajectory_activities import (
    AgentTurn,
    TrajectoryActivities,
)
from temporal_agent_kit.evals.trial_usage import ModelTokens, model_tokens

__all__ = [
    "EVAL_SOURCE_MEMO",
    "EVAL_VERDICT_MEMO",
    "AtMost",
    "Check",
    "CheckOutcome",
    "CheckResult",
    "Criterion",
    "Custom",
    "CustomCriterion",
    "EvalSuite",
    "EvalSuiteInput",
    "Equals",
    "EvalSuiteResult",
    "eval_suite_defn",
    "eval_suite_schema",
    "is_eval_suite",
]

EVAL_SOURCE_MEMO = f"{AGENT_KIT_MEMO_PREFIX}eval_source"
"""The memo key under which every suite run records the ``AgentTurn`` it evaluates, so a
visibility listing shows each run's source without reading its history."""

EVAL_VERDICT_MEMO = f"{AGENT_KIT_MEMO_PREFIX}eval_verdict"
"""The memo key under which a suite run records its verdict as it completes, so a visibility
listing shows each finished run's verdict without reading its result."""

# Suite metadata shared by the decorator, experiment builder, and schema generator.
_SUITE_DECLARATION = "__agent_kit_eval_suite__"

_RETRY = RetryPolicy(maximum_attempts=3)
_SuiteVerdict = Literal["pass", "fail", "incomplete", "unscored"]


_P = TypeVar("_P", bound=EvalSuiteParams, default=NoParams)
_Value = TypeVar("_Value")


class EvalSuite(Generic[_P]):
    """Base class associating a declared suite with its parameter model."""

    evaluators: ClassVar[tuple[Evaluator[Any], ...]]

    async def run(self, request: EvalSuiteInput) -> EvalSuiteResult:
        raise NotImplementedError("Declare the suite with @agent.eval_suite_defn")


@dataclass(frozen=True)
class Check(Generic[_Value]):
    """An evaluator and the deterministic criterion that judges its value."""

    evaluator: Evaluator[_Value]
    criterion: AtMost | Equals | Custom[_Value, Any]


@dataclass(frozen=True)
class AtMost:
    """Pass when a numeric value is at or below this limit."""

    value: StrictInt | StrictFloat
    operator: Literal["lte"] = field(default="lte", init=False)

    def __post_init__(self) -> None:
        if isinstance(self.value, _ParamRef):
            return
        if isinstance(self.value, bool) or not isinstance(self.value, (int, float)):
            raise TypeError("AtMost requires a numeric threshold")
        if isinstance(self.value, float) and not isfinite(self.value):
            raise ValueError("AtMost requires a finite threshold")

    def __call__(self, value: float) -> bool:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise TypeError("AtMost requires a numeric evaluator value")
        return value <= self.value


_JSON_VALUE = TypeAdapter(JsonValue)


@dataclass(frozen=True)
class Equals:
    """Pass when the evaluator's value matches the expected value."""

    value: JsonValue
    operator: Literal["eq"] = field(default="eq", init=False)

    def __post_init__(self) -> None:
        if not isinstance(self.value, _ParamRef):
            _JSON_VALUE.validate_python(self.value, strict=True)
            json.dumps(self.value, allow_nan=False)

    def __call__(self, value: Any) -> bool:
        return _json_equals(to_jsonable_python(value), self.value)


def _json_equals(actual: JsonValue, expected: JsonValue) -> bool:
    # JSON equality any language can reproduce: objects by key, arrays in order, numbers by
    # value (JSON has one number type), and booleans never equal to numbers.
    if isinstance(actual, dict) and isinstance(expected, dict):
        return actual.keys() == expected.keys() and all(
            _json_equals(actual[key], value) for key, value in expected.items()
        )
    if isinstance(actual, list) and isinstance(expected, list):
        return len(actual) == len(expected) and all(
            _json_equals(left, right) for left, right in zip(actual, expected)
        )
    if isinstance(actual, (dict, list)) or isinstance(expected, (dict, list)):
        return False
    return isinstance(actual, bool) == isinstance(expected, bool) and actual == expected


@dataclass(frozen=True)
class Custom(Generic[_Value, _P]):
    """A deterministic criterion and a description of what it checks, shown with its results."""

    fn: Callable[[_Value], bool] | Callable[[_Value, _P], bool]
    description: str

    def __post_init__(self) -> None:
        if not isinstance(self.description, str) or not self.description.strip():
            raise TypeError("Custom requires a description of what the criterion checks")


class CustomCriterion(BaseModel):
    """The recorded identity of a custom criterion."""

    operator: Literal["custom"]
    name: str
    description: str


Criterion = Annotated[AtMost | Equals | CustomCriterion, Field(discriminator="operator")]


class CheckOutcome(StrEnum):
    PASS = "pass"
    FAIL = "fail"
    SKIPPED = "skipped"
    ERROR = "error"


class CheckResult(BaseModel):
    """The outcome of applying a suite rule to an evaluator's result."""

    outcome: CheckOutcome
    result: EvaluatorResult[JsonValue]
    criterion: Criterion
    error: str | None = None


class EvalSuiteInput(BaseModel):
    """The turn to score and any suite parameters supplied by the caller."""

    source: AgentTurn
    params: dict[str, JsonValue] | None = None
    # The trial this run scores: every evaluator receives it, and it replaces every
    # ``TRIAL_UUID`` in the params. An experiment passes its trial's ID; when ``None``, the
    # suite generates one.
    trial_uuid: str | None = None

    @classmethod
    def of(cls, source: AgentTurn, params: EvalSuiteParams | None = None) -> EvalSuiteInput:
        """The input for a suite run on ``source``, with typed params for the suite to apply."""
        return cls(source=source, params=_encode_params(params) if params is not None else None)


class EvalSuiteResult(BaseModel):
    """The verdict, checks, and observations for the requested agent turn."""

    schema_version: Literal[2] = 2
    source: AgentTurn
    checks: dict[str, CheckResult]
    observations: dict[str, EvaluatorResult[JsonValue]]
    verdict: _SuiteVerdict
    params: dict[str, JsonValue]
    # The evaluated turn's token totals by model, its subagents included, read from the
    # trajectory the suite captured. ``None`` when the suite did not report them.
    usage: list[ModelTokens] | None = None


_Suite = TypeVar("_Suite", bound=type)


@overload
def eval_suite_defn(cls: _Suite, /) -> _Suite: ...


@overload
def eval_suite_defn(
    *, name: str | None = None, task: str | None = None
) -> Callable[[_Suite], _Suite]: ...


def eval_suite_defn(
    cls: _Suite | None = None, /, *, name: str | None = None, task: str | None = None
) -> _Suite | Callable[[_Suite], _Suite]:
    """Declare a suite Workflow from its checks and observations.

    Register the class in the worker's workflows and pass its combined ``evaluators``
    list to ``AgentKitPlugin``. Start the Workflow with an ``EvalSuiteInput`` to capture once
    and run the evaluators concurrently. The result also reports the turn's token usage by model,
    totaled from the same capture. The Workflow type defaults to the class name.
    Set task to the Harbor task name when the suite grades a published dataset task.
    """

    def decorate(suite: _Suite) -> _Suite:
        if not issubclass(suite, EvalSuite):
            raise TypeError(f"{suite.__name__} must subclass EvalSuite")
        if task is not None and not task.strip():
            raise ValueError("A suite’s Harbor task name must be nonempty")
        params_type = _suite_params_type(suite)
        if suite.run is not EvalSuite.run:
            raise TypeError(f"{suite.__name__} defines run, which @agent.eval_suite_defn provides")
        if "evaluators" in vars(suite):
            raise TypeError(
                f"{suite.__name__}.evaluators is generated. Declare checks or observations instead."
            )
        checks = _suite_members(suite, "checks")
        observations = _suite_members(suite, "observations")
        if not checks and not observations:
            raise TypeError(f"{suite.__name__} requires at least one check or observation")

        named_evaluators: dict[str, Evaluator[Any]] = {}
        named_checks: dict[str, _DeclaredCriterion] = {}
        for index, check in enumerate(checks):
            evaluator = getattr(check, "evaluator", None)
            evaluator_name = _get_evaluator_name(evaluator)
            if evaluator_name is None:
                raise TypeError(
                    f"{suite.__name__}.checks[{index}] requires Check with an evaluator "
                    "declared with @agent.evaluator_defn or @agent.activity_evaluator_defn"
                )
            criterion = getattr(check, "criterion", None)
            if not isinstance(criterion, (AtMost, Equals, Custom)):
                raise TypeError(f"{suite.__name__}: check {evaluator_name!r} requires a criterion")
            declared = _declare_criterion(criterion, params_type, evaluator_name)
            if evaluator_name in named_checks:
                raise ValueError(
                    f"{suite.__name__}: evaluator {evaluator_name!r} is listed twice in checks"
                )
            named_evaluators[evaluator_name] = cast(Evaluator[Any], evaluator)
            named_checks[evaluator_name] = declared

        for index, evaluator in enumerate(observations):
            evaluator_name = _get_evaluator_name(evaluator)
            if evaluator_name is None:
                raise TypeError(
                    f"{suite.__name__}.observations[{index}] requires an evaluator declared with "
                    "@agent.evaluator_defn or @agent.activity_evaluator_defn"
                )
            if evaluator_name in named_checks:
                raise ValueError(
                    f"{suite.__name__}: evaluator {evaluator_name!r} is listed in both checks and observations"
                )
            if evaluator_name in named_evaluators:
                raise ValueError(
                    f"{suite.__name__}: evaluator {evaluator_name!r} is listed twice in observations"
                )
            named_evaluators[evaluator_name] = evaluator

        declaration = _SuiteDeclaration(
            params=params_type,
            checks=named_checks,
            observations=tuple(name for name in named_evaluators if name not in named_checks),
            task=task,
        )
        suite.evaluators = tuple(named_evaluators.values())  # type: ignore[attr-defined]
        setattr(suite, _SUITE_DECLARATION, declaration)
        suite.run = _suite_run(suite, declaration, named_evaluators)  # type: ignore[attr-defined]
        return workflow.defn(name=name)(suite)

    return decorate(cls) if cls is not None else decorate


@dataclass(frozen=True)
class _DeclaredCriterion:
    rule: AtMost | Equals | Custom[Any, Any]
    takes_params: bool = False


@dataclass(frozen=True)
class _SuiteDeclaration:
    params: type[EvalSuiteParams]
    checks: dict[str, _DeclaredCriterion]
    observations: tuple[str, ...]
    task: str | None


def is_eval_suite(cls: type) -> bool:
    """Whether ``cls`` was declared with ``@agent.eval_suite_defn``."""
    return isinstance(vars(cls).get(_SUITE_DECLARATION), _SuiteDeclaration)


def eval_suite_schema(cls: type) -> dict[str, Any]:
    """The suite class ``cls`` as a JSON-serializable document, the eval suite's counterpart of
    an agent's schema document::

        {
          "eval_suite": "OpenAIHelloEvals",              # the workflow type name
          "source": "examples.openai_hello.evaluators:OpenAIHelloEvals",
          "checks": ["full_context_understanding", "reply_word_count"],
          "observations": ["count_failed_tools", "total_input_tokens", "request_type"],
        }

    ``checks`` and ``observations`` are evaluator names in declaration order, the keys of the
    suite result's mappings. Raises ``ValueError`` for a class that is not an eval suite.
    """
    declaration = vars(cls).get(_SUITE_DECLARATION)
    definition = workflow._Definition.from_class(cls)
    if not isinstance(declaration, _SuiteDeclaration) or definition is None:
        raise ValueError(f"{cls.__qualname__} is not an @agent.eval_suite_defn class")
    return {
        "eval_suite": definition.name,
        "source": f"{cls.__module__}:{cls.__qualname__}",
        "checks": list(declaration.checks),
        "observations": list(declaration.observations),
        "params": declaration.params.model_json_schema(mode="validation"),
    }


def _suite_members(suite: type, attribute: str) -> Sequence[Any]:
    members = vars(suite).get(attribute, ())
    if not isinstance(members, Sequence) or isinstance(members, (str, bytes)):
        raise TypeError(f"{suite.__name__}.{attribute} requires a sequence")
    return members


def _suite_params_type(suite: type) -> type[EvalSuiteParams]:
    for base in getattr(suite, "__orig_bases__", ()):
        if get_origin(base) is EvalSuite:
            (params_type,) = get_args(base)
            if isinstance(params_type, type) and issubclass(params_type, EvalSuiteParams):
                return params_type
            raise TypeError(f"{suite.__name__} must declare a concrete EvalSuiteParams type")
    return NoParams


def _suite_spec(suite: type) -> tuple[str, _SuiteDeclaration]:
    declaration = vars(suite).get(_SUITE_DECLARATION)
    definition = workflow._Definition.from_class(suite)
    if (
        not isinstance(declaration, _SuiteDeclaration)
        or definition is None
        or definition.name is None
    ):
        raise TypeError(f"{suite.__qualname__} is not an @agent.eval_suite_defn class")
    return definition.name, declaration


def _declare_criterion(
    criterion: AtMost | Equals | Custom[Any, Any],
    params_type: type[EvalSuiteParams],
    name: str,
) -> _DeclaredCriterion:
    if isinstance(criterion, Custom):
        if not callable(criterion.fn) or iscoroutinefunction(criterion.fn):
            raise TypeError(f"Check {name!r} requires a synchronous custom criterion")
        parameters = tuple(signature(criterion.fn).parameters.values())
        if len(parameters) not in (1, 2) or any(
            p.kind not in (Parameter.POSITIONAL_ONLY, Parameter.POSITIONAL_OR_KEYWORD)
            for p in parameters
        ):
            raise TypeError(
                f"Check {name!r} requires a custom criterion taking value or value and params"
            )
        if len(parameters) == 2 and params_type is NoParams:
            raise TypeError(f"Check {name!r} takes params but the suite has no params model")
        return _DeclaredCriterion(criterion, takes_params=len(parameters) == 2)
    ref = criterion.value
    if isinstance(ref, _ParamRef) and (
        not issubclass(params_type, ref.model) or ref.name not in params_type.model_fields
    ):
        raise TypeError(f"Check {name!r} references a field outside {params_type.__name__}")
    return _DeclaredCriterion(criterion)


def _resolve_criterion(
    declared: _DeclaredCriterion, params: EvalSuiteParams, params_json: dict[str, Any]
) -> tuple[Callable[[Any], object], Criterion]:
    criterion = declared.rule
    if isinstance(criterion, Custom):
        fn = criterion.fn
        label = getattr(fn, "__qualname__", type(fn).__qualname__)
        record = CustomCriterion(operator="custom", name=label, description=criterion.description)
        if declared.takes_params:
            fn_with_params = cast(Callable[[Any, Any], bool], fn)
            return lambda value: fn_with_params(value, params), record
        return cast(Callable[[Any], bool], fn), record
    if isinstance(criterion.value, _ParamRef):
        # Criteria hold JSON values: a date param compares and records as its ISO string.
        criterion = type(criterion)(params_json[criterion.value.name])
    return criterion, criterion


def _resolve_suite_checks(
    declaration: _SuiteDeclaration, params: EvalSuiteParams
) -> dict[str, tuple[Callable[[Any], object], Criterion]]:
    resolved = {}
    params_json = params.model_dump(mode="json")
    for name, criterion in declaration.checks.items():
        try:
            resolved[name] = _resolve_criterion(criterion, params, params_json)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"Check {name!r}: {exc}") from exc
    return resolved


def _suite_run(
    suite: type,
    declaration: _SuiteDeclaration,
    evaluators: dict[str, Evaluator[Any]],
) -> Callable[..., Awaitable[EvalSuiteResult]]:
    async def run(self: object, request: EvalSuiteInput) -> EvalSuiteResult:
        source = request.source
        workflow.upsert_memo({EVAL_SOURCE_MEMO: source.model_dump(mode="json")})
        trial_uuid = request.trial_uuid or str(workflow.uuid4())
        try:
            params = _fill_params_trial_uuid(
                _decode_params(declaration.params, request.params), trial_uuid
            )
            applied_params = params.model_dump(mode="json")
        except ValueError as exc:
            raise ApplicationError(str(exc), type="InvalidEvalParams", non_retryable=True) from exc
        try:
            effective_rules = _resolve_suite_checks(declaration, params)
        except ValueError as exc:
            raise ApplicationError(str(exc), type="InvalidEvalCriterion", non_retryable=True) from exc
        trajectory = await workflow.execute_activity_method(
            TrajectoryActivities.capture_trajectory,
            source,
            start_to_close_timeout=timedelta(minutes=2),
            retry_policy=_RETRY,
        )
        outcomes = await asyncio.gather(
            *(
                _run_evaluator(evaluator, trajectory.events, trajectory.turn_id, trial_uuid)
                for evaluator in evaluators.values()
            )
        )
        checks: dict[str, CheckResult] = {}
        observations: dict[str, EvaluatorResult[JsonValue]] = {}
        for name, outcome in zip(evaluators, outcomes, strict=True):
            if name in effective_rules:
                checks[name] = _run_check(*effective_rules[name], outcome)
            else:
                observations[name] = _serialize_result(outcome)
        verdict = _determine_suite_verdict(tuple(checks.values()))
        workflow.upsert_memo({EVAL_VERDICT_MEMO: verdict})
        turn_tree = AgentEvents(trajectory.events)._for_turn_tree(trajectory.turn_id)
        return EvalSuiteResult(
            source=source,
            checks=checks,
            observations=observations,
            verdict=verdict,
            params=applied_params,
            usage=model_tokens(turn_tree.all),
        )

    run.__qualname__ = f"{suite.__qualname__}.run"
    run.__module__ = suite.__module__
    run.__annotations__ = {
        "request": EvalSuiteInput,
        "return": EvalSuiteResult,
    }
    return workflow.run(run)


def _determine_suite_verdict(checks: Sequence[CheckResult]) -> _SuiteVerdict:
    if any(check.outcome is CheckOutcome.FAIL for check in checks):
        return "fail"
    if any(check.outcome is CheckOutcome.ERROR for check in checks):
        return "incomplete"
    if any(check.outcome is CheckOutcome.PASS for check in checks):
        return "pass"
    return "unscored"


async def _run_evaluator(
    evaluator: Evaluator[Any], events: list[AgentEvent], turn_id: str, trial_uuid: str
) -> EvaluatorResult[Any]:
    try:
        if getattr(evaluator, "activity", None) is None:
            # Nested payloads are mutable even when their event models are frozen.
            events = [event.model_copy(deep=True) for event in events]
        return await evaluator(
            EvaluatorInput(turn_id=turn_id, events=AgentEvents(events), trial_uuid=trial_uuid)
        )
    except Exception as exc:
        if is_cancelled_exception(exc):
            raise
        cause = exc.cause if isinstance(exc, ActivityError) and exc.cause else exc
        return _execution_error(cause)


def _run_check(
    passes: Callable[[Any], object], criterion: Criterion, result: EvaluatorResult[Any]
) -> CheckResult:
    error = None
    if result.status == "skipped":
        outcome = CheckOutcome.SKIPPED
    elif result.status == "error":
        outcome = CheckOutcome.ERROR
    else:
        try:
            passed = passes(result.value)
            if not isinstance(passed, bool):
                raise TypeError("A check's passes callable must return a bool")
            outcome = CheckOutcome.PASS if passed else CheckOutcome.FAIL
        except Exception as exc:
            if is_cancelled_exception(exc):
                raise
            outcome = CheckOutcome.ERROR
            error = _error_message(exc)

    serialized = _serialize_result(result)
    if serialized.status == "error":
        outcome = CheckOutcome.ERROR
    return CheckResult(
        outcome=outcome,
        result=serialized,
        criterion=criterion,
        error=error,
    )


def _serialize_result(result: EvaluatorResult[Any]) -> EvaluatorResult[JsonValue]:
    try:
        return EvaluatorResult[JsonValue].model_validate(
            result.model_dump(mode="json", warnings="error")
        )
    except ValueError as exc:
        return _execution_error(exc)


def _execution_error(exc: BaseException) -> EvaluatorResult[JsonValue]:
    return EvaluatorResult[JsonValue](
        status="error", error_kind="execution", reasoning=_error_message(exc)
    )


def _error_message(exc: BaseException) -> str:
    error_type = type(exc).__name__
    if isinstance(exc, ApplicationError):
        error_type = exc.type or error_type
        message = exc.message.strip()
    else:
        message = str(exc).strip()
    return f"{error_type}: {message}" if message else error_type
