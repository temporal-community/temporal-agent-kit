"""Run a matrix of fresh, single-turn agent sessions and score each completed turn.

The events the experiment publishes are in ``agent_experiment_events``."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from datetime import timedelta
from itertools import product
from typing import Any, Self, cast

from pydantic import BaseModel, ConfigDict, Field, JsonValue, ValidationError, model_validator
from temporalio import workflow
from temporalio.common import RetryPolicy, WorkflowIDReusePolicy
from temporalio.contrib.workflow_streams import WorkflowStream, WorkflowTopicHandle
from temporalio.exceptions import ActivityError, FailureError, is_cancelled_exception

from temporal_agent_kit.agent_protocol import AGENT_KIT_MEMO_PREFIX, AgentConfig, AgentMessage
from temporal_agent_kit.evals.agent_experiment_events import (
    EXPERIMENT_EVENTS_TOPIC,
    ExperimentEnded,
    ExperimentEvent,
    ExperimentStarted,
    ExperimentStop,
    ExperimentStopping,
    ExperimentTrialResult,
    TrialAgentEnded,
    TrialAgentStarted,
    TrialEnded,
    TrialEvalStarted,
    TrialAgentFailed,
    TrialEvalFailed,
    TrialNotRun,
    TrialOutcome,
    TrialRef,
    TrialScored,
    TrialStopped,
    WorkflowExecution,
)
from temporal_agent_kit.evals.datasets import (
    _LOAD_MANIFEST,
    _LOAD_TASK,
    _PREBUILD_IMAGES,
    ENVIRONMENT_PER_TASK_PLACEHOLDER,
    IMAGE_PER_TASK_PLACEHOLDER,
    _LoadedDatasetTask,
    _PrebuildImagesRequest,
    _DatasetTaskRequest,
    DatasetInput,
    DatasetSummary,
    Manifest,
    TaskEntry,
)
from temporal_agent_kit.evals.eval_workflow import (
    EvalSuiteInput,
    EvalSuiteResult,
    _error_message,
)
from temporal_agent_kit.evals.suite_params import _fill_trial_uuid
from temporal_agent_kit.evals.trajectory_activities import AgentTurn
from temporal_agent_kit.evals.trial_usage import TrialUsage, price_usage

__all__ = [
    "EXPERIMENT_MEMO",
    "EXPERIMENT_STOP_MEMO",
    "STOP_EXPERIMENT_UPDATE",
    "AgentExperiment",
    "AgentExperimentInput",
    "AgentExperimentResult",
    "AgentVariant",
    "ExperimentSummary",
    "ExperimentTask",
    "StopExperimentAck",
    "StopExperimentRequest",
]

EXPERIMENT_MEMO = f"{AGENT_KIT_MEMO_PREFIX}experiment"
"""The memo key under which every experiment records its ``ExperimentSummary`` as it starts, so a
visibility listing shows each experiment's agent, suite, and matrix size without reading its
history."""

EXPERIMENT_STOP_MEMO = f"{AGENT_KIT_MEMO_PREFIX}experiment_stop"
"""The memo key under which a stopped experiment records its ``ExperimentStop``, so a visibility
listing shows which experiments were stopped without reading their results."""

STOP_EXPERIMENT_UPDATE = "stop_experiment"
"""The Update that stops an experiment: see ``AgentExperiment.stop_experiment``."""

_CLOSE_GRACE_SECONDS = 5
_USAGE_RETRY = RetryPolicy(maximum_attempts=3)
_DATASET_LOAD_RETRY = RetryPolicy(maximum_attempts=1)


class AgentVariant(BaseModel):
    """An agent's complete initialization data for one variant."""

    id: str = Field(min_length=1)
    start_data: dict[str, JsonValue] | None = None


class ExperimentTask(BaseModel):
    """One input to a named agent handler."""

    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1)
    handler: str = Field(min_length=1)
    payload: dict[str, JsonValue]
    eval_suite: str | None = Field(default=None, min_length=1)
    eval_params: dict[str, JsonValue] | None = None


