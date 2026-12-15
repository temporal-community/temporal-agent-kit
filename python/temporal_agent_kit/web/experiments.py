"""Experiments: the ``AgentExperiment`` workflows a server starts or finds, listed through Temporal
visibility.

An experiment is an ``AgentExperiment`` workflow on the task queue of an eval suite in the
server's registry, where the suite's worker registers it, whoever started it. Each experiment
records its agent, suite, and matrix size in its ``EXPERIMENT_MEMO`` memo as it starts, so one
visibility query lists every experiment with its summary.
"""

from __future__ import annotations

import uuid

from pydantic import BaseModel, ValidationError
from temporalio.api.common.v1 import Payload
from temporalio.client import (
    Client,
    WorkflowExecution,
    WorkflowExecutionStatus,
    WorkflowFailureError,
)
from temporalio.exceptions import WorkflowAlreadyStartedError
from temporalio.service import RPCError, RPCStatusCode

from temporal_agent_kit.evals import (
    EXPERIMENT_MEMO,
    AgentExperimentInput,
    AgentExperimentResult,
    AgentVariant,
    ExperimentSummary,
    ExperimentTask,
)
from temporal_agent_kit.web.evals import (
    UNREADABLE_RESULT,
    EvalRunFailure,
    EvalSuiteRetired,
    run_failure,
)
from temporal_agent_kit.web.registry import AgentDescriptor, AgentRegistry, EvalSuiteDescriptor
from temporal_agent_kit.web.sessions import (
    MAX_PAGE_SIZE,
    InvalidPageToken,
    decoded_page_token,
    encoded_page_token,
    quoted,
)

AGENT_EXPERIMENT_WORKFLOW = "AgentExperiment"
"""The workflow type of every experiment, registered on an eval suite's worker."""


class ExperimentRun(BaseModel):
    """One experiment, as the experiment list shows it."""

    workflow_id: str
    run_id: str
    created_at: float
    closed_at: float | None
    execution_status: str
    closed: bool
    # The experiment's agent, suite, and matrix size, from its memo. ``None`` until its first
    # workflow task records it.
    summary: ExperimentSummary | None


class ExperimentRunPage(BaseModel):
    """One page of experiments, newest first."""

    experiments: list[ExperimentRun]
    # Pass back as ``page_token`` for the next page; ``None`` on the last one.
    next_page_token: str | None


class ExperimentRunDetail(BaseModel):
    """One experiment with what it was asked to run and its outcome, both ``None`` while it
    runs."""

    experiment: ExperimentRun
    # ``None`` when the start event's input cannot be read as an ``AgentExperimentInput``.
    input: AgentExperimentInput | None = None
    result: AgentExperimentResult | None = None
    failure: EvalRunFailure | None = None


class ExperimentStart(BaseModel):
    """A matrix to run, with the agent and suite already resolved from the registry."""

    tasks: list[ExperimentTask]
    variants: list[AgentVariant]
    repetitions: int = AgentExperimentInput.model_fields["repetitions"].default
    max_concurrency: int = AgentExperimentInput.model_fields["max_concurrency"].default
    trial_timeout_seconds: int = AgentExperimentInput.model_fields["trial_timeout_seconds"].default
    # The experiment's workflow ID. A minted ``agent-experiment-{uuid4}`` when ``None``.
    experiment_id: str | None = None


class AgentRetired(ValueError):
    """An experiment of an agent that is retired."""

    def __init__(self, key: str) -> None:
        super().__init__(
            f"{key!r} is retired: its sessions can be used, but no new ones start. Register it "
            "again to run experiments with it."
        )


class ExperimentIdTaken(ValueError):
    """An ``experiment_id`` that names a running workflow."""

    def __init__(self, experiment_id: str) -> None:
        super().__init__(f"{experiment_id!r} names a running workflow.")


def experiments_query(registry: AgentRegistry) -> str:
    """The visibility query matching every experiment on ``registry``'s eval suite queues."""
    queues = sorted({suite.task_queue for suite in registry.eval_suites})
    on_queues = " OR ".join(f"TaskQueue = {quoted(queue)}" for queue in queues)
    return f"WorkflowType = {quoted(AGENT_EXPERIMENT_WORKFLOW)} AND ({on_queues})"


async def start_experiment(
    temporal: Client,
    agent: AgentDescriptor,
    suite: EvalSuiteDescriptor,
    start: ExperimentStart,
) -> ExperimentRun:
    """Start an experiment of ``agent`` scored by ``suite``, on the suite's task queue.

    Raises ``ValidationError`` for a matrix ``AgentExperimentInput`` refuses.
    """
    if agent.retired:
        raise AgentRetired(agent.key)
    if suite.retired:
        raise EvalSuiteRetired(suite.key)
    request = AgentExperimentInput(
        agent=agent.workflow_type,
        agent_task_queue=agent.task_queue,
        eval_suite=suite.workflow_type,
        tasks=start.tasks,
        variants=start.variants,
        repetitions=start.repetitions,
        max_concurrency=start.max_concurrency,
        trial_timeout_seconds=start.trial_timeout_seconds,
    )
    experiment_id = start.experiment_id or f"agent-experiment-{uuid.uuid4()}"
    try:
        handle = await temporal.start_workflow(
            AGENT_EXPERIMENT_WORKFLOW,
            request,
            id=experiment_id,
            task_queue=suite.task_queue,
        )
    except WorkflowAlreadyStartedError as exc:
        raise ExperimentIdTaken(experiment_id) from exc
    execution = await handle.describe()
    # The memo is written by the experiment's first workflow task, which may not have run yet, so
    # the summary comes from the input instead.
    return _experiment_run(execution, ExperimentSummary.of(request))


