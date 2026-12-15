"""Integration tests for the experiment coordinator and its worker activities."""

from __future__ import annotations

import asyncio
import json
from itertools import product

import pytest
from pydantic import BaseModel, ValidationError
from temporalio import activity, workflow
from temporalio.client import WorkflowExecutionStatus, WorkflowFailureError
from temporalio.common import RetryPolicy
from temporalio.exceptions import ApplicationError
from temporalio.contrib.workflow_streams import WorkflowStream
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Replayer, Worker

with workflow.unsafe.imports_passed_through():
    from temporal_agent_kit import AgentWorkflowRunner, agent
    from temporal_agent_kit.agent_protocol import (
        AgentConfig,
        ModelInteractionEnded,
        ModelInteractionStarted,
        TokenUsage,
        ToolApprovalPolicy,
    )
    from temporal_agent_kit.evals import (
        EXPERIMENT_MEMO,
        AgentExperiment,
        AgentExperimentInput,
        AgentVariant,
        Check,
        CheckOutcome,
        EvaluatorInput,
        EvaluatorResult,
        ExperimentSummary,
        ExperimentTask,
        TrialUsage,
    )
    from temporal_agent_kit import plugin as plugin_module
    from temporal_agent_kit.evals.trial_usage import PRICE_USAGE_ACTIVITY, ModelTokens
    from temporal_agent_kit.plugin import AgentKitPlugin


MODEL = "gpt-4o-mini"
CALL_USAGE = TokenUsage(input_tokens=1_000, cached_tokens=200, output_tokens=500)


class Settings(BaseModel):
    suffix: str
    reject: str | None = None


class Request(BaseModel):
    """The text to echo."""

    text: str
    wait: bool = False


class Reply(BaseModel):
    """The transformed text."""

    text: str


@agent.defn
class ExperimentTestAgent:
    @agent.init
    def __init__(self, config: AgentConfig, data: Settings | None = None) -> None:
        self._settings = data or Settings(suffix="!")
        self._runner = AgentWorkflowRunner(
            config,
            stream=WorkflowStream(),
            approval_policy_default=ToolApprovalPolicy.allow_tools([]),
        )

    @agent.accepts
    async def reply(self, request: Request) -> Reply:
        """Return the input with the suffix from start data."""
        call_id = f"call-{workflow.info().workflow_id}"
        self._runner.publish(ModelInteractionStarted(model_interaction_id=call_id, model=MODEL))
        self._runner.publish(
            ModelInteractionEnded(model_interaction_id=call_id, model=MODEL, usage=CALL_USAGE)
        )
        if request.wait:
            await workflow.sleep(60)
        if request.text == self._settings.reject:
            raise ValueError("test handler failure")
        return Reply(text=request.text + self._settings.suffix)


@agent.evaluator_defn
async def count_replies(evaluation: EvaluatorInput) -> EvaluatorResult[int]:
    return EvaluatorResult(
        status="completed", value=len(evaluation.turn_events.source_events.replies)
    )


@agent.evaluator_defn
async def reply_text(evaluation: EvaluatorInput) -> EvaluatorResult[str]:
    text = evaluation.turn_events.source_events.reply_text
    if text is None:
        return EvaluatorResult(status="skipped", reasoning="No reply.")
    return EvaluatorResult(status="completed", value=text)


@agent.eval_suite_defn
class ExperimentTestEvals:
    checks = (Check(count_replies, passes=lambda count: count > 0),)
    observations = (reply_text,)


def _input(**overrides) -> AgentExperimentInput:
    return AgentExperimentInput.model_validate(
        {
            "agent": "ExperimentTestAgent",
            "agent_task_queue": "experiment-agents",
            "eval_suite": "ExperimentTestEvals",
            "tasks": [
                {"id": "alpha", "handler": "reply", "payload": {"text": "alpha"}}
            ],
            "variants": [{"id": "default"}],
            **overrides,
        }
    )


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
            ),
        ):
            yield client