class AgentExperimentInput(BaseModel):
    """Run every task, variant, and repetition using one agent and a suite per trial."""

    model_config = ConfigDict(extra="forbid")

    agent: str = Field(min_length=1)
    agent_task_queue: str = Field(min_length=1)
    default_eval_suite: str | None = Field(default=None, min_length=1)
    default_eval_task_queue: str | None = Field(
        default=None,
        min_length=1,
        description="The task queue of the default suite's worker. The experiment's own task "
        "queue when unset.",
    )
    eval_task_queues: dict[str, str] = Field(
        default_factory=dict,
        description="Task queues of other suites' workers, by suite workflow type. A suite not "
        "listed runs on the experiment's own task queue.",
    )
    tasks: list[ExperimentTask] | None = Field(
        default=None, min_length=1, exclude_if=lambda value: value is None
    )
    dataset: DatasetInput | None = Field(default=None, exclude_if=lambda value: value is None)
    variants: list[AgentVariant] = Field(min_length=1)
    repetitions: int = Field(default=1, ge=1)
    max_concurrency: int = Field(default=4, ge=1)
    trial_timeout_seconds: int = Field(default=300, ge=1)
    stream_model_deltas: bool = Field(
        default=False,
        description="Whether trial agents stream model text deltas. Off by default: nobody "
        "watches a trial live, and the built-in evaluator helpers read the reply from "
        "message_handler_end. Turn it on for an evaluator that reads ReplyDelta events.",
    )

    @model_validator(mode="after")
    def validate_matrix(self) -> Self:
        if len({variant.id for variant in self.variants}) != len(self.variants):
            raise ValueError("experiment variant IDs must be unique")
        if (self.tasks is None) == (self.dataset is None):
            raise ValueError("provide either tasks or a dataset")
        if self.tasks is None:
            if (
                self.default_eval_suite is not None
                or self.default_eval_task_queue is not None
                or self.eval_task_queues
            ):
                raise ValueError("a dataset supplies its own eval suites")
            return self
        if len({task.id for task in self.tasks}) != len(self.tasks):
            raise ValueError("experiment task IDs must be unique")
        if self.default_eval_suite is None:
            missing = [task.id for task in self.tasks if task.eval_suite is None]
            if missing:
                raise ValueError(f"tasks missing an eval suite: {', '.join(missing)}")
            if self.default_eval_task_queue is not None:
                raise ValueError("default_eval_task_queue requires a default_eval_suite")
        used = {task.eval_suite for task in self.tasks if task.eval_suite is not None}
        unused = sorted(set(self.eval_task_queues) - used)
        if unused:
            raise ValueError(f"eval_task_queues names suites no task uses: {', '.join(unused)}")
        if any(not queue for queue in self.eval_task_queues.values()):
            raise ValueError("eval_task_queues requires non-empty task queues")
        return self

    def eval_task_queue(self, task: ExperimentTask) -> str | None:
        """The task queue of the suite that scores ``task``: ``None`` for the experiment's own."""
        if task.eval_suite is not None and task.eval_suite in self.eval_task_queues:
            return self.eval_task_queues[task.eval_suite]
        if task.eval_suite is None or task.eval_suite == self.default_eval_suite:
            return self.default_eval_task_queue
        return None


class ExperimentSummary(BaseModel):
    """An experiment's agent, shared eval suite if set, and matrix dimensions."""

    agent: str
    eval_suite: str | None
    tasks: int
    variants: int
    repetitions: int
    dataset: DatasetSummary | None = Field(default=None, exclude_if=lambda value: value is None)

    @classmethod
    def of(
        cls, request: AgentExperimentInput, manifest: Manifest | None = None
    ) -> ExperimentSummary:
        tasks = request.tasks or []
        suites = {task.eval_suite or request.default_eval_suite for task in tasks}
        dataset = None
        if request.dataset is not None and manifest is not None:
            dataset = DatasetSummary(
                ref=request.dataset.ref,
                name=manifest.name,
                version=manifest.version,
                digest=manifest.digest,
            )
        return cls(
            agent=request.agent,
            eval_suite=next(iter(suites)) if len(suites) == 1 else None,
            tasks=len(manifest.tasks) if manifest is not None else len(tasks),
            dataset=dataset,
            variants=len(request.variants),
            repetitions=request.repetitions,
        )


