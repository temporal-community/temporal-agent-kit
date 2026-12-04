"""Run a matrix of fresh, single-turn agent sessions and score each completed turn."""

from __future__ import annotations

import asyncio
from datetime import timedelta
from typing import Any, Self

from pydantic import BaseModel, Field, JsonValue, ValidationError, model_validator
from temporalio import workflow
from temporalio.common import WorkflowIDReusePolicy
from temporalio.exceptions import ApplicationError, FailureError

from temporal_agent_kit.agent_protocol import AgentConfig, AgentMessage
from temporal_agent_kit.evals.eval_workflow import EvalSuiteResult
from temporal_agent_kit.evals.trajectory_activities import AgentTurn

__all__ = [
    "AgentExperiment",
    "AgentExperimentInput",
    "AgentExperimentResult",
    "AgentVariant",
    "ExperimentCase",
    "ExperimentRunResult",
    "WorkflowExecution",
]

_MAX_RUNS = 100
_CLOSE_GRACE_SECONDS = 5


class AgentVariant(BaseModel):
    """An agent's complete initialization data for one variant."""

    id: str = Field(min_length=1)
    start_data: dict[str, JsonValue] | None = None


class ExperimentCase(BaseModel):
    """One input to a named agent handler."""

    id: str = Field(min_length=1)
    handler: str = Field(min_length=1)
    payload: dict[str, JsonValue]


class AgentExperimentInput(BaseModel):
    """Run every case, variant, and repetition using a single agent and eval suite."""

    agent: str = Field(min_length=1)
    agent_task_queue: str = Field(min_length=1)
    eval_suite: str = Field(min_length=1)
    cases: list[ExperimentCase] = Field(min_length=1)
    variants: list[AgentVariant] = Field(min_length=1)
    repetitions: int = Field(default=1, ge=1)
    max_concurrency: int = Field(default=4, ge=1, le=20)
    trial_timeout_seconds: int = Field(default=300, ge=1)

    @model_validator(mode="after")
    def validate_matrix(self) -> Self:
        if len({case.id for case in self.cases}) != len(self.cases):
            raise ValueError("experiment case IDs must be unique")
        if len({variant.id for variant in self.variants}) != len(self.variants):
            raise ValueError("experiment variant IDs must be unique")
        if len(self.cases) * len(self.variants) * self.repetitions > _MAX_RUNS:
            raise ValueError(f"experiment matrix cannot exceed {_MAX_RUNS} trials")
        return self


class WorkflowExecution(BaseModel):
    """An exact Temporal Workflow execution."""

    workflow_id: str
    run_id: str


class ExperimentRunResult(BaseModel):
    """The outcome of one matrix cell, with agent and scoring failures recorded separately."""

    case_id: str
    variant_id: str
    repetition: int
    agent_execution: WorkflowExecution | None = None
    agent_turn: AgentTurn | None = None
    agent_error: str | None = None
    eval_execution: WorkflowExecution | None = None
    eval_result: EvalSuiteResult | None = None
    eval_error: str | None = None


class AgentExperimentResult(BaseModel):
    """Trial results in case, variant, then one-based repetition order."""

    experiment_id: str
    experiment_run_id: str
    runs: list[ExperimentRunResult]


@workflow.defn
class AgentExperiment:
    """Coordinate a matrix, using an eval suite registered on this worker's task queue."""

    @workflow.run
    async def run(
        self, input: AgentExperimentInput | JsonValue
    ) -> AgentExperimentResult:
        # Accept raw JSON so invalid input fails the execution rather than its Workflow Task.
        try:
            request = AgentExperimentInput.model_validate(input)
        except ValidationError as exc:
            raise ApplicationError(
                str(exc), type="InvalidExperimentInput", non_retryable=True
            ) from None
        slots = asyncio.Semaphore(request.max_concurrency)
        info = workflow.info()

        async def run_trial(
            index: int, case: ExperimentCase, variant: AgentVariant, repetition: int
        ) -> ExperimentRunResult:
            async with slots:
                trial_id = f"agent-experiment/{info.run_id}/{index}"
                return await _run_trial(request, trial_id, case, variant, repetition)

        matrix = (
            (case, variant, repetition)
            for case in request.cases
            for variant in request.variants
            for repetition in range(1, request.repetitions + 1)
        )
        runs = await asyncio.gather(
            *(run_trial(index, *cell) for index, cell in enumerate(matrix, start=1))
        )
        return AgentExperimentResult(
            experiment_id=info.workflow_id,
            experiment_run_id=info.run_id,
            runs=list(runs),
        )


async def _run_trial(
    request: AgentExperimentInput,
    trial_id: str,
    case: ExperimentCase,
    variant: AgentVariant,
    repetition: int,
) -> ExperimentRunResult:
    result = ExperimentRunResult(
        case_id=case.id, variant_id=variant.id, repetition=repetition
    )
    timeout = timedelta(seconds=request.trial_timeout_seconds)
    agent: workflow.ChildWorkflowHandle[Any, Any] | None = None
    deadline = asyncio.timeout(request.trial_timeout_seconds)
    try:
        async with deadline:
            args: list[Any] = [
                AgentConfig(
                    close_after_idle=timedelta(milliseconds=100),
                    initial_message=AgentMessage(
                        type=case.handler, payload=case.payload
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
            result.agent_execution = _execution(agent)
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
            result.eval_execution = _execution(evaluation)
            result.eval_result = await evaluation
    except (FailureError, TimeoutError) as exc:
        if deadline.expired() or isinstance(exc, TimeoutError):
            message = f"Trial exceeded its {request.trial_timeout_seconds}s timeout"
        else:
            message = _failure_message(exc)
        if result.agent_turn is not None:
            result.eval_error = message
        else:
            result.agent_error = message
    finally:
        if agent is not None and not agent.done():
            await _close_agent(agent)
    return result


def _execution(handle: workflow.ChildWorkflowHandle[Any, Any]) -> WorkflowExecution:
    assert handle.first_execution_run_id is not None
    return WorkflowExecution(
        workflow_id=handle.id, run_id=handle.first_execution_run_id
    )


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


def _failure_message(exc: BaseException) -> str:
    while isinstance(exc, FailureError) and exc.cause is not None:
        exc = exc.cause
    if isinstance(exc, ApplicationError):
        return exc.message
    return str(exc) or type(exc).__name__
