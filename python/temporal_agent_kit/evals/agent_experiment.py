"""Run a matrix of fresh, single-turn agent sessions and score each completed turn."""

from __future__ import annotations

import asyncio
from datetime import timedelta
from typing import Any, Self, cast

from pydantic import BaseModel, Field, JsonValue, ValidationError, model_validator
from temporalio import workflow
from temporalio.common import WorkflowIDReusePolicy
from temporalio.exceptions import FailureError

from temporal_agent_kit.agent_protocol import AgentConfig, AgentMessage
from temporal_agent_kit.evals.eval_workflow import EvalSuiteResult, _error_message
from temporal_agent_kit.evals.trajectory_activities import AgentTurn

__all__ = [
    "AgentExperiment",
    "AgentExperimentInput",
    "AgentExperimentResult",
    "AgentVariant",
    "ExperimentTask",
    "ExperimentTrialResult",
    "WorkflowExecution",
]

_CLOSE_GRACE_SECONDS = 5


class AgentVariant(BaseModel):
    """An agent's complete initialization data for one variant."""

    id: str = Field(min_length=1)
    start_data: dict[str, JsonValue] | None = None


class ExperimentTask(BaseModel):
    """One input to a named agent handler."""

    id: str = Field(min_length=1)
    handler: str = Field(min_length=1)
    payload: dict[str, JsonValue]


class AgentExperimentInput(BaseModel):
    """Run every task, variant, and repetition using a single agent and eval suite."""

    agent: str = Field(min_length=1)
    agent_task_queue: str = Field(min_length=1)
    eval_suite: str = Field(min_length=1)
    tasks: list[ExperimentTask] = Field(min_length=1)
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
        if len({task.id for task in self.tasks}) != len(self.tasks):
            raise ValueError("experiment task IDs must be unique")
        if len({variant.id for variant in self.variants}) != len(self.variants):
            raise ValueError("experiment variant IDs must be unique")
        return self


class WorkflowExecution(BaseModel):
    """An exact Temporal Workflow execution."""

    workflow_id: str
    run_id: str


class ExperimentTrialResult(BaseModel):
    """The outcome of one trial, with agent and scoring failures recorded separately."""

    task_id: str
    variant_id: str
    repetition: int
    agent_execution: WorkflowExecution | None = None
    agent_turn: AgentTurn | None = None
    agent_error: str | None = None
    eval_execution: WorkflowExecution | None = None
    eval_result: EvalSuiteResult | None = None
    eval_error: str | None = None


class AgentExperimentResult(BaseModel):
    """Trial results in task, variant, then one-based repetition order."""

    experiment_id: str
    experiment_run_id: str
    trials: list[ExperimentTrialResult]


@workflow.defn(failure_exception_types=[ValidationError])
class AgentExperiment:
    """Coordinate a matrix, using an eval suite registered on this worker's task queue."""

    @workflow.run
    async def run(self, request: AgentExperimentInput) -> AgentExperimentResult:
        slots = asyncio.Semaphore(request.max_concurrency)
        info = workflow.info()

        async def run_trial(
            index: int, task: ExperimentTask, variant: AgentVariant, repetition: int
        ) -> ExperimentTrialResult:
            async with slots:
                trial_id = f"agent-experiment/{info.run_id}/{index}"
                return await _run_trial(request, trial_id, task, variant, repetition)

        matrix = (
            (task, variant, repetition)
            for task in request.tasks
            for variant in request.variants
            for repetition in range(1, request.repetitions + 1)
        )
        trials = await asyncio.gather(
            *(run_trial(index, *cell) for index, cell in enumerate(matrix, start=1))
        )
        return AgentExperimentResult(
            experiment_id=info.workflow_id,
            experiment_run_id=info.run_id,
            trials=list(trials),
        )


async def _run_trial(
    request: AgentExperimentInput,
    trial_id: str,
    task: ExperimentTask,
    variant: AgentVariant,
    repetition: int,
) -> ExperimentTrialResult:
    result = ExperimentTrialResult(
        task_id=task.id, variant_id=variant.id, repetition=repetition
    )
    timeout = timedelta(seconds=request.trial_timeout_seconds)
    agent: workflow.ChildWorkflowHandle[Any, Any] | None = None
    deadline = asyncio.timeout(request.trial_timeout_seconds)
    try:
        async with deadline:
            args: list[Any] = [
                AgentConfig(
                    close_after_idle=timedelta(milliseconds=100),
                    stream_model_deltas=request.stream_model_deltas,
                    initial_message=AgentMessage(
                        type=task.handler, payload=task.payload
                    ),
                )
            ]
            if variant.start_data is not None:
                args.append(variant.start_data)
            agent = await workflow.start_child_workflow(
                request.agent,
                args=args,
                id=f"{trial_id}/agent",
                task_queue=request.agent_task_queue,
                id_reuse_policy=WorkflowIDReusePolicy.REJECT_DUPLICATE,
                execution_timeout=timeout + timedelta(seconds=_CLOSE_GRACE_SECONDS),
                cancellation_type=workflow.ChildWorkflowCancellationType.TRY_CANCEL,
            )
            result.agent_execution = WorkflowExecution(
                workflow_id=agent.id, run_id=cast(str, agent.first_execution_run_id)
            )
            await asyncio.shield(agent)
            result.agent_turn = AgentTurn(
                workflow_id=result.agent_execution.workflow_id,
                run_id=result.agent_execution.run_id,
                turn_number=1,
            )
            evaluation = await workflow.start_child_workflow(
                request.eval_suite,
                result.agent_turn,
                id=f"{trial_id}/eval",
                result_type=EvalSuiteResult,
                id_reuse_policy=WorkflowIDReusePolicy.REJECT_DUPLICATE,
                execution_timeout=timeout,
                cancellation_type=workflow.ChildWorkflowCancellationType.TRY_CANCEL,
            )
            result.eval_execution = WorkflowExecution(
                workflow_id=evaluation.id,
                run_id=cast(str, evaluation.first_execution_run_id),
            )
            result.eval_result = await evaluation
    except (FailureError, TimeoutError) as exc:
        if deadline.expired() or isinstance(exc, TimeoutError):
            message = f"Trial exceeded its {request.trial_timeout_seconds}s timeout"
        else:
            cause = exc.cause
            message = _error_message(cause) if cause is not None else exc.message
        if result.agent_turn is not None:
            result.eval_error = message
        else:
            result.agent_error = message
    finally:
        if agent is not None and not agent.done():
            await _close_agent(agent)
    return result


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