class AgentExperimentResult(BaseModel):
    """Every trial in the matrix, in task, variant, then one-based repetition order."""

    experiment_id: str
    experiment_run_id: str
    trials: list[ExperimentTrialResult]
    dataset: DatasetSummary | None = Field(default=None, exclude_if=lambda value: value is None)
    # ``None`` when the experiment ran every trial.
    stop: ExperimentStop | None = None


class StopExperimentRequest(BaseModel):
    """Stop an experiment: no further trial starts, and the trials in flight are cancelled."""

    # Why, such as "every trial is failing". Recorded with the stop.
    reason: str | None = None


class StopExperimentAck(BaseModel):
    """What a stop found. Counts are taken as the stop is handled."""

    # An earlier stop was already recorded; this one changed nothing.
    already_stopping: bool
    in_flight: int
    not_started: int


@dataclass
class _Trial:
    ref: TrialRef
    task: ExperimentTask | TaskEntry
    variant: AgentVariant
    outcome: TrialOutcome = field(default_factory=TrialNotRun)
    started: bool = False
    done: bool = False
    # Set once the suite has scored the trial: a stop leaves it to price its usage.
    scored: bool = False
    # Set by a stop while the trial's agent or eval suite runs, or is starting.
    stopped: bool = False
    # Work the trial can cancel while it is loading a task or waiting on a child.
    pending: asyncio.Future[Any] | None = None


