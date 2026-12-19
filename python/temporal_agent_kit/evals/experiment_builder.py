"""Build an experiment from Python suite classes and typed parameters."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import Any, Generic, Self, overload

from pydantic import BaseModel, JsonValue, ValidationError
from temporalio import workflow
from typing_extensions import TypeVar

from temporal_agent_kit.agent_protocol import MessageContext, TextMessage
from temporal_agent_kit.agent_workflow import agent_handlers
from temporal_agent_kit.evals.agent_experiment import AgentExperimentInput, AgentVariant, ExperimentTask
from temporal_agent_kit.evals.datasets import DatasetInput, DatasetRef
from temporal_agent_kit.evals.eval_workflow import EvalSuite, _resolve_suite_checks, _suite_spec
from temporal_agent_kit.evals.suite_params import (
    EvalSuiteParams,
    NoParams,
    _decode_params,
    _encode_params,
)

_D = TypeVar("_D", bound=EvalSuiteParams, default=NoParams)
_P = TypeVar("_P", bound=EvalSuiteParams)
_A = TypeVar("_A")
_M = TypeVar("_M", bound=BaseModel)
_Handler = Callable[[_A, _M], Awaitable[Any]] | Callable[[_A, _M, MessageContext], Awaitable[Any]]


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
        self._repetitions = repetitions
        self._max_concurrency = max_concurrency
        self._trial_timeout_seconds = trial_timeout_seconds
        self._stream_model_deltas = stream_model_deltas
        self._variants: list[AgentVariant] = []
        self._tasks: list[_Task] = []

    @staticmethod
    @overload
    def from_dataset(
        dataset: DatasetRef,
        *,
        agent: type[_A],
        agent_task_queue: str,
        handler: _Handler[_A, TextMessage],
        repetitions: int = 1,
        max_concurrency: int = 4,
        trial_timeout_seconds: int = 300,
        stream_model_deltas: bool = False,
    ) -> DatasetExperimentBuilder: ...

    @staticmethod
    @overload
    def from_dataset(
        dataset: DatasetRef,
        *,
        agent: type[_A],
        agent_task_queue: str,
        handler: _Handler[_A, _M],
        instruction_field: str | None = None,
        payload_defaults: Mapping[str, JsonValue] | None = None,
        repetitions: int = 1,
        max_concurrency: int = 4,
        trial_timeout_seconds: int = 300,
        stream_model_deltas: bool = False,
    ) -> DatasetExperimentBuilder: ...

    @staticmethod
    def from_dataset(
        dataset: DatasetRef,
        *,
        agent: type[_A],
        agent_task_queue: str,
        handler: _Handler[_A, Any],
        instruction_field: str | None = None,
        payload_defaults: Mapping[str, JsonValue] | None = None,
        repetitions: int = 1,
        max_concurrency: int = 4,
        trial_timeout_seconds: int = 300,
        stream_model_deltas: bool = False,
    ) -> DatasetExperimentBuilder:
        """Prepare to run every task in a worker-loaded dataset."""
        return DatasetExperimentBuilder(
            dataset=dataset,
            agent=agent,
            agent_task_queue=agent_task_queue,
            handler=handler,
            instruction_field=instruction_field,
            payload_defaults=dict(payload_defaults or {}),
            repetitions=repetitions,
            max_concurrency=max_concurrency,
            trial_timeout_seconds=trial_timeout_seconds,
            stream_model_deltas=stream_model_deltas,
        )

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
                ExperimentTask(id=id, handler=handler, payload=payload),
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
        return AgentExperimentInput(
            agent=self._agent,
            agent_task_queue=self._agent_task_queue,
            default_eval_suite=default_spec[0] if default_spec is not None else None,
            default_eval_task_queue=self._default_task_queue,
            eval_task_queues=eval_task_queues,
            tasks=tasks,
            variants=list(self._variants),
            repetitions=self._repetitions,
            max_concurrency=self._max_concurrency,
            trial_timeout_seconds=self._trial_timeout_seconds,
            stream_model_deltas=self._stream_model_deltas,
        )


class DatasetExperimentBuilder:
    """Build a dataset request without loading any tasks in the caller."""

    def __init__(
        self,
        *,
        dataset: DatasetRef,
        agent: type,
        agent_task_queue: str,
        handler: Callable[..., Awaitable[Any]],
        instruction_field: str | None,
        payload_defaults: dict[str, JsonValue],
        repetitions: int,
        max_concurrency: int,
        trial_timeout_seconds: int,
        stream_model_deltas: bool,
    ) -> None:
        self._ref = dataset
        self._agent = agent
        self._handler = handler
        self._instruction_field = instruction_field
        self._payload_defaults = payload_defaults
        self._agent_task_queue = agent_task_queue
        self._repetitions = repetitions
        self._max_concurrency = max_concurrency
        self._trial_timeout_seconds = trial_timeout_seconds
        self._stream_model_deltas = stream_model_deltas
        self._variants: list[AgentVariant] = []

    def variant(self, variant: AgentVariant) -> Self:
        self._variants.append(variant)
        return self

    def build(self) -> AgentExperimentInput:
        definition = workflow._Definition.from_class(self._agent)
        if definition is None or definition.name is None:
            raise TypeError(f"{self._agent.__qualname__} is not an agent workflow class")
        name = self._handler.__name__
        handler = agent_handlers(self._agent).get(name)
        if handler is None or handler.method is not self._handler:
            raise TypeError(f"{name!r} is not an accepted handler on {self._agent.__qualname__}")

        model = handler.input_type
        field = self._instruction_field
        if field is None:
            candidates = [
                name
                for name, info in model.model_fields.items()
                if info.is_required() and info.annotation is str
            ]
            if len(candidates) != 1:
                raise ValueError(
                    f"{model.__qualname__} needs instruction_field because it does not "
                    "have exactly one required str field"
                )
            field = candidates[0]
        if field not in model.model_fields or model.model_fields[field].annotation is not str:
            raise ValueError(f"instruction_field {field!r} must name a str field on {model.__qualname__}")

        return AgentExperimentInput(
            agent=definition.name,
            agent_task_queue=self._agent_task_queue,
            dataset=DatasetInput(
                ref=self._ref,
                handler=name,
                instruction_field=field,
                payload_defaults=self._payload_defaults,
                payload_schema=model.model_json_schema(),
            ),
            variants=list(self._variants),
            repetitions=self._repetitions,
            max_concurrency=self._max_concurrency,
            trial_timeout_seconds=self._trial_timeout_seconds,
            stream_model_deltas=self._stream_model_deltas,
        )
