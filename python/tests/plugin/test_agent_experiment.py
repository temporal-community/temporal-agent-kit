"""Integration tests for the experiment coordinator and its worker activities."""

from __future__ import annotations

import asyncio
from itertools import product

import pytest
from pydantic import BaseModel, ValidationError
from temporalio import activity, workflow
from temporalio.client import WorkflowExecutionStatus, WorkflowFailureError
from temporalio.contrib.workflow_streams import WorkflowStream
from temporalio.exceptions import ApplicationError
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import (
    ActivityInboundInterceptor,
    ExecuteActivityInput,
    Interceptor,
    Replayer,
    Worker,
)

with workflow.unsafe.imports_passed_through():
    from temporal_agent_kit import AgentWorkflowRunner, agent
    from temporal_agent_kit.agent_protocol import AgentConfig, ToolApprovalPolicy
    from temporal_agent_kit.evals import (
        AgentExperiment,
        AgentExperimentInput,
        AgentVariant,
        EvaluatorInput,
        EvaluatorResult,
        ExperimentCase,
        PassFail,
    )
    from temporal_agent_kit.plugin import AgentKitPlugin


class Settings(BaseModel):
    suffix: str
    reject: str | None = None


class Request(BaseModel):
    """The text to echo."""

    text: str
    wait: bool = False


class Reply(BaseModel):
    """The transformed text and the session message count."""

    text: str
    count: int


@agent.defn
class ExperimentTestAgent:
    @agent.init
    def __init__(self, config: AgentConfig, data: Settings | None = None) -> None:
        self._settings = data or Settings(suffix="!")
        self._count = 0
        self._runner = AgentWorkflowRunner(
            config,
            stream=WorkflowStream(),
            approval_policy_default=ToolApprovalPolicy.allow_tools([]),
        )

    @agent.accepts
    async def reply(self, request: Request) -> Reply:
        """Return the input with the suffix from start data."""
        if request.wait:
            await workflow.sleep(60)
        if request.text == self._settings.reject:
            raise ValueError("test handler failure")
        self._count += 1
        return Reply(text=request.text + self._settings.suffix, count=self._count)


@agent.evaluator_defn(pass_fail=True)
async def has_reply(evaluation: EvaluatorInput) -> EvaluatorResult:
    reply_count = len(evaluation.turn_events.source_events.replies)
    return EvaluatorResult(
        status="completed",
        value=reply_count,
        verdict=PassFail.PASS if reply_count else PassFail.FAIL,
    )


@agent.eval_suite_defn
class ExperimentTestEvals:
    evaluators = (has_reply,)


def _input(**overrides) -> AgentExperimentInput:
    return AgentExperimentInput.model_validate(
        {
            "agent": "ExperimentTestAgent",
            "agent_task_queue": "experiment-agents",
            "eval_suite": "ExperimentTestEvals",
            "cases": [
                {"id": "alpha", "handler": "reply", "payload": {"text": "alpha"}}
            ],
            "variants": [{"id": "default"}],
            **overrides,
        }
    )


class _LoseSubmissionResponse(ActivityInboundInterceptor):
    async def execute_activity(self, input: ExecuteActivityInput):
        reply = await super().execute_activity(input)
        info = activity.info()
        if (
            info.activity_type == "agentkit.experiment.submit_input"
            and info.attempt == 1
            and input.args[1].id == "alpha"
        ):
            raise ApplicationError(
                "Test lost the Activity result after submitting the message"
            )
        return reply


class _RetrySubmission(Interceptor):
    def intercept_activity(
        self, next: ActivityInboundInterceptor
    ) -> ActivityInboundInterceptor:
        return _LoseSubmissionResponse(next)


@pytest.fixture
async def experiment_env():
    async with await WorkflowEnvironment.start_local(
        plugins=[AgentKitPlugin(evaluators=ExperimentTestEvals.evaluators)]
    ) as env:
        client = env.client
        async with (
            Worker(
                client, task_queue="experiment-agents", workflows=[ExperimentTestAgent]
            ),
            Worker(
                client,
                task_queue="experiments",
                workflows=[AgentExperiment, ExperimentTestEvals],
                interceptors=[_RetrySubmission()],
            ),
        ):
            yield client