@workflow.defn(failure_exception_types=[ValidationError])
class AgentExperiment:
    """Coordinate a matrix, using eval suites registered on this worker's task queue.

    Publishes its progress as ``ExperimentEvent``s on ``EXPERIMENT_EVENTS_TOPIC``, and stops on
    the ``stop_experiment`` Update. Trials start repetition first, then task, then variant, so
    the trials finished at any point cover the tasks evenly and the variants advance together."""

    @workflow.init
    def __init__(self, request: AgentExperimentInput) -> None:
        self._events: WorkflowTopicHandle[ExperimentEvent] = WorkflowStream().topic(
            EXPERIMENT_EVENTS_TOPIC, type=ExperimentEvent
        )
        self._manifest_pending = request.dataset is not None
        self._prebuild: asyncio.Future[dict[str, str]] | None = None
        self._trials = self._matrix(request, request.tasks or [])
        self._stop: ExperimentStop | None = None

    @staticmethod
    def _matrix(
        request: AgentExperimentInput, tasks: list[ExperimentTask] | list[TaskEntry]
    ) -> list[_Trial]:
        matrix = product(tasks, request.variants, range(1, request.repetitions + 1))
        return [
            _Trial(
                ref=TrialRef(
                    index=index,
                    task_id=task.id,
                    variant_id=variant.id,
                    repetition=repetition,
                    trial_uuid=str(workflow.uuid4()),
                ),
                task=task,
                variant=variant,
            )
            for index, (task, variant, repetition) in enumerate(matrix, start=1)
        ]

    @workflow.run
    async def run(self, request: AgentExperimentInput) -> AgentExperimentResult:
        manifest = None
        if request.dataset is not None:
            manifest = await workflow.execute_activity(
                _LOAD_MANIFEST,
                request.dataset,
                result_type=Manifest,
                schedule_to_close_timeout=timedelta(seconds=request.trial_timeout_seconds),
                retry_policy=_DATASET_LOAD_RETRY,
            )
            self._trials = self._matrix(request, manifest.tasks)
            self._manifest_pending = False
        summary = ExperimentSummary.of(request, manifest)
        workflow.upsert_memo({EXPERIMENT_MEMO: summary.model_dump(mode="json")})
        self._publish(
            ExperimentStarted(trials=len(self._trials), max_concurrency=request.max_concurrency)
        )
        if manifest is not None and self._stop is not None:
            self._publish(
                ExperimentStopping(stop=self._stop, in_flight=0, not_started=len(self._trials))
            )
        images: dict[str, str] = {}
        if self._stop is None and manifest is not None and request.dataset is not None:
            self._prebuild = workflow.start_activity(
                _PREBUILD_IMAGES,
                _PrebuildImagesRequest(request.dataset.ref, manifest),
                result_type=dict[str, str],
                schedule_to_close_timeout=timedelta(seconds=request.trial_timeout_seconds),
                retry_policy=_DATASET_LOAD_RETRY,
            )
            try:
                images = await self._prebuild
            except (ActivityError, asyncio.CancelledError) as exc:
                if self._stop is None or not (
                    isinstance(exc, asyncio.CancelledError) or is_cancelled_exception(exc)
                ):
                    raise
            finally:
                self._prebuild = None
        slots = asyncio.Semaphore(request.max_concurrency)
        info = workflow.info()

        async def run_trial(trial: _Trial) -> None:
            # The semaphore admits waiters in the order they arrived, which is launch order.
            async with slots:
                if self._stop is None:
                    trial_id = f"agent-experiment/{info.run_id}/{trial.ref.index}"
                    await self._run_trial(
                        request,
                        trial_id,
                        trial,
                        manifest.default_eval_suite if manifest else None,
                        images.get(trial.ref.task_id),
                    )

        # Within a repetition, matrix order is task then variant.
        launch_order = sorted(self._trials, key=lambda trial: (trial.ref.repetition, trial.ref.index))
        await asyncio.gather(*(run_trial(trial) for trial in launch_order))
        self._publish(ExperimentEnded(outcome="completed" if self._stop is None else "stopped"))
        return AgentExperimentResult(
            experiment_id=info.workflow_id,
            experiment_run_id=info.run_id,
            trials=[
                ExperimentTrialResult(trial=trial.ref, outcome=trial.outcome)
                for trial in self._trials
            ],
            stop=self._stop,
            dataset=summary.dataset,
        )

    @workflow.update(name=STOP_EXPERIMENT_UPDATE)
    def stop_experiment(self, request: StopExperimentRequest) -> StopExperimentAck:
        """Start no further trial and cancel the agent or eval suite of every trial in flight.

        A trial already pricing its usage is left to finish. The experiment then returns a
        result listing every trial, with ``stop`` set. The first stop's reason is the one
        recorded; a stop once every trial has ended records nothing."""
        in_flight = [trial for trial in self._trials if trial.started and not trial.done]
        not_started = sum(not trial.started for trial in self._trials)
        if self._stop is not None or not (self._manifest_pending or in_flight or not_started):
            return StopExperimentAck(
                already_stopping=self._stop is not None,
                in_flight=len(in_flight),
                not_started=not_started,
            )
        self._stop = ExperimentStop(reason=request.reason, requested_at=workflow.now())
        workflow.upsert_memo({EXPERIMENT_STOP_MEMO: self._stop.model_dump(mode="json")})
        if not self._manifest_pending:
            self._publish(
                ExperimentStopping(
                    stop=self._stop, in_flight=len(in_flight), not_started=not_started
                )
            )
        if self._prebuild is not None:
            self._prebuild.cancel()
        for trial in in_flight:
            if not trial.scored:
                trial.stopped = True
                if trial.pending is not None:
                    trial.pending.cancel()
        return StopExperimentAck(
            already_stopping=False, in_flight=len(in_flight), not_started=not_started
        )

    def _publish(
        self,
        event: ExperimentStarted
        | TrialAgentStarted
        | TrialAgentEnded
        | TrialEvalStarted
        | TrialEnded
        | ExperimentStopping
        | ExperimentEnded,
    ) -> None:
        self._events.publish(ExperimentEvent(timestamp=workflow.now(), event=event))

    async def _wait_on(
        self, trial: _Trial, pending: asyncio.Future[Any], *, shield: bool
    ) -> Any:
        """Wait on trial work, cancelling it if Stop was accepted while it was starting."""
        trial.pending = pending
        if trial.stopped:
            pending.cancel()
        try:
            return await (asyncio.shield(pending) if shield else pending)
        finally:
            trial.pending = None

    async def _run_trial(
        self,
        request: AgentExperimentInput,
        trial_id: str,
        trial: _Trial,
        default_dataset_suite: str | None,
        image: str | None,
    ) -> None:
        trial.started = True
        timeout = timedelta(seconds=request.trial_timeout_seconds)
        handle: workflow.ChildWorkflowHandle[Any, Any] | None = None
        # How far the trial got: its agent once started, the same once its turn completed, its
        # suite once started, and the suite's result.
        agent: WorkflowExecution | None = None
        completed_agent: WorkflowExecution | None = None
        evaluation: WorkflowExecution | None = None
        scored: tuple[WorkflowExecution, WorkflowExecution, EvalSuiteResult] | None = None
        deadline = asyncio.timeout(request.trial_timeout_seconds)
        try:
            async with deadline:
                task = trial.task
                start_data = trial.variant.start_data
                if isinstance(task, TaskEntry):
                    assert request.dataset is not None
                    load = workflow.start_activity(
                        _LOAD_TASK,
                        _DatasetTaskRequest(request.dataset, task, default_dataset_suite),
                        result_type=_LoadedDatasetTask,
                        start_to_close_timeout=timeout,
                        retry_policy=_DATASET_LOAD_RETRY,
                    )
                    loaded: _LoadedDatasetTask = await self._wait_on(trial, load, shield=False)
                    task = ExperimentTask(
                        id=task.id,
                        handler=request.dataset.handler,
                        payload=loaded.payload,
                        eval_suite=loaded.eval_suite,
                        eval_params=loaded.eval_params,
                    )
                    if start_data is not None:
                        replacements: dict[str, JsonValue] = {
                            IMAGE_PER_TASK_PLACEHOLDER: image,
                            ENVIRONMENT_PER_TASK_PLACEHOLDER: loaded.environment,
                        }
                        start_data = {
                            key: _replace_task_values(value, replacements)
                            for key, value in start_data.items()
                        }
                args: list[Any] = [
                    AgentConfig(
                        close_after_idle=timedelta(milliseconds=100),
                        stream_model_deltas=request.stream_model_deltas,
                        initial_message=AgentMessage(
                            type=task.handler, payload=task.payload
                        ),
                    )
                ]
                if start_data is not None:
                    args.append(_fill_trial_uuid(start_data, trial.ref.trial_uuid))
                handle = await workflow.start_child_workflow(
                    request.agent,
                    args=args,
                    id=f"{trial_id}/agent",
                    task_queue=request.agent_task_queue,
                    id_reuse_policy=WorkflowIDReusePolicy.REJECT_DUPLICATE,
                    execution_timeout=timeout + timedelta(seconds=_CLOSE_GRACE_SECONDS),
                    cancellation_type=workflow.ChildWorkflowCancellationType.WAIT_CANCELLATION_COMPLETED,
                )
                agent = WorkflowExecution(
                    workflow_id=handle.id, run_id=cast(str, handle.first_execution_run_id)
                )
                self._publish(TrialAgentStarted(trial=trial.ref, agent_execution=agent))
                # Shielded so that the trial's deadline closes the agent rather than cancelling
                # it; a stop cancels the handle itself.
                await self._wait_on(trial, handle, shield=True)
                completed_agent = agent
                self._publish(TrialAgentEnded(trial=trial.ref, error=None))
                source = AgentTurn(workflow_id=agent.workflow_id, run_id=agent.run_id, turn_number=1)
                suite = await workflow.start_child_workflow(
                    cast(str, task.eval_suite or request.default_eval_suite),
                    EvalSuiteInput(
                        source=source,
                        params=task.eval_params,
                        trial_uuid=trial.ref.trial_uuid,
                    ),
                    id=f"{trial_id}/eval",
                    task_queue=request.eval_task_queue(task),
                    result_type=EvalSuiteResult,
                    id_reuse_policy=WorkflowIDReusePolicy.REJECT_DUPLICATE,
                    execution_timeout=timeout,
                    cancellation_type=workflow.ChildWorkflowCancellationType.WAIT_CANCELLATION_COMPLETED,
                )
                evaluation = WorkflowExecution(
                    workflow_id=suite.id, run_id=cast(str, suite.first_execution_run_id)
                )
                self._publish(TrialEvalStarted(trial=trial.ref, eval_execution=evaluation))
                result: EvalSuiteResult = await self._wait_on(trial, suite, shield=False)
                scored = (agent, evaluation, result)
                trial.scored = True
                # TODO: record evaluator usage too; only the agent tree's model calls are counted.
                usage, usage_error = await _price_usage(result)
                trial.outcome = TrialScored(
                    agent=agent,
                    eval=evaluation,
                    result=result,
                    usage=usage,
                    usage_error=usage_error,
                )
        except asyncio.CancelledError:
            if not trial.stopped:
                raise
            if agent is None:
                return
            trial.outcome = TrialStopped(agent=agent, eval=evaluation)
        except (FailureError, TimeoutError) as exc:
            if trial.stopped and is_cancelled_exception(exc):
                if agent is None:
                    return
                trial.outcome = TrialStopped(agent=agent, eval=evaluation)
            else:
                error = _failure_message(request, exc, deadline_expired=deadline.expired())
                if scored is not None:
                    scored_agent, scored_eval, result = scored
                    trial.outcome = TrialScored(
                        agent=scored_agent,
                        eval=scored_eval,
                        result=result,
                        usage=None,
                        usage_error=error,
                    )
                elif completed_agent is not None:
                    trial.outcome = TrialEvalFailed(
                        agent=completed_agent, eval=evaluation, error=error
                    )
                else:
                    trial.outcome = TrialAgentFailed(agent=agent, error=error)
                    if agent is not None:
                        self._publish(TrialAgentEnded(trial=trial.ref, error=error))
        finally:
            trial.done = True
            if handle is not None and not handle.done():
                await _close_agent(handle)
        # TODO: automatic stop rules, such as "stop once more than 90% of the first 50 trials
        # fail" or "stop past $20", would be checked here, against each trial as it ends, and
        # stop the experiment through the same path as stop_experiment. See
        # docs/design/experiment-progress-stream.md.
        self._publish(TrialEnded(trial=trial.ref, outcome=trial.outcome))


