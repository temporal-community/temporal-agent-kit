"""Build an experiment from Python suite classes and typed parameters."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Generic, Self, overload

from pydantic import JsonValue, ValidationError
from typing_extensions import TypeVar

from temporal_agent_kit.agent_protocol import AgentMessage
from temporal_agent_kit.evals.agent_experiment import (
    AgentExperimentInput,
    AgentVariant,
    ExperimentDataset,
    ExperimentTask,
)
from temporal_agent_kit.evals.eval_workflow import EvalSuite, _resolve_suite_checks, _suite_spec
from temporal_agent_kit.evals.suite_params import (
    EvalSuiteParams,
    NoParams,
    _decode_params,
    _encode_params,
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
        default_eval_task_queue: str | None = None,
        dataset_id: str | None = None,
        repetitions: int = 1,
        max_concurrency: int = 4,
        trial_timeout_seconds: int = 300,
        stream_model_deltas: bool = False,
    ) -> None:
        self._agent = agent
        self._agent_task_queue = agent_task_queue
        self._default_suite = default_eval_suite
        self._default_task_queue = default_eval_task_queue
        self._suite_task_queues: dict[type[EvalSuite[Any]], str] = {}
        self._dataset_id = dataset_id
        self._repetitions = repetitions
        self._max_concurrency = max_concurrency
        self._trial_timeout_seconds = trial_timeout_seconds
        self._stream_model_deltas = stream_model_deltas
        self._variants: list[AgentVariant] = []
        self._tasks: list[_Task] = []

    def eval_suite(self, suite: type[EvalSuite[Any]], *, task_queue: str) -> Self:
        """Run ``suite`` on ``task_queue``, the queue its worker polls. A suite not given here
        runs on the experiment's own task queue; the default suite takes
        ``default_eval_task_queue`` instead."""
        if suite is self._default_suite:
            raise ValueError(
                f"{suite.__qualname__} is the default suite: set default_eval_task_queue instead"
            )
        _suite_spec(suite)
        self._suite_task_queues[suite] = task_queue
        return self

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
        self._tasks.append(
            _Task(
                ExperimentTask(id=id, message=AgentMessage(type=handler, payload=payload)),
                eval_suite,
                eval_params,
            )
        )
        return self

    def build(self) -> AgentExperimentInput:
        default = self._default_suite
        default_spec = _suite_spec(default) if default is not None else None
        suites_by_name: dict[str, type[EvalSuite[Any]]] = {}
        tasks: list[ExperimentTask] = []
        for task in self._tasks:
            suite = task.suite or default
            if suite is None:
                # The matrix validator reports all tasks missing a suite together.
                tasks.append(task.data.model_copy())
                continue
            name, declaration = (
                default_spec if suite is default and default_spec is not None else _suite_spec(suite)
            )
            registered = suites_by_name.setdefault(name, suite)
            if registered is not suite:
                raise ValueError(
                    f"Task {task.data.id!r}: Workflow Type {name!r} is used by both "
                    f"{registered.__module__}.{registered.__qualname__} and "
                    f"{suite.__module__}.{suite.__qualname__}"
                )
            params_type = declaration.params
            params = task.params
            if params is not None and not isinstance(params, params_type):
                raise TypeError(
                    f"Task {task.data.id!r} uses {name}, which requires {params_type.__name__}"
                )
            data = _encode_params(params) if params is not None else None
            try:
                validated_params = _decode_params(params_type, data)
            except ValidationError as exc:
                raise ValueError(f"Invalid eval params for task {task.data.id!r}: {exc}") from exc
            try:
                _resolve_suite_checks(declaration, validated_params)
            except ValueError as exc:
                raise ValueError(f"Task {task.data.id!r}: {exc}") from exc
            tasks.append(
                task.data.model_copy(
                    update={
                        "eval_suite": name if task.suite is not None else None,
                        "eval_params": data,
                    }
                )
            )
        eval_task_queues = {}
        for suite, task_queue in self._suite_task_queues.items():
            name = _suite_spec(suite)[0]
            if suites_by_name.get(name) is not suite:
                raise ValueError(f"{suite.__qualname__} has a task queue but no task uses it")
            eval_task_queues[name] = task_queue
        dataset = (
            ExperimentDataset(id=self._dataset_id, tasks=tasks)
            if self._dataset_id is not None
            else None
        )
        return AgentExperimentInput(
            agent=self._agent,
            agent_task_queue=self._agent_task_queue,
            default_eval_suite=default_spec[0] if default_spec is not None else None,
            default_eval_task_queue=self._default_task_queue,
            eval_task_queues=eval_task_queues,
            tasks=tasks if dataset is None else None,
            dataset=dataset,
            variants=list(self._variants),
            repetitions=self._repetitions,
            max_concurrency=self._max_concurrency,
            trial_timeout_seconds=self._trial_timeout_seconds,
            stream_model_deltas=self._stream_model_deltas,
        )