async def test_experiment_runs_matrix_and_scores_even_completed_handler_errors(
    experiment_env,
):
    client = experiment_env
    request = _input(
        cases=[
            ExperimentCase(id=text, handler="reply", payload={"text": text})
            for text in ("alpha", "beta")
        ],
        variants=[
            AgentVariant(id="default"),
            AgentVariant(id="variant", start_data={"suffix": "?", "reject": "beta"}),
        ],
        repetitions=2,
        max_concurrency=2,
    )
    handle = await client.start_workflow(
        AgentExperiment.run, request, id="matrix", task_queue="experiments"
    )
    result = await handle.result()

    assert result.experiment_id == "matrix"
    assert [
        (row.case_id, row.variant_id, row.repetition) for row in result.runs
    ] == list(product(("alpha", "beta"), ("default", "variant"), (1, 2)))
    assert len({row.agent_execution.workflow_id for row in result.runs}) == 8
    assert len({row.eval_execution.workflow_id for row in result.runs}) == 8
    for row in result.runs:
        assert row.agent_turn.workflow_id == row.agent_execution.workflow_id
        assert row.agent_turn.run_id == row.agent_execution.run_id
        assert row.agent_turn.turn_number == 1
        assert row.eval_result.source == row.agent_turn
        assert row.eval_error is None
        if (row.case_id, row.variant_id) == ("beta", "variant"):
            assert row.agent_output is None
            assert "test handler failure" in row.agent_error
            assert row.eval_result.results["has_reply"].value == 0
            assert row.eval_result.verdict == "fail"
        else:
            suffix = "?" if row.variant_id == "variant" else "!"
            assert row.agent_output == {"text": row.case_id + suffix, "count": 1}
            assert row.agent_error is None
            assert row.eval_result.results["has_reply"].value == 1
            assert row.eval_result.verdict == "pass"

        session = client.get_workflow_handle(
            row.agent_execution.workflow_id, run_id=row.agent_execution.run_id
        )
        assert (await session.describe()).status == WorkflowExecutionStatus.COMPLETED

    await Replayer(
        workflows=[AgentExperiment], data_converter=client.data_converter
    ).replay_workflow(await handle.fetch_history())


async def test_rejection_and_turn_timeout_have_no_scores(experiment_env):
    client = experiment_env
    request = _input(
        cases=[
            ExperimentCase(id="bad-handler", handler="missing", payload={}),
            ExperimentCase(
                id="stalled", handler="reply", payload={"text": "test", "wait": True}
            ),
        ],
        trial_timeout_seconds=2,
    )
    rejected, stalled = (
        await client.execute_workflow(
            AgentExperiment.run, request, id="failures", task_queue="experiments"
        )
    ).runs
    assert "missing" in rejected.agent_error
    assert rejected.agent_execution is not None
    assert rejected.agent_turn is None
    assert "timeout" in stalled.agent_error
    assert stalled.agent_turn.turn_number == 1
    for result in (rejected, stalled):
        assert result.eval_execution is None
        assert result.eval_result is None
        assert result.eval_error is None


async def test_invalid_start_data_is_attributed_to_its_variant(experiment_env):
    client = experiment_env
    request = _input(
        cases=[
            ExperimentCase(id="check-init", handler="reply", payload={"text": "hello"})
        ],
        variants=[
            AgentVariant(id="default"),
            AgentVariant(id="invalid", start_data={}),
        ],
    )
    baseline, invalid = (
        await client.execute_workflow(
            AgentExperiment.run, request, id="start-data", task_queue="experiments"
        )
    ).runs
    assert baseline.agent_output == {"text": "hello!", "count": 1}
    assert baseline.eval_result.results["has_reply"].value == 1
    assert invalid.agent_execution is not None
    assert "invalid Settings" in invalid.agent_error
    assert invalid.agent_turn is None
    assert invalid.eval_execution is None


@pytest.mark.parametrize(
    ("fields", "reason"),
    [
        ({"repetitions": 0}, "greater than or equal to 1"),
        ({"repetitions": 101}, "cannot exceed 100"),
        ({"variants": [AgentVariant(id="same")] * 2}, "variant IDs must be unique"),
        (
            {"cases": [ExperimentCase(id="same", handler="reply", payload={})] * 2},
            "case IDs must be unique",
        ),
    ],
)
def test_input_validates_matrix(fields, reason):
    with pytest.raises(ValidationError, match=reason):
        _input(**fields)


async def test_experiment_accepts_maximum_trial_timeout(experiment_env):
    async with asyncio.timeout(10):
        (run,) = (
            await experiment_env.execute_workflow(
                AgentExperiment.run,
                _input(trial_timeout_seconds=3_153_599_995),
                id="maximum-trial-timeout",
                task_queue="experiments",
            )
        ).runs
    assert run.eval_result.verdict == "pass"


@pytest.mark.parametrize(
    ("invalid_fields", "field_name"),
    [
        ({"cases": []}, "cases"),
        ({"trial_timeout_seconds": 3_153_599_996}, "trial_timeout_seconds"),
        ({"trial_timeout_seconds": 86_400_000_000_000}, "trial_timeout_seconds"),
    ],
    ids=["empty-cases", "timeout-over-cap", "timeout-overflow"],
)
async def test_invalid_wire_input_fails_experiment(
    experiment_env, invalid_fields, field_name
):
    client = experiment_env
    handle = await client.start_workflow(
        AgentExperiment.run,
        _input().model_dump(mode="json") | invalid_fields,
        id="invalid-experiment",
        task_queue="experiments",
    )
    async with asyncio.timeout(10):
        with pytest.raises(WorkflowFailureError) as error:
            await handle.result()
    assert error.value.cause.type == "InvalidExperimentInput"
    assert field_name in error.value.cause.message
    assert error.value.cause.non_retryable
    history = await handle.fetch_history()
    assert not any(
        event.HasField("start_child_workflow_execution_initiated_event_attributes")
        for event in history.events
    )