def _replace_task_values(
    value: JsonValue, replacements: dict[str, JsonValue]
) -> JsonValue:
    if isinstance(value, str):
        return replacements.get(value, value)
    if isinstance(value, list):
        return [_replace_task_values(item, replacements) for item in value]
    if isinstance(value, dict):
        return {key: _replace_task_values(item, replacements) for key, item in value.items()}
    return value


def _failure_message(
    request: AgentExperimentInput,
    exc: FailureError | TimeoutError,
    *,
    deadline_expired: bool,
) -> str:
    if deadline_expired or isinstance(exc, TimeoutError):
        return f"Trial exceeded its {request.trial_timeout_seconds}s timeout"
    cause = exc.cause
    return _error_message(cause) if cause is not None else exc.message


async def _price_usage(evaluation: EvalSuiteResult) -> tuple[TrialUsage | None, str | None]:
    """Price the token usage the suite reported: the usage, or why there is none. A failure to
    price does not fail the trial; a cancellation at the trial's deadline propagates."""
    if evaluation.usage is None:
        return None, "The eval suite reported no usage"
    try:
        usage = await workflow.execute_activity(
            price_usage,
            evaluation.usage,
            start_to_close_timeout=timedelta(minutes=2),
            retry_policy=_USAGE_RETRY,
        )
    except ActivityError as exc:
        if is_cancelled_exception(exc):
            raise
        cause = exc.cause
        return None, _error_message(cause) if cause is not None else exc.message
    return usage, None


async def _close_agent(handle: workflow.ChildWorkflowHandle[Any, Any]) -> None:
    try:
        async with asyncio.timeout(_CLOSE_GRACE_SECONDS):
            if not handle.done():
                await handle.signal("close")
            await asyncio.shield(handle)
    except (FailureError, TimeoutError) as exc:
        # A failed or already-closed agent needs no cleanup. The execution timeout
        # and the coordinator's parent-close policy bound a slow teardown.
        workflow.logger.debug(
            "Agent %s closed or reached its cleanup deadline: %s", handle.id, exc
        )
