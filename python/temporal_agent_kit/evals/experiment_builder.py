"""Build an experiment from Python suite classes and typed parameters."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Generic, Self, overload

from pydantic import JsonValue, ValidationError
from typing_extensions import TypeVar

from temporal_agent_kit.evals.agent_experiment import AgentExperimentInput, AgentVariant, ExperimentTask
from temporal_agent_kit.evals.eval_workflow import (
    EvalSuite,
    EvalSuiteParams,
    NoParams,
    _decode_params,
    _encode_params,
    _resolve_suite_checks,
    _suite_spec,
)

_D = TypeVar("_D", bound=EvalSuiteParams, default=NoParams)
_P = TypeVar("_P", bound=EvalSuiteParams)


@dataclass(frozen=True)
class _Task:
    data: ExperimentTask
    suite: type[EvalSuite[Any]] | None
    params: EvalSuiteParams | None


class ExperimentBuilder(Generic[_D]):
    """Build a wire request after validating tasks against their selected suites."""

    def __init__(
        self,
        *,
        agent: str,
        agent_task_queue: str,
        default_eval_suite: type[EvalSuite[_D]] | None = None,
        repetitions: int = 1,
        max_concurrency: int = 4,
        trial_timeout_seconds: int = 300,
        stream_model_deltas: bool = False,
    ) -> None:
        self._agent = agent
        self._agent_task_queue = agent_task_queue
        self._default_suite = default_eval_suite
        self._repetitions = repetitions
        self._max_concurrency = max_concurrency
        self._trial_timeout_seconds = trial_timeout_seconds
        self._stream_model_deltas = stream_model_deltas
        self._variants: list[AgentVariant] = []
        self._tasks: list[_Task] = []

    def variant(self, variant: AgentVariant) -> Self:
        self._variants.append(variant)
        return self

    @overload
    def task(
        self, id: str, *, handler: str, payload: dict[str, JsonValue], eval_params: _D | None = None
    ) -> Self: ...

    @overload
    def task(
        self,
        id: str,
        *,
        handler: str,
        payload: dict[str, JsonValue],
        eval_suite: type[EvalSuite[_P]],
        eval_params: _P | None = None,
    ) -> Self: ...

    def task(
        self,
        id: str,
        *,
        handler: str,
        payload: dict[str, JsonValue],
        eval_suite: type[EvalSuite[Any]] | None = None,
        eval_params: EvalSuiteParams | None = None,
    ) -> Self:
        suite_name = _suite_spec(eval_suite)[0] if eval_suite is not None else None
        self._tasks.append(
            _Task(
                ExperimentTask(id=id, handler=handler, payload=payload, eval_suite=suite_name),
                eval_suite,
                eval_params,
            )
        )
        return self

    def build(self) -> AgentExperimentInput:
        default = self._default_suite
        default_name = _suite_spec(default)[0] if default is not None else None
        request = AgentExperimentInput(
            agent=self._agent,
            agent_task_queue=self._agent_task_queue,
            default_eval_suite=default_name,
            tasks=[task.data.model_copy() for task in self._tasks],
            variants=list(self._variants),
            repetitions=self._repetitions,
            max_concurrency=self._max_concurrency,
            trial_timeout_seconds=self._trial_timeout_seconds,
            stream_model_deltas=self._stream_model_deltas,
        )
        for task, wire_task in zip(self._tasks, request.tasks, strict=True):
            suite = task.suite or default
            assert suite is not None
            name, declaration = _suite_spec(suite)
            params_type = declaration.params
            params = task.params
            if params is not None and not isinstance(params, params_type):
                raise TypeError(
                    f"Task {wire_task.id!r} uses {name}, which requires {params_type.__name__}"
                )
            data = _encode_params(params) if params is not None else None
            try:
                validated_params = _decode_params(params_type, data)
            except ValidationError as exc:
                raise ValueError(f"Invalid eval params for task {wire_task.id!r}: {exc}") from exc
            try:
                _resolve_suite_checks(declaration, validated_params)
            except ValueError as exc:
                raise ValueError(f"Task {wire_task.id!r}: {exc}") from exc
            wire_task.eval_params = data
        return request