async def list_experiments(
    temporal: Client,
    registry: AgentRegistry,
    *,
    page_size: int,
    page_token: str | None = None,
) -> ExperimentRunPage:
    """One page of experiments on ``registry``'s suite queues, newest first, from a single
    visibility call."""
    if not registry.eval_suites:
        return ExperimentRunPage(experiments=[], next_page_token=None)
    executions = temporal.list_workflows(
        experiments_query(registry),
        page_size=min(max(page_size, 1), MAX_PAGE_SIZE),
        next_page_token=decoded_page_token(page_token),
    )
    try:
        await executions.fetch_next_page()
    except RPCError as exc:
        # The query is ours, so an invalid argument is the token the caller passed.
        if page_token is not None and exc.status == RPCStatusCode.INVALID_ARGUMENT:
            raise InvalidPageToken("page_token is not a page token this server returned.") from exc
        raise
    runs = [
        _experiment_run(execution, await _summary(execution))
        for execution in executions.current_page or []
    ]
    return ExperimentRunPage(
        experiments=runs, next_page_token=encoded_page_token(executions.next_page_token)
    )


async def get_experiment(
    temporal: Client, registry: AgentRegistry, workflow_id: str, run_id: str | None = None
) -> ExperimentRunDetail | None:
    """The experiment run ``run_id`` under ``workflow_id``, or its latest run, with its input and
    its result or failure; ``None`` when it is not an experiment on one of ``registry``'s eval
    suite queues."""
    handle = temporal.get_workflow_handle(workflow_id, run_id=run_id)
    try:
        execution = await handle.describe()
    except RPCError as exc:
        if exc.status == RPCStatusCode.NOT_FOUND:
            return None
        raise
    queues = {suite.task_queue for suite in registry.eval_suites}
    if execution.workflow_type != AGENT_EXPERIMENT_WORKFLOW or execution.task_queue not in queues:
        return None
    experiment = _experiment_run(execution, await _summary(execution))
    request = await _input(temporal, workflow_id, execution.run_id)
    if execution.status is WorkflowExecutionStatus.RUNNING:
        return ExperimentRunDetail(experiment=experiment, input=request)
    closed = temporal.get_workflow_handle(
        workflow_id, run_id=execution.run_id, result_type=AgentExperimentResult
    )
    try:
        result = await closed.result(follow_runs=False)
    except WorkflowFailureError as exc:
        return ExperimentRunDetail(experiment=experiment, input=request, failure=run_failure(exc.cause))
    except ValidationError as exc:
        # An experiment run by another release of the Kit returns another result shape.
        return ExperimentRunDetail(
            experiment=experiment,
            input=request,
            failure=EvalRunFailure(
                type=UNREADABLE_RESULT,
                message=f"This experiment's result is not an AgentExperimentResult this server "
                f"can read ({exc.error_count()} validation errors). The worker that ran it was "
                "built against another release of the Agent Kit.",
            ),
        )
    return ExperimentRunDetail(experiment=experiment, input=request, result=result)


async def _input(temporal: Client, workflow_id: str, run_id: str) -> AgentExperimentInput | None:
    """The experiment's input, decoded from its start event with the client's data converter."""
    history = temporal.get_workflow_handle(workflow_id, run_id=run_id).fetch_history_events(
        page_size=1
    )
    async for event in history:
        if not event.HasField("workflow_execution_started_event_attributes"):
            return None
        payloads: list[Payload] = list(
            event.workflow_execution_started_event_attributes.input.payloads
        )
        try:
            (request,) = await temporal.data_converter.decode(payloads, [AgentExperimentInput])
        except (TypeError, ValueError):
            return None
        return request if isinstance(request, AgentExperimentInput) else None
    return None


async def _summary(execution: WorkflowExecution) -> ExperimentSummary | None:
    try:
        return await execution.memo_value(EXPERIMENT_MEMO, None, type_hint=ExperimentSummary)
    except (TypeError, ValueError):
        return None


def _experiment_run(execution: WorkflowExecution, summary: ExperimentSummary | None) -> ExperimentRun:
    status = execution.status
    return ExperimentRun(
        workflow_id=execution.id,
        run_id=execution.run_id,
        created_at=execution.start_time.timestamp(),
        closed_at=execution.close_time.timestamp() if execution.close_time else None,
        execution_status=status.name if status is not None else "UNSPECIFIED",
        closed=status is not WorkflowExecutionStatus.RUNNING,
        summary=summary,
    )