async def test_experiment_runs_matrix_and_scores_even_completed_handler_errors(
    experiment_env,
):
    client = experiment_env
    request = _input(
        tasks=[
            ExperimentTask(id=text, handler="reply", payload={"text": text})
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
    assert result.experiment_run_id == handle.result_run_id
    assert [
        (row.task_id, row.variant_id, row.repetition) for row in result.trials
    ] == list(product(("alpha", "beta"), ("default", "variant"), (1, 2)))
    assert len({row.agent_execution.workflow_id for row in result.trials}) == 8
    assert len({row.eval_execution.workflow_id for row in result.trials}) == 8
    history = await handle.fetch_history()
    child_completed = {
        event.child_workflow_execution_completed_event_attributes.workflow_execution.workflow_id: event.event_id
        for event in history.events
        if event.HasField("child_workflow_execution_completed_event_attributes")
    }
    child_start_requested = {
        event.start_child_workflow_execution_initiated_event_attributes.workflow_id: event.event_id
        for event in history.events
        if event.HasField("start_child_workflow_execution_initiated_event_attributes")
    }
    for row in result.trials:
        assert row.agent_turn.workflow_id == row.agent_execution.workflow_id
        assert row.agent_turn.run_id == row.agent_execution.run_id
        assert row.agent_turn.turn_number == 1
        assert row.eval_result.source == row.agent_turn
        assert row.agent_error is None
        assert row.eval_error is None
        assert row.usage_error is None
        (usage,) = row.usage.models
        assert (usage.model, usage.calls, usage.unreported_calls) == (MODEL, 1, 0)
        assert (usage.input_tokens, usage.cached_tokens, usage.output_tokens) == (1_000, 200, 500)
        assert usage.cost_usd == pytest.approx(0.000435)
        assert row.usage.pricing.startswith("genai-prices ")
        reply_check = row.eval_result.checks["count_replies"]
        if (row.task_id, row.variant_id) == ("beta", "variant"):
            assert reply_check.result.value == 0
            assert reply_check.outcome is CheckOutcome.FAIL
            assert row.eval_result.verdict == "fail"
        else:
            suffix = "?" if row.variant_id == "variant" else "!"
            assert reply_check.result.value == 1
            assert reply_check.outcome is CheckOutcome.PASS
            assert (
                row.eval_result.observations["reply_text"].value == row.task_id + suffix
            )
            assert row.eval_result.verdict == "pass"
        assert (
            child_completed[row.agent_execution.workflow_id]
            < child_start_requested[row.eval_execution.workflow_id]
        )

    await Replayer(
        workflows=[AgentExperiment], data_converter=client.data_converter
    ).replay_workflow(history)


async def test_experiment_memo_summarizes_its_agent_suite_and_matrix(experiment_env):
    client = experiment_env
    handle = await client.start_workflow(
        AgentExperiment.run,
        _input(variants=[AgentVariant(id="a"), AgentVariant(id="b")], repetitions=3),
        id="memo",
        task_queue="experiments",
    )
    await handle.result()

    summary = await (await handle.describe()).memo_value(
        EXPERIMENT_MEMO, type_hint=ExperimentSummary
    )
    assert summary == ExperimentSummary(
        agent="ExperimentTestAgent",
        eval_suite="ExperimentTestEvals",
        tasks=1,
        variants=2,
        repetitions=3,
    )


@activity.defn(name=PRICE_USAGE_ACTIVITY)
async def _unpriceable_usage(models: list[ModelTokens]) -> TrialUsage:
    raise ApplicationError("prices unavailable", type="PricingUnavailable", non_retryable=True)


async def test_pricing_failure_is_recorded_without_failing_the_trial_or_its_scores(
    experiment_env, monkeypatch
):
    client = experiment_env
    monkeypatch.setattr(plugin_module, "price_usage", _unpriceable_usage)
    async with Worker(
        client,
        task_queue="experiments-without-usage",
        workflows=[AgentExperiment, ExperimentTestEvals],
    ):
        (trial,) = (
            await client.execute_workflow(
                AgentExperiment.run,
                _input(),
                id="usage-failure",
                task_queue="experiments-without-usage",
            )
        ).trials

    assert trial.usage is None
    assert trial.usage_error == "PricingUnavailable: prices unavailable"
    assert trial.agent_error is None
    assert trial.eval_error is None
    assert trial.eval_result.verdict == "pass"
    (totals,) = trial.eval_result.usage
    assert (totals.model, totals.calls, totals.input_tokens) == (MODEL, 1, 1_000)


@pytest.mark.parametrize(
    ("overrides", "expected"),
    [({}, False), ({"stream_model_deltas": True}, True)],
    ids=["off_by_default", "turned_on"],
)
async def test_trial_agents_stream_model_deltas_only_when_the_experiment_asks(
    experiment_env, overrides, expected
):
    client = experiment_env
    handle = await client.start_workflow(
        AgentExperiment.run,
        _input(**overrides),
        id=f"stream-model-deltas-{expected}",
        task_queue="experiments",
    )
    await handle.result()

    history = await handle.fetch_history()
    (agent_config,) = [
        json.loads(attrs.input.payloads[0].data)
        for event in history.events
        if event.HasField("start_child_workflow_execution_initiated_event_attributes")
        and (attrs := event.start_child_workflow_execution_initiated_event_attributes).workflow_type.name
        == "ExperimentTestAgent"
    ]
    assert agent_config["stream_model_deltas"] is expected


async def test_rejection_and_turn_timeout_have_no_scores(experiment_env):
    client = experiment_env
    request = _input(
        tasks=[
            ExperimentTask(id="bad-handler", handler="missing", payload={}),
            ExperimentTask(
                id="stalled", handler="reply", payload={"text": "test", "wait": True}
            ),
        ],
        trial_timeout_seconds=2,
    )
    rejected, stalled = (
        await client.execute_workflow(
            AgentExperiment.run, request, id="failures", task_queue="experiments"
        )
    ).trials
    assert rejected.agent_error.startswith(
        "UnknownFunction: Unknown function 'missing'."
    )
    assert rejected.agent_execution is not None
    assert rejected.agent_turn is None
    agent = client.get_workflow_handle(
        rejected.agent_execution.workflow_id, run_id=rejected.agent_execution.run_id
    )
    assert (await agent.describe()).status == WorkflowExecutionStatus.FAILED
    assert "timeout" in stalled.agent_error
    assert stalled.agent_turn is None
    for result in (rejected, stalled):
        assert result.eval_execution is None
        assert result.eval_result is None
        assert result.eval_error is None
        assert result.usage is None
        assert result.usage_error is None


async def test_invalid_start_data_is_attributed_to_its_variant(experiment_env):
    client = experiment_env
    request = _input(
        tasks=[
            ExperimentTask(id="check-init", handler="reply", payload={"text": "hello"})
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
    ).trials
    assert baseline.eval_result.checks["count_replies"].result.value == 1
    assert invalid.agent_execution is not None
    assert invalid.agent_error.startswith(
        "InvalidAgentInput: ExperimentTestAgent was started with an invalid Settings:"
    )
    assert "suffix" in invalid.agent_error
    assert invalid.agent_turn is None
    assert invalid.eval_execution is None


@pytest.mark.parametrize("field_name", ["repetitions", "max_concurrency"])
def test_input_rejects_zero_repetitions_or_concurrency(field_name):
    with pytest.raises(ValidationError, match="greater than or equal to 1"):
        _input(**{field_name: 0})


@pytest.mark.parametrize(
    ("invalid_fields", "message"),
    [
        ({"tasks": []}, "tasks"),
        ({"trial_timeout_seconds": 0}, "trial_timeout_seconds"),
        (
            {"tasks": [{"id": "same", "handler": "reply", "payload": {}}] * 2},
            "experiment task IDs must be unique",
        ),
        (
            {
                "variants": [
                    {"id": "same"},
                    {"id": "same", "start_data": {"suffix": "?"}},
                ]
            },
            "experiment variant IDs must be unique",
        ),
    ],
    ids=["empty-tasks", "zero-timeout", "duplicate-task-ids", "duplicate-variant-ids"],
)
async def test_invalid_wire_input_fails_experiment(
    experiment_env, invalid_fields, message
):
    client = experiment_env
    handle = await client.start_workflow(
        "AgentExperiment",
        _input().model_dump(mode="json") | invalid_fields,
        id="invalid-experiment",
        task_queue="experiments",
        retry_policy=RetryPolicy(non_retryable_error_types=["ValidationError"]),
    )
    async with asyncio.timeout(10):
        with pytest.raises(WorkflowFailureError) as error:
            await handle.result(follow_runs=False)
    assert error.value.cause.type == "ValidationError"
    assert message in error.value.cause.message
    history = await handle.fetch_history()
    failure = history.events[-1].workflow_execution_failed_event_attributes
    assert not failure.new_execution_run_id
    assert not any(
        event.HasField("start_child_workflow_execution_initiated_event_attributes")
        for event in history.events
    )
