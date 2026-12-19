"""Integration tests for the experiment coordinator and its worker activities."""

from __future__ import annotations

import asyncio
import json
from datetime import date, timedelta
from itertools import product

import pytest
import pytest_asyncio
from pydantic import BaseModel, ConfigDict, Field, Json, JsonValue, StrictInt, ValidationError
from temporalio import activity, workflow
from temporalio.client import WorkflowExecutionStatus, WorkflowFailureError
from temporalio.common import RetryPolicy
from temporalio.exceptions import ApplicationError
from temporalio.contrib.workflow_streams import WorkflowStream, WorkflowStreamClient
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Replayer, UnsandboxedWorkflowRunner, Worker

with workflow.unsafe.imports_passed_through():
    from temporal_agent_kit import AgentWorkflowRunner, agent
    from temporal_agent_kit.agent_protocol import (
        AgentConfig,
        AgentSetup,
        SandboxSetup,
        TaskSetup,
        ModelInteractionEnded,
        ModelInteractionStarted,
        TokenUsage,
        ToolApprovalPolicy,
    )
    from temporal_agent_kit.evals import (
        EvalSuite,
        Custom,
        EvalSuiteInput,
        EvalSuiteParams,
        ExperimentBuilder,
        FolderDatasetLoader,
        EVAL_SOURCE_MEMO,
        EXPERIMENT_EVENTS_TOPIC,
        EXPERIMENT_MEMO,
        EXPERIMENT_STOP_MEMO,
        STOP_EXPERIMENT_UPDATE,
        TRIAL_UUID,
        AgentExperiment,
        AgentExperimentResult,
        AgentTurn,
        AgentVariant,
        AtMost,
        Check,
        CheckOutcome,
        Equals,
        EvaluatorInput,
        EvaluatorResult,
        ExperimentEvent,
        ExperimentStop,
        ExperimentSummary,
        StopExperimentAck,
        StopExperimentRequest,
        TrialAgentFailed,
        TrialEvalFailed,
        TrialNotRun,
        TrialScored,
        TrialStopped,
        TrialUsage,
    )
    from temporal_agent_kit import plugin as plugin_module
    from temporal_agent_kit.evals.agent_experiment import AgentExperimentInput, ExperimentTask
    from temporal_agent_kit.evals import dataset_folders
    from temporal_agent_kit.evals.eval_workflow import _resolve_suite_checks, _suite_spec
    from temporal_agent_kit.evals.experiment_builder import DatasetExperimentBuilder
    from temporal_agent_kit.evals.suite_params import _decode_params, _fill_trial_uuid, _ParamRef
    from temporal_agent_kit.evals.datasets import (
        _LOAD_MANIFEST,
        _LOAD_TASK,
        _LoadedDatasetTask,
        _DatasetTaskRequest,
        DatasetInput,
        DatasetRef,
        Manifest,
        TaskEntry,
    )
    from temporal_agent_kit.evals.trial_usage import PRICE_USAGE_ACTIVITY, ModelTokens
    from temporal_agent_kit.plugin import AgentKitPlugin


_DATASET_COMMIT = "a" * 40
_DATASET_URI = f"github://example/evals@{_DATASET_COMMIT}"


MODEL = "gpt-4o-mini"
CALL_USAGE = TokenUsage(input_tokens=1_000, cached_tokens=200, output_tokens=500)


class Settings(BaseModel):
    suffix: str
    reject: str | None = None
    sandbox_id: str | None = None


class Request(BaseModel):
    """The text to echo."""

    model_config = ConfigDict(extra="forbid")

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
class ExperimentTestEvals(EvalSuite):
    checks = (Check(count_replies, criterion=Custom(lambda count: count > 0, description="Agent replied")),)
    observations = (reply_text,)


@agent.eval_suite_defn(name="ExperimentTestEvals")
class AlternateEvals(EvalSuite):
    checks = (Check(count_replies, criterion=AtMost(0)),)


@agent.evaluator_defn
async def slow_reply_text(evaluation: EvaluatorInput) -> EvaluatorResult[str]:
    """Hold the suite for a minute, long enough to stop the experiment while it scores."""
    await workflow.sleep(60)
    return EvaluatorResult(
        status="completed", value=evaluation.turn_events.source_events.reply_text
    )


@agent.eval_suite_defn
class SlowExperimentEvals(EvalSuite):
    observations = (slow_reply_text,)


@agent.activity_evaluator_defn
async def reply_json(evaluation: EvaluatorInput) -> EvaluatorResult[JsonValue]:
    text = evaluation.turn_events.source_events.reply_text
    return EvaluatorResult(status="completed", value={"text": text})


class ReplyLimit(EvalSuiteParams):
    max_replies: StrictInt = 0
    suffix: str = "!"


class ReplyParams(ReplyLimit):
    expected_json: JsonValue = {"text": "default!"}


def has_suffix(text: str, params: ReplyParams) -> bool:
    return text.endswith(params.suffix)


@agent.eval_suite_defn
class ParameterizedEvals(EvalSuite[ReplyParams]):
    checks = (
        Check(count_replies, criterion=AtMost(ReplyParams.max_replies)),
        Check(reply_json, criterion=Equals(ReplyParams.expected_json)),
        Check(reply_text, criterion=Custom(has_suffix, description="Checks the reply suffix")),
    )


class RequiredParams(EvalSuiteParams):
    expected_json: JsonValue


@agent.eval_suite_defn
class RequiredEvals(EvalSuite[RequiredParams]):
    checks = (Check(reply_json, criterion=Equals(RequiredParams.expected_json)),)


class RoundTripParams(EvalSuiteParams):
    expected_json: Json[JsonValue]
    as_of: date = Field(strict=True)
    max_replies: int | None = None


@agent.eval_suite_defn
class RoundTripEvals(EvalSuite[RoundTripParams]):
    checks = (
        # Ill-typed on purpose: a type checker rejects it, and the tests use it to cover the
        # runtime fallback for a None limit.
        Check(count_replies, criterion=AtMost(RoundTripParams.max_replies)),  # pyright: ignore[reportArgumentType]
        Check(reply_json, criterion=Equals(RoundTripParams.expected_json)),
    )


class SandboxParams(EvalSuiteParams):
    sandbox_id: str = TRIAL_UUID
    labels: list[str] = []


@agent.evaluator_defn
async def inline_trial_uuid(evaluation: EvaluatorInput) -> EvaluatorResult[str]:
    return EvaluatorResult(status="completed", value=evaluation.trial_uuid)


@agent.activity_evaluator_defn
async def activity_trial_uuid(evaluation: EvaluatorInput) -> EvaluatorResult[str]:
    return EvaluatorResult(status="completed", value=evaluation.trial_uuid)


def replied_in_sandbox(text: str, params: SandboxParams) -> bool:
    return text.endswith(params.sandbox_id)


@agent.eval_suite_defn
class SandboxEvals(EvalSuite[SandboxParams]):
    checks = (
        Check(
            reply_text,
            criterion=Custom(replied_in_sandbox, description="Replied with the trial's sandbox ID"),
        ),
        Check(inline_trial_uuid, criterion=Equals(SandboxParams.sandbox_id)),
        Check(activity_trial_uuid, criterion=Equals(SandboxParams.sandbox_id)),
    )


def _input(**overrides) -> AgentExperimentInput:
    return AgentExperimentInput.model_validate(
        {
            "agent": "ExperimentTestAgent",
            "agent_task_queue": "experiment-agents",
            "default_eval_suite": "ExperimentTestEvals",
            "tasks": [{"id": "alpha", "handler": "reply", "payload": {"text": "alpha"}}],
            "variants": [{"id": "default"}],
            **overrides,
        }
    )


# One time-skipping server and its workers for the whole module: starting a server takes about a
# second. Every test that uses it runs on the module's event loop.
@pytest_asyncio.fixture(scope="module", loop_scope="module")
async def experiment_env():
    async with await WorkflowEnvironment.start_time_skipping(
        plugins=[
            AgentKitPlugin(
                evaluators=[
                    *ExperimentTestEvals.evaluators,
                    *SlowExperimentEvals.evaluators,
                    *ParameterizedEvals.evaluators,
                    *SandboxEvals.evaluators,
                ]
            )
        ]
    ) as env:
        client = env.client
        async with (
            Worker(
                client,
                task_queue="experiment-agents",
                workflows=[ExperimentTestAgent],
                workflow_runner=UnsandboxedWorkflowRunner(),
            ),
            Worker(
                client,
                task_queue="experiments",
                workflow_runner=UnsandboxedWorkflowRunner(),
                workflows=[
                    AgentExperiment,
                    ExperimentTestEvals,
                    SlowExperimentEvals,
                    ParameterizedEvals,
                    RoundTripEvals,
                    SandboxEvals,
                ],
            ),
        ):
            yield client


def _types(events: list[ExperimentEvent]) -> list[tuple[str, int | None]]:
    return [
        (event.event.type, getattr(getattr(event.event, "trial", None), "index", None))
        for event in events
    ]


async def _read_events(
    client, workflow_id: str, *, until: int | None = None, of_type: str | None = None
) -> list[ExperimentEvent]:
    """The experiment's events: all of them once it has closed, or, while it runs, those up to
    the ``until``-th event of type ``of_type``."""
    events: list[ExperimentEvent] = []
    stream = WorkflowStreamClient.create(client, workflow_id)
    async with asyncio.timeout(20):
        async for item in stream.subscribe(
            EXPERIMENT_EVENTS_TOPIC, result_type=ExperimentEvent, poll_cooldown=timedelta(0)
        ):
            events.append(item.data)
            if until is not None and sum(e.event.type == of_type for e in events) == until:
                break
    return events


def _waiting_tasks(count: int) -> list[ExperimentTask]:
    return [
        ExperimentTask(id=f"wait-{n}", handler="reply", payload={"text": "wait", "wait": True})
        for n in range(1, count + 1)
    ]


@pytest.mark.asyncio(loop_scope="module")
async def test_experiment_applies_typed_task_params_and_records_resolved_criteria(experiment_env):
    request = (
        ExperimentBuilder(
            agent="ExperimentTestAgent",
            agent_task_queue="experiment-agents",
            default_eval_suite=ParameterizedEvals,
        )
        .variant(AgentVariant(id="default"))
        .task(
            "alpha",
            handler="reply",
            payload={"text": "alpha"},
            eval_params=ReplyParams(max_replies=1, expected_json={"text": "alpha!"}),
        )
        .task(
            "beta",
            handler="reply",
            payload={"text": "beta"},
            eval_params=ReplyParams(expected_json={"text": "beta!"}),
        )
        .build()
    )

    result = await experiment_env.execute_workflow(
        AgentExperiment.run, request, id="task-params", task_queue="experiments"
    )

    alpha, beta = result.trials
    assert isinstance(alpha.outcome, TrialScored)
    assert isinstance(beta.outcome, TrialScored)
    first = alpha.outcome.result
    assert first.verdict == "pass"
    assert first.params == {"max_replies": 1, "suffix": "!", "expected_json": {"text": "alpha!"}}
    assert first.checks["count_replies"].criterion == AtMost(1)
    assert first.checks["reply_json"].criterion == Equals({"text": "alpha!"})
    assert first.checks["reply_json"].result.value == {"text": "alpha!"}
    assert first.checks["reply_text"].criterion.description == "Checks the reply suffix"
    second = beta.outcome.result
    assert second.verdict == "fail"
    assert second.checks["count_replies"].criterion == AtMost(0)
    assert second.checks["reply_json"].outcome is CheckOutcome.PASS

    standalone = await experiment_env.execute_workflow(
        ParameterizedEvals.run,
        EvalSuiteInput(source=first.source),
        id="standalone-defaults",
        task_queue="experiments",
    )
    assert standalone.params == {
        "max_replies": 0,
        "suffix": "!",
        "expected_json": {"text": "default!"},
    }
    assert standalone.checks["reply_json"].outcome is CheckOutcome.FAIL


@pytest.mark.asyncio(loop_scope="module")
async def test_typed_params_round_trip_in_experiment_and_standalone_suite(experiment_env):
    params = RoundTripParams(
        expected_json='{"text": "alpha!"}', as_of=date(2026, 4, 18), max_replies=1
    )
    request = (
        ExperimentBuilder(
            agent="ExperimentTestAgent",
            agent_task_queue="experiment-agents",
            default_eval_suite=RoundTripEvals,
        )
        .variant(AgentVariant(id="default"))
        .task("alpha", handler="reply", payload={"text": "alpha"}, eval_params=params)
        .build()
    )
    experiment = await experiment_env.execute_workflow(
        AgentExperiment.run, request, id="round-trip-params", task_queue="experiments"
    )
    [trial] = experiment.trials
    assert isinstance(trial.outcome, TrialScored)
    scored = trial.outcome.result
    standalone = await experiment_env.execute_workflow(
        RoundTripEvals.run,
        EvalSuiteInput.of(scored.source, params),
        id="standalone-round-trip-params",
        task_queue="experiments",
    )
    assert scored.verdict == standalone.verdict == "pass"
    assert scored.params == standalone.params == {
        "expected_json": {"text": "alpha!"},
        "as_of": "2026-04-18",
        "max_replies": 1,
    }
    expected = Equals({"text": "alpha!"})
    assert scored.checks["reply_json"].criterion == standalone.checks["reply_json"].criterion == expected


@pytest.mark.asyncio(loop_scope="module")
async def test_each_trial_shares_its_own_id_with_its_agent_suite_params_and_evaluators(
    experiment_env,
):
    request = (
        ExperimentBuilder(
            agent="ExperimentTestAgent",
            agent_task_queue="experiment-agents",
            default_eval_suite=SandboxEvals,
            repetitions=2,
        )
        .variant(AgentVariant(id="default", start_data={"suffix": TRIAL_UUID}))
        .task(
            "alpha",
            handler="reply",
            payload={"text": "alpha"},
            eval_params=SandboxParams(labels=[TRIAL_UUID, "fixed"]),
        )
        .build()
    )
    experiment = await experiment_env.execute_workflow(
        AgentExperiment.run, request, id="trial-ids", task_queue="experiments"
    )

    trial_uuids = [row.trial.trial_uuid for row in experiment.trials]
    assert len(set(trial_uuids)) == 2
    for row in experiment.trials:
        assert isinstance(row.outcome, TrialScored)
        # The agent's reply ends with the ID it was started with, both evaluators receive the
        # same ID, and the suite's params hold it.
        checks = row.outcome.result.checks
        assert {name: check.outcome for name, check in checks.items()} == {
            "reply_text": CheckOutcome.PASS,
            "inline_trial_uuid": CheckOutcome.PASS,
            "activity_trial_uuid": CheckOutcome.PASS,
        }
        assert checks["activity_trial_uuid"].result.value == row.trial.trial_uuid
        assert row.outcome.result.params == {
            "sandbox_id": row.trial.trial_uuid,
            "labels": [row.trial.trial_uuid, "fixed"],
        }
    # The recorded input keeps the placeholder.
    assert request.variants[0].start_data == {"suffix": TRIAL_UUID}


@pytest.mark.asyncio(loop_scope="module")
async def test_a_suite_outside_an_experiment_generates_one_trial_uuid_for_params_and_evaluators(
    experiment_env,
):
    experiment = await experiment_env.execute_workflow(
        AgentExperiment.run,
        _input(default_eval_suite="ExperimentTestEvals"),
        id="standalone-trial-id-source",
        task_queue="experiments",
    )
    [row] = experiment.trials
    assert isinstance(row.outcome, TrialScored)

    standalone = await experiment_env.execute_workflow(
        SandboxEvals.run,
        EvalSuiteInput(source=row.outcome.result.source),
        id="standalone-trial-id",
        task_queue="experiments",
    )

    trial_uuid = standalone.params["sandbox_id"]
    assert isinstance(trial_uuid, str) and trial_uuid not in (TRIAL_UUID, row.trial.trial_uuid)
    assert standalone.checks["inline_trial_uuid"].result.value == trial_uuid
    assert standalone.checks["activity_trial_uuid"].result.value == trial_uuid


def test_trial_uuid_fills_only_whole_string_values():
    value = {
        "id": TRIAL_UUID,
        "nested": [TRIAL_UUID, {"deep": TRIAL_UUID}],
        "prefixed": f"x-{TRIAL_UUID}",
    }
    assert _fill_trial_uuid(value, "u") == {
        "id": "u",
        "nested": ["u", {"deep": "u"}],
        "prefixed": f"x-{TRIAL_UUID}",
    }


@pytest.mark.parametrize(
    ("default_suite", "first_task_suite"),
    [
        (ExperimentTestEvals, {}),
        (None, {"eval_suite": ExperimentTestEvals}),
    ],
    ids=["default-with-override", "per-task-only"],
)
@pytest.mark.asyncio(loop_scope="module")
async def test_experiment_runs_the_suite_selected_by_each_task(
    experiment_env, default_suite, first_task_suite
):
    request = (
        ExperimentBuilder(
            agent="ExperimentTestAgent",
            agent_task_queue="experiment-agents",
            default_eval_suite=default_suite,
        )
        .variant(AgentVariant(id="default"))
        .task("alpha", handler="reply", payload={"text": "alpha"}, **first_task_suite)
        .task(
            "beta",
            handler="reply",
            payload={"text": "beta"},
            eval_suite=ParameterizedEvals,
            eval_params=ReplyParams(expected_json={"text": "beta!"}),
        )
        .build()
    )

    handle = await experiment_env.start_workflow(
        AgentExperiment.run, request, id="task-suites", task_queue="experiments"
    )
    alpha, beta = (await handle.result()).trials
    summary = await (await handle.describe()).memo_value(
        EXPERIMENT_MEMO, type_hint=ExperimentSummary
    )
    assert summary.eval_suite is None
    assert isinstance(alpha.outcome, TrialScored)
    assert isinstance(beta.outcome, TrialScored)
    assert set(alpha.outcome.result.checks) == {"count_replies"}
    assert alpha.outcome.result.observations["reply_text"].value == "alpha!"
    assert beta.outcome.result.checks["reply_json"].criterion == Equals({"text": "beta!"})


@agent.eval_suite_defn
class RemoteQueueEvals(EvalSuite):
    checks = (Check(count_replies, criterion=AtMost(1)),)


@pytest.mark.asyncio(loop_scope="module")
async def test_a_suite_runs_on_the_task_queue_its_worker_polls(experiment_env):
    request = (
        ExperimentBuilder(
            agent="ExperimentTestAgent",
            agent_task_queue="experiment-agents",
            default_eval_suite=ExperimentTestEvals,
        )
        .eval_suite(RemoteQueueEvals, task_queue="remote-evals")
        .variant(AgentVariant(id="default"))
        .task("alpha", handler="reply", payload={"text": "alpha"})
        .task("beta", handler="reply", payload={"text": "beta"}, eval_suite=RemoteQueueEvals)
        .build()
    )
    assert request.eval_task_queues == {"RemoteQueueEvals": "remote-evals"}

    # Only this worker knows RemoteQueueEvals, so its trial scores only if it runs here.
    async with Worker(
        experiment_env,
        task_queue="remote-evals",
        workflows=[RemoteQueueEvals],
        workflow_runner=UnsandboxedWorkflowRunner(),
    ):
        result = await experiment_env.execute_workflow(
            AgentExperiment.run, request, id="remote-suite", task_queue="experiments"
        )

    alpha, beta = result.trials
    assert isinstance(alpha.outcome, TrialScored)
    assert isinstance(beta.outcome, TrialScored)
    evals = {
        trial.trial.task_id: await experiment_env.get_workflow_handle(
            trial.outcome.eval.workflow_id, run_id=trial.outcome.eval.run_id
        ).describe()
        for trial in (alpha, beta)
        if isinstance(trial.outcome, TrialScored)
    }
    assert {task: run.task_queue for task, run in evals.items()} == {
        "alpha": "experiments",
        "beta": "remote-evals",
    }


@pytest.mark.parametrize(
    ("task_suite", "expected"),
    [
        pytest.param(None, "default-queue", id="default-suite"),
        pytest.param("ExperimentTestEvals", "default-queue", id="default-suite-by-name"),
        pytest.param("ParameterizedEvals", "listed-queue", id="listed-suite"),
        pytest.param("RoundTripEvals", None, id="unlisted-suite"),
    ],
)
def test_each_suite_runs_on_its_listed_queue_or_the_experiments(task_suite, expected):
    request = _input(
        default_eval_task_queue="default-queue",
        eval_task_queues={"ParameterizedEvals": "listed-queue"},
        tasks=[
            ExperimentTask(id="alpha", handler="reply", payload={}, eval_suite=task_suite),
            ExperimentTask(id="beta", handler="reply", payload={}, eval_suite="ParameterizedEvals"),
        ],
    )

    assert request.eval_task_queue(request.tasks[0]) == expected


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        pytest.param(
            {"eval_task_queues": {"Unused": "queue"}},
            "eval_task_queues names suites no task uses: Unused",
            id="unused-suite",
        ),
        pytest.param(
            {
                "default_eval_suite": None,
                "default_eval_task_queue": "queue",
                "tasks": [
                    ExperimentTask(id="alpha", handler="reply", payload={}, eval_suite="Evals")
                ],
            },
            "default_eval_task_queue requires a default_eval_suite",
            id="queue-without-default",
        ),
    ],
)
def test_task_queues_must_name_suites_in_use(overrides, message):
    with pytest.raises(ValidationError, match=message):
        _input(**overrides)


def test_builder_rejects_a_queue_for_a_suite_no_task_uses():
    builder = (
        ExperimentBuilder(
            agent="ExperimentTestAgent",
            agent_task_queue="experiment-agents",
            default_eval_suite=ExperimentTestEvals,
        )
        .eval_suite(RemoteQueueEvals, task_queue="remote-evals")
        .variant(AgentVariant(id="default"))
        .task("alpha", handler="reply", payload={})
    )
    with pytest.raises(ValueError, match="RemoteQueueEvals has a task queue but no task uses it"):
        builder.build()
    with pytest.raises(ValueError, match="set default_eval_task_queue instead"):
        builder.eval_suite(ExperimentTestEvals, task_queue="elsewhere")


@pytest.mark.parametrize(
    ("suite", "params", "error_type", "reason"),
    [
        pytest.param(
            "ParameterizedEvals",
            {"max_replise": 2},
            "InvalidEvalParams",
            "max_replise",
            id="unknown-param",
        ),
        pytest.param(
            "ParameterizedEvals",
            {"max_replies": True},
            "InvalidEvalParams",
            "max_replies",
            id="boolean-for-number",
        ),
        pytest.param(
            "ParameterizedEvals",
            {"max_replies": "2"},
            "InvalidEvalParams",
            "max_replies",
            id="string-for-number",
        ),
        pytest.param(
            "RoundTripEvals",
            {"expected_json": '{"text": "alpha!"}', "as_of": "2026-04-18"},
            "InvalidEvalCriterion",
            "Check 'count_replies': AtMost requires a numeric threshold",
            id="param-incompatible-with-criterion",
        ),
    ],
)
@pytest.mark.asyncio(loop_scope="module")
async def test_suite_rejects_invalid_wire_params_and_records_source(
    experiment_env, suite, params, error_type, reason
):
    request = _input(
        default_eval_suite=suite,
        tasks=[
            ExperimentTask(
                id="alpha",
                handler="reply",
                payload={"text": "alpha"},
                eval_params=params,
            )
        ],
    )
    result = await experiment_env.execute_workflow(
        AgentExperiment.run, request, id="bad-eval-params", task_queue="experiments"
    )

    [trial] = result.trials
    assert isinstance(trial.outcome, TrialEvalFailed)
    assert trial.outcome.error.startswith(f"{error_type}:")
    assert reason in trial.outcome.error
    assert trial.outcome.eval is not None
    handle = experiment_env.get_workflow_handle(
        trial.outcome.eval.workflow_id, run_id=trial.outcome.eval.run_id
    )
    run = await handle.describe()
    assert await run.memo_value(EVAL_SOURCE_MEMO, type_hint=AgentTurn) == AgentTurn(
        workflow_id=trial.outcome.agent.workflow_id,
        run_id=trial.outcome.agent.run_id,
        turn_number=1,
    )
    assert not any(
        event.HasField("activity_task_scheduled_event_attributes")
        for event in (await handle.fetch_history()).events
    )


@pytest.mark.asyncio(loop_scope="module")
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
        (row.trial.task_id, row.trial.variant_id, row.trial.repetition) for row in result.trials
    ] == list(product(("alpha", "beta"), ("default", "variant"), (1, 2)))
    assert [row.trial.index for row in result.trials] == list(range(1, 9))
    scored = [row.outcome for row in result.trials]
    assert all(isinstance(outcome, TrialScored) for outcome in scored)
    assert len({outcome.agent.workflow_id for outcome in scored}) == 8
    assert len({outcome.eval.workflow_id for outcome in scored}) == 8
    assert result.stop is None
    history = await handle.fetch_history()
    # Trials start repetition first, then task, then variant; IDs keep the matrix position.
    agent_starts = [
        attrs.workflow_id
        for event in history.events
        if event.HasField("start_child_workflow_execution_initiated_event_attributes")
        and (
            attrs := event.start_child_workflow_execution_initiated_event_attributes
        ).workflow_type.name
        == "ExperimentTestAgent"
    ]
    assert [int(workflow_id.split("/")[-2]) for workflow_id in agent_starts] == [
        1,
        3,
        5,
        7,
        2,
        4,
        6,
        8,
    ]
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
        outcome = row.outcome
        assert isinstance(outcome, TrialScored)
        assert outcome.result.source == AgentTurn(
            workflow_id=outcome.agent.workflow_id, run_id=outcome.agent.run_id, turn_number=1
        )
        assert outcome.usage_error is None
        (usage,) = outcome.usage.models
        assert (usage.model, usage.calls, usage.unreported_calls) == (MODEL, 1, 0)
        assert (usage.input_tokens, usage.cached_tokens, usage.output_tokens) == (1_000, 200, 500)
        assert usage.cost_usd == pytest.approx(0.000435)
        assert outcome.usage.pricing.startswith("genai-prices ")
        reply_check = outcome.result.checks["count_replies"]
        if (row.trial.task_id, row.trial.variant_id) == ("beta", "variant"):
            assert reply_check.result.value == 0
            assert reply_check.outcome is CheckOutcome.FAIL
            assert outcome.result.verdict == "fail"
        else:
            suffix = "?" if row.trial.variant_id == "variant" else "!"
            assert reply_check.result.value == 1
            assert reply_check.outcome is CheckOutcome.PASS
            assert outcome.result.observations["reply_text"].value == row.trial.task_id + suffix
            assert outcome.result.verdict == "pass"
        assert (
            child_completed[outcome.agent.workflow_id]
            < child_start_requested[outcome.eval.workflow_id]
        )

    await Replayer(
        workflows=[AgentExperiment], data_converter=client.data_converter
    ).replay_workflow(history)
    # The workers run unsandboxed for speed. Replaying in the sandbox, the Replayer's default,
    # still checks the experiment, a suite, and an agent for code that is unsafe in a workflow.
    first = scored[0]
    assert isinstance(first, TrialScored)
    for workflow_class, execution in (
        (ExperimentTestEvals, first.eval),
        (ExperimentTestAgent, first.agent),
    ):
        trial_history = await client.get_workflow_handle(
            execution.workflow_id, run_id=execution.run_id
        ).fetch_history()
        await Replayer(
            workflows=[workflow_class], data_converter=client.data_converter
        ).replay_workflow(trial_history)


@pytest.mark.asyncio(loop_scope="module")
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


@pytest.mark.asyncio(loop_scope="module")
async def test_pricing_failure_is_recorded_without_failing_the_trial_or_its_scores(
    experiment_env, monkeypatch
):
    client = experiment_env
    monkeypatch.setattr(plugin_module, "price_usage", _unpriceable_usage)
    async with Worker(
        client,
        task_queue="experiments-without-usage",
        workflows=[AgentExperiment, ExperimentTestEvals],
        workflow_runner=UnsandboxedWorkflowRunner(),
    ):
        (trial,) = (
            await client.execute_workflow(
                AgentExperiment.run,
                _input(),
                id="usage-failure",
                task_queue="experiments-without-usage",
            )
        ).trials

    outcome = trial.outcome
    assert isinstance(outcome, TrialScored)
    assert outcome.usage is None
    assert outcome.usage_error == "PricingUnavailable: prices unavailable"
    assert outcome.result.verdict == "pass"
    (totals,) = outcome.result.usage
    assert (totals.model, totals.calls, totals.input_tokens) == (MODEL, 1, 1_000)


@pytest.mark.parametrize(
    ("overrides", "expected"),
    [({}, False), ({"stream_model_deltas": True}, True)],
    ids=["off_by_default", "turned_on"],
)
@pytest.mark.asyncio(loop_scope="module")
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
        and (
            attrs := event.start_child_workflow_execution_initiated_event_attributes
        ).workflow_type.name
        == "ExperimentTestAgent"
    ]
    assert agent_config["stream_model_deltas"] is expected


@pytest.mark.asyncio(loop_scope="module")
async def test_rejection_and_turn_timeout_have_no_scores(experiment_env):
    client = experiment_env
    request = _input(
        tasks=[
            ExperimentTask(id="bad-handler", handler="missing", payload={}),
            ExperimentTask(id="stalled", handler="reply", payload={"text": "test", "wait": True}),
        ],
        trial_timeout_seconds=2,
    )
    rejected, stalled = (
        row.outcome
        for row in (
            await client.execute_workflow(
                AgentExperiment.run, request, id="failures", task_queue="experiments"
            )
        ).trials
    )
    assert isinstance(rejected, TrialAgentFailed)
    assert rejected.error.startswith("UnknownFunction: Unknown function 'missing'.")
    agent = client.get_workflow_handle(rejected.agent.workflow_id, run_id=rejected.agent.run_id)
    assert (await agent.describe()).status == WorkflowExecutionStatus.FAILED
    assert isinstance(stalled, TrialAgentFailed)
    assert stalled.agent is not None
    assert "timeout" in stalled.error


@pytest.mark.asyncio(loop_scope="module")
async def test_a_suite_past_the_trial_timeout_fails_the_eval_but_not_the_agent(experiment_env):
    client = experiment_env
    (trial,) = (
        await client.execute_workflow(
            AgentExperiment.run,
            _input(default_eval_suite="SlowExperimentEvals", trial_timeout_seconds=2),
            id="eval-timeout",
            task_queue="experiments",
        )
    ).trials

    outcome = trial.outcome
    assert isinstance(outcome, TrialEvalFailed)
    assert outcome.eval is not None
    assert outcome.error == "Trial exceeded its 2s timeout"
    agent = client.get_workflow_handle(outcome.agent.workflow_id, run_id=outcome.agent.run_id)
    assert (await agent.describe()).status == WorkflowExecutionStatus.COMPLETED


@pytest.mark.asyncio(loop_scope="module")
async def test_invalid_start_data_is_attributed_to_its_variant(experiment_env):
    client = experiment_env
    request = _input(
        tasks=[ExperimentTask(id="check-init", handler="reply", payload={"text": "hello"})],
        variants=[
            AgentVariant(id="default"),
            AgentVariant(id="invalid", start_data={}),
        ],
    )
    baseline, invalid = (
        row.outcome
        for row in (
            await client.execute_workflow(
                AgentExperiment.run, request, id="start-data", task_queue="experiments"
            )
        ).trials
    )
    assert isinstance(baseline, TrialScored)
    assert baseline.result.checks["count_replies"].result.value == 1
    assert isinstance(invalid, TrialAgentFailed)
    assert invalid.agent is not None
    assert invalid.error.startswith(
        "InvalidAgentInput: ExperimentTestAgent was started with an invalid Settings:"
    )
    assert "suffix" in invalid.error


def test_dataset_builder_records_handler_schema_without_reading_the_dataset():
    ref = DatasetRef(_DATASET_URI)
    request = (
        ExperimentBuilder.from_dataset(
            ref,
            agent=ExperimentTestAgent,
            agent_task_queue="experiment-agents",
            handler=ExperimentTestAgent.reply,
        )
        .variant(AgentVariant(id="default"))
        .build()
    )

    assert request.dataset is not None
    assert request.dataset.ref == ref
    assert request.dataset.handler == "reply"
    assert request.dataset.instruction_field == "text"
    assert request.dataset.payload_schema == Request.model_json_schema()
    assert "tasks" not in request.model_dump(mode="json")


def test_dataset_builder_rejects_a_method_that_is_not_an_accepted_handler():
    builder = ExperimentBuilder.from_dataset(
        DatasetRef(_DATASET_URI),
        agent=ExperimentTestAgent,
        agent_task_queue="experiment-agents",
        handler=ExperimentTestAgent.run,  # type: ignore[attr-defined]
    ).variant(AgentVariant(id="default"))

    with pytest.raises(TypeError, match="is not an accepted handler"):
        builder.build()


@pytest.mark.parametrize("phase", ["manifest", "task"])
@pytest.mark.asyncio(loop_scope="module")
async def test_dataset_stop_is_accepted_during_either_load(experiment_env, phase):
    entered = asyncio.Event()
    release = asyncio.Event()
    ref = DatasetRef(_DATASET_URI)
    manifest = Manifest(
        name="support",
        version="1",
        default_eval_suite="ExperimentTestEvals",
        tasks=[TaskEntry(id="alpha", digest="alpha-digest")],
        digest="manifest-digest",
    )

    @activity.defn(name=_LOAD_MANIFEST)
    async def load_manifest(dataset: DatasetInput) -> Manifest:
        assert dataset.ref == ref
        if phase == "manifest":
            entered.set()
            await release.wait()
        return manifest

    @activity.defn(name=_LOAD_TASK)
    async def load_task(request: _DatasetTaskRequest) -> _LoadedDatasetTask:
        assert request.entry == manifest.tasks[0]
        assert phase == "task"
        entered.set()
        await release.wait()
        return _LoadedDatasetTask(
            payload={"text": "hello"},
            eval_suite="ExperimentTestEvals",
            task_setup=TaskSetup(
                sandbox=SandboxSetup(lifetime=timedelta(seconds=15)),
                agent=AgentSetup(timeout=timedelta(seconds=5)),
            ),
            grading_timeout=timedelta(seconds=5),
        )

    experiment = (
        ExperimentBuilder.from_dataset(
            ref,
            agent=ExperimentTestAgent,
            agent_task_queue="experiment-agents",
            handler=ExperimentTestAgent.reply,
        )
        .variant(AgentVariant(id="default"))
        .build()
    )

    async with Worker(
        experiment_env,
        task_queue="dataset-experiments",
        workflows=[AgentExperiment, ExperimentTestEvals],
        activities=[load_manifest, load_task],
    ):
        handle = await experiment_env.start_workflow(
            AgentExperiment.run,
            experiment,
            id=f"stop-dataset-{phase}",
            task_queue="dataset-experiments",
        )
        try:
            await asyncio.wait_for(entered.wait(), timeout=15)
            ack = await asyncio.wait_for(
                handle.execute_update(
                    AgentExperiment.stop_experiment, StopExperimentRequest(reason="stop now")
                ),
                timeout=10,
            )
            assert ack.in_flight == (1 if phase == "task" else 0)
            assert not ack.already_stopping
        finally:
            release.set()
        result = await asyncio.wait_for(handle.result(), timeout=15)

    assert result.stop is not None and result.stop.reason == "stop now"
    if phase == "manifest":
        assert result.dataset is None
        assert result.trials == []
    else:
        assert result.dataset is not None and result.dataset.digest == manifest.digest
        [trial] = result.trials
        assert isinstance(trial.outcome, TrialNotRun)


@agent.eval_suite_defn(task="support/alpha")
class NamedDatasetEvals(EvalSuite):
    observations = (count_replies,)


def _write_dataset(root, *, broken: bool = False) -> None:
    (root / "dataset.toml").write_text(
        '[dataset]\nname = "support-regressions"\nversion = "1"\n'
        '[eval]\ndefault_suite = "ExperimentTestEvals"\n'
        '[[tasks]]\nname = "support/beta"\n[[tasks]]\nname = "support/alpha"\n'
    )
    for name in ("alpha", "beta"):
        folder = root / name
        workspace = folder / "environment"
        workspace.mkdir(parents=True)
        (workspace / "Dockerfile").write_text("FROM scratch\n")
        (workspace / "service").mkdir()
        (workspace / "service" / "Dockerfile").write_text("FROM scratch\n")
        (workspace / "docker-compose.yaml").write_text(
            'services:\n  main:\n    build: "."\n  sidecar:\n    build: "./service"\n'
        )
        (folder / "instruction.md").write_text(name)
        (folder / "task.toml").write_text(
            f'[task]\nname = "support/{name}"\n'
            '[environment]\ncpus = 2\nbuild_timeout_sec = 10\nallow_internet = true\n'
            f'[agent]\ntimeout_sec = {20 if name == "beta" else 40}\nnetwork_mode = "no-network"\n'
            f'[verifier]\ntimeout_sec = {30 if name == "beta" else 60}\nenvironment_mode = "separate"\n'
        )
    if broken:
        duplicate = root / "nested" / "beta"
        duplicate.mkdir(parents=True)
        (duplicate / "instruction.md").write_text("Duplicate task ID")
        invalid = root / "gamma"
        invalid.mkdir()
        (invalid / "instruction.md").write_text("Invalid agent setup")
        (invalid / "task.toml").write_text("[agent]\nunrecognized_setting = true\n")
        with (root / "dataset.toml").open("a") as file:
            file.write('[[tasks]]\nname = "support/gamma"\n[[tasks]]\nname = "support/missing"\n')
        (root / "alpha" / "task.toml").write_text('[eval]\nsuite = "MissingEvals"\n')
    else:
        with (root / "beta" / "task.toml").open("a") as file:
            file.write(
                '[eval]\nsuite = "ParameterizedEvals"\n'
                '[eval.params]\nmax_replies = 1\nexpected_json = {text = "beta!"}\n'
            )


@pytest.fixture
def github_dataset_loader(tmp_path, monkeypatch):
    monkeypatch.setattr(dataset_folders, "_download_archive", lambda *_: tmp_path.resolve())
    return dataset_folders.GitHubDatasetLoader()


def _dataset_experiment(dataset_uri=_DATASET_URI, **mapping) -> DatasetExperimentBuilder:
    return ExperimentBuilder.from_dataset(
        DatasetRef(dataset_uri),
        agent=ExperimentTestAgent,
        agent_task_queue="experiment-agents",
        handler=ExperimentTestAgent.reply,
        **mapping,
    )


@pytest.mark.asyncio(loop_scope="module")
async def test_dataset_passes_task_setup_and_uses_the_registered_suites(
    experiment_env, tmp_path, github_dataset_loader
):
    _write_dataset(tmp_path)
    builder = _dataset_experiment()
    for variant in ("left", "right"):
        builder.variant(AgentVariant(
            id=variant, start_data={"suffix": "!", "sandbox_id": TRIAL_UUID}
        ))
    async with Worker(
        experiment_env,
        task_queue="dataset-experiments",
        workflows=[ExperimentTestEvals, NamedDatasetEvals, ParameterizedEvals],
        plugins=[AgentKitPlugin(dataset_loader=github_dataset_loader)],
    ):
        handle = await experiment_env.start_workflow(
            AgentExperiment.run, builder.build(), id="dataset-variants", task_queue="dataset-experiments",
        )
        result = await handle.result()
    assert result.dataset is not None
    assert (result.dataset.name, result.dataset.version) == ("support-regressions", _DATASET_COMMIT)
    summary = await (await handle.describe()).memo_value(EXPERIMENT_MEMO, type_hint=ExperimentSummary)
    assert summary.dataset == result.dataset
    assert [
        (trial.trial.task_id, trial.trial.variant_id) for trial in result.trials
    ] == [("beta", "left"), ("beta", "right"), ("alpha", "left"), ("alpha", "right")]
    beta, _, alpha, _ = [trial.outcome for trial in result.trials]
    assert isinstance(beta, TrialScored)
    assert beta.result.checks["reply_json"].criterion == Equals({"text": "beta!"})
    assert isinstance(alpha, TrialScored)
    suite = experiment_env.get_workflow_handle(alpha.eval.workflow_id, run_id=alpha.eval.run_id)
    assert (await suite.describe()).workflow_type == "NamedDatasetEvals"
    alpha_eval_started = (await suite.fetch_history()).events[0].workflow_execution_started_event_attributes
    assert alpha_eval_started.workflow_execution_timeout.ToTimedelta() == timedelta(seconds=60)
    alpha_agent = experiment_env.get_workflow_handle(alpha.agent.workflow_id, run_id=alpha.agent.run_id)
    alpha_started = (await alpha_agent.fetch_history()).events[0].workflow_execution_started_event_attributes
    assert alpha_started.workflow_execution_timeout.ToTimedelta() == timedelta(seconds=55)
    child = experiment_env.get_workflow_handle(beta.agent.workflow_id, run_id=beta.agent.run_id)
    started = (await child.fetch_history()).events[0].workflow_execution_started_event_attributes
    config, data = await experiment_env.data_converter.decode(
        started.input.payloads, type_hints=[AgentConfig, Settings]
    )
    assert data == Settings(suffix="!", sandbox_id=result.trials[0].trial.trial_uuid)
    assert started.workflow_execution_timeout.ToTimedelta() == timedelta(seconds=35)
    beta_eval = experiment_env.get_workflow_handle(beta.eval.workflow_id, run_id=beta.eval.run_id)
    beta_eval_started = (await beta_eval.fetch_history()).events[0].workflow_execution_started_event_attributes
    assert beta_eval_started.workflow_execution_timeout.ToTimedelta() == timedelta(seconds=30)
    [eval_input] = await experiment_env.data_converter.decode(
        beta_eval_started.input.payloads, type_hints=[EvalSuiteInput]
    )
    assert eval_input.trial_uuid == data.sandbox_id
    setup = config.task_setup
    assert setup is not None
    assert setup.agent.timeout == timedelta(seconds=20)
    assert setup.sandbox.start_timeout == timedelta(seconds=10)
    assert setup.sandbox.lifetime == timedelta(seconds=65)
    assert setup.sandbox.cpus == 2
    assert setup.sandbox.network.network_mode == "no-network"
    assert setup.sandbox.network.allow_internet is None
    assert setup.sandbox.compose is not None
    assert setup.sandbox.compose.file == "docker-compose.yaml"
    assert setup.sandbox.build_context is not None
    assert setup.sandbox.build_context.dataset_uri == _DATASET_URI
    assert setup.sandbox.build_context.task_id == "beta"


@pytest.mark.asyncio(loop_scope="module")
async def test_dataset_trial_rejects_an_edit_to_a_local_task(experiment_env, tmp_path):
    _write_dataset(tmp_path)

    class EditAfterPreflight(FolderDatasetLoader):
        def __init__(self) -> None:
            self._beta_reads = 0

        async def load_task(self, ref, task_id):
            if task_id == "beta":
                self._beta_reads += 1
                if self._beta_reads == 2:
                    (tmp_path / "beta" / "instruction.md").write_text("edited")
            return await super().load_task(ref, task_id)

    request = _dataset_experiment(dataset_uri=tmp_path.as_uri()).variant(AgentVariant(id="default")).build()
    async with Worker(
        experiment_env,
        task_queue="dataset-experiments",
        workflows=[ExperimentTestEvals, ParameterizedEvals],
        plugins=[AgentKitPlugin(dataset_loader=EditAfterPreflight())],
    ):
        result = await experiment_env.execute_workflow(
            AgentExperiment.run, request, id="dataset-edited-task", task_queue="dataset-experiments"
        )
    changed, unchanged = result.trials
    assert changed.trial.task_id == "beta"
    assert isinstance(changed.outcome, TrialAgentFailed)
    assert changed.outcome.agent is None
    assert "task digest changed" in changed.outcome.error
    assert isinstance(unchanged.outcome, TrialScored)


@pytest.mark.parametrize("suite_name", ["ExperimentTestEvals", "SlowExperimentEvals"])
@pytest.mark.asyncio(loop_scope="module")
async def test_dataset_has_separate_agent_and_grading_timeouts(experiment_env, tmp_path, suite_name):
    (tmp_path / "instruction.md").write_text("Wait for the timer.")
    (tmp_path / "task.toml").write_text(
        f'[eval]\nsuite = "{suite_name}"\n'
        '[agent]\ntimeout_sec = 1\n'
        '[verifier]\ntimeout_sec = 2\n'
    )
    request = (
        _dataset_experiment(dataset_uri=tmp_path.as_uri(), payload_defaults={"wait": True})
        .variant(AgentVariant(id="default")).build()
    )
    async with Worker(
        experiment_env,
        task_queue="dataset-experiments",
        workflows=[ExperimentTestEvals, SlowExperimentEvals],
        plugins=[AgentKitPlugin(
            dataset_loader=FolderDatasetLoader(),
            evaluators=SlowExperimentEvals.evaluators,
        )],
    ):
        result = await experiment_env.execute_workflow(
            AgentExperiment.run, request, id=f"dataset-timeouts-{suite_name}",
            task_queue="dataset-experiments",
        )
    [trial] = result.trials
    if suite_name == "ExperimentTestEvals":
        assert isinstance(trial.outcome, TrialScored)
        assert trial.outcome.result.checks["count_replies"].outcome == CheckOutcome.FAIL
    else:
        assert isinstance(trial.outcome, TrialEvalFailed)
        assert trial.outcome.eval is not None


@pytest.mark.parametrize("stage", ["validation", "pin"])
@pytest.mark.asyncio(loop_scope="module")
async def test_dataset_reports_task_errors_before_starting_an_agent(
    experiment_env, tmp_path, github_dataset_loader, stage
):
    _write_dataset(tmp_path, broken=stage == "validation")
    mapping = {"payload_defaults": {"unknown_input": True}} if stage == "validation" else {}
    request = _dataset_experiment(**mapping).variant(AgentVariant(id="default")).build()
    if stage == "pin":
        assert request.dataset is not None
        request.dataset = request.dataset.model_copy(
            update={"ref": DatasetRef(_DATASET_URI, digest="a" * 64)}
        )
    async with Worker(
        experiment_env,
        task_queue="dataset-experiments",
        workflows=[ExperimentTestEvals, ParameterizedEvals],
        plugins=[AgentKitPlugin(dataset_loader=github_dataset_loader)],
    ):
        handle = await experiment_env.start_workflow(
            AgentExperiment.run, request, id=f"dataset-error-{stage}", task_queue="dataset-experiments"
        )
        with pytest.raises(WorkflowFailureError) as failure:
            await handle.result()
    error = failure.value.cause.cause
    assert isinstance(error, ApplicationError) and error.non_retryable
    if stage == "validation":
        assert "beta: more than one task folder has this name" in error.message
        assert "gamma:" in error.message and "agent.unrecognized_setting" in error.message
        assert "missing: missing from the dataset" in error.message
        assert "alpha: Invalid handler payload:" in error.message
        assert "alpha: Eval suite 'MissingEvals' is not registered" in error.message
    else:
        assert "Manifest digest mismatch" in error.message
    assert not [event for event in (await handle.fetch_history()).events
                if event.HasField("start_child_workflow_execution_initiated_event_attributes")]


@pytest.mark.parametrize("field_name", ["repetitions", "max_concurrency"])
def test_input_rejects_zero_repetitions_or_concurrency(field_name):
    with pytest.raises(ValidationError, match="greater than or equal to 1"):
        _input(**{field_name: 0})


@pytest.mark.parametrize(
    ("params", "error", "message"),
    [
        pytest.param(None, ValueError, "expected_json", id="required-field"),
        pytest.param(
            ReplyParams(),
            TypeError,
            "Task 'alpha' uses RequiredEvals, which requires RequiredParams",
            id="wrong-model",
        ),
    ],
)
@pytest.mark.parametrize(
    ("default_suite", "suite_override"),
    [
        pytest.param(RequiredEvals, {}, id="default-suite"),
        pytest.param(ParameterizedEvals, {"eval_suite": RequiredEvals}, id="task-suite-override"),
    ],
)
def test_builder_rejects_invalid_suite_params_before_start(
    params, error, message, default_suite, suite_override
):
    builder = ExperimentBuilder(
        agent="ExperimentTestAgent",
        agent_task_queue="experiment-agents",
        default_eval_suite=default_suite,
    )
    builder.variant(AgentVariant(id="default"))
    builder.task("alpha", handler="reply", payload={}, eval_params=params, **suite_override)
    with pytest.raises(error, match=message):
        builder.build()


def test_builder_rejects_params_incompatible_with_a_criterion():
    builder = (
        ExperimentBuilder(
            agent="ExperimentTestAgent",
            agent_task_queue="experiment-agents",
            default_eval_suite=RoundTripEvals,
        )
        .variant(AgentVariant(id="default"))
        .task(
            "alpha",
            handler="reply",
            payload={},
            eval_params=RoundTripParams(expected_json="{}", as_of=date(2026, 4, 18)),
        )
    )

    with pytest.raises(
        ValueError, match="Task 'alpha': Check 'count_replies': AtMost requires a numeric threshold"
    ):
        builder.build()


class DatedParams(EvalSuiteParams):
    as_of: date = date(2026, 4, 18)


@agent.eval_suite_defn
class DatedEvals(EvalSuite[DatedParams]):
    checks = (Check(reply_json, criterion=Equals(DatedParams.as_of)),)


def test_equals_references_resolve_to_json_values():
    request = (
        ExperimentBuilder(
            agent="ExperimentTestAgent",
            agent_task_queue="experiment-agents",
            default_eval_suite=DatedEvals,
        )
        .variant(AgentVariant(id="default"))
        .task("alpha", handler="reply", payload={}, eval_params=DatedParams(as_of=date(2026, 5, 1)))
        .build()
    )

    [task] = request.tasks
    assert task.eval_params == {"as_of": "2026-05-01"}
    _, declaration = _suite_spec(DatedEvals)
    [(_, criterion)] = _resolve_suite_checks(declaration, DatedParams(as_of=date(2026, 5, 1))).values()
    assert criterion == Equals("2026-05-01")


@pytest.mark.parametrize(
    "data",
    [{"max_replies": True}, {"max_replies": "2"}, {"max_replies": 2.0}],
    ids=["boolean", "string", "float"],
)
def test_suite_params_do_not_coerce(data):
    with pytest.raises(ValidationError, match="max_replies"):
        _decode_params(ReplyParams, data)


def test_suite_params_must_be_strict():
    with pytest.raises(TypeError, match="must be frozen, strict, and forbid extra"):

        class LooseParams(EvalSuiteParams):
            model_config = ConfigDict(strict=False)
            limit: int = 1


class InheritedParams(ReplyParams):
    extra_limit: StrictInt = 3


class RedeclaredParams(ReplyLimit):
    max_replies: StrictInt


def test_params_fields_read_as_references_on_the_class_and_values_on_instances():
    assert InheritedParams.max_replies == _ParamRef(InheritedParams, "max_replies")
    assert InheritedParams.extra_limit == _ParamRef(InheritedParams, "extra_limit")
    assert InheritedParams().max_replies == 0
    assert InheritedParams(max_replies=2).max_replies == 2
    with pytest.raises(AttributeError):
        InheritedParams.max_replise  # noqa: B018


def test_params_subclasses_inherit_defaults_not_references():
    assert InheritedParams() == InheritedParams(
        max_replies=0, suffix="!", expected_json={"text": "default!"}, extra_limit=3
    )
    assert RedeclaredParams.model_fields["max_replies"].is_required()
    assert RedeclaredParams.model_fields["suffix"].default == "!"


def test_params_references_cannot_be_read_as_values():
    for read in (bool, str, lambda ref: f"{ref}"):
        with pytest.raises(TypeError, match="only be used in a criterion"):
            read(ReplyParams.suffix)


def test_custom_criterion_requires_a_description():
    with pytest.raises(TypeError, match="description"):
        Custom(lambda value: value > 0)  # type: ignore[call-arg]
    with pytest.raises(TypeError, match="requires a description"):
        Custom(lambda value: value > 0, description=" ")


@pytest.mark.parametrize("use_default", [True, False], ids=["default-and-override", "overrides-only"])
def test_builder_rejects_distinct_suites_with_the_same_workflow_type(use_default):
    builder = ExperimentBuilder(
        agent="ExperimentTestAgent",
        agent_task_queue="experiment-agents",
        default_eval_suite=ExperimentTestEvals if use_default else None,
    ).variant(AgentVariant(id="default"))
    if use_default:
        builder.task("alpha", handler="reply", payload={})
    else:
        builder.task("alpha", handler="reply", payload={}, eval_suite=ExperimentTestEvals)
    builder.task("beta", handler="reply", payload={}, eval_suite=AlternateEvals)

    with pytest.raises(
        ValueError, match="Task 'beta': Workflow Type 'ExperimentTestEvals'.*AlternateEvals"
    ):
        builder.build()


def test_builder_reports_all_tasks_missing_a_suite():
    builder = (
        ExperimentBuilder(agent="ExperimentTestAgent", agent_task_queue="experiment-agents")
        .variant(AgentVariant(id="default"))
        .task("alpha", handler="reply", payload={})
        .task("scored", handler="reply", payload={}, eval_suite=ExperimentTestEvals)
        .task("beta", handler="reply", payload={})
    )

    with pytest.raises(ValidationError, match="tasks missing an eval suite: alpha, beta"):
        builder.build()


def test_builder_summary_names_effective_shared_suite():
    request = (
        ExperimentBuilder(
            agent="ExperimentTestAgent",
            agent_task_queue="experiment-agents",
            default_eval_suite=ExperimentTestEvals,
        )
        .variant(AgentVariant(id="default"))
        .task("inherited", handler="reply", payload={})
        .task("explicit", handler="reply", payload={}, eval_suite=ExperimentTestEvals)
        .build()
    )
    assert ExperimentSummary.of(request).eval_suite == "ExperimentTestEvals"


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
        (
            {
                "default_eval_suite": None,
                "tasks": [
                    {"id": "beta", "handler": "reply", "payload": {}},
                    {
                        "id": "alpha",
                        "handler": "reply",
                        "payload": {},
                        "eval_suite": "ExperimentTestEvals",
                    },
                    {"id": "gamma", "handler": "reply", "payload": {}},
                ],
            },
            "tasks missing an eval suite: beta, gamma",
        ),
    ],
    ids=[
        "empty-tasks",
        "zero-timeout",
        "duplicate-task-ids",
        "duplicate-variant-ids",
        "tasks-missing-suite",
    ],
)
@pytest.mark.asyncio(loop_scope="module")
async def test_invalid_wire_input_fails_experiment(experiment_env, invalid_fields, message):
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


@pytest.mark.asyncio(loop_scope="module")
async def test_experiment_publishes_each_trial_phase_and_its_result(experiment_env):
    client = experiment_env
    request = _input(
        tasks=[
            ExperimentTask(id="alpha", handler="reply", payload={"text": "alpha"}),
            ExperimentTask(id="bad-handler", handler="missing", payload={}),
        ],
        max_concurrency=1,
    )
    result = await client.execute_workflow(
        AgentExperiment.run, request, id="events", task_queue="experiments"
    )
    events = await _read_events(client, "events")

    assert _types(events) == [
        ("experiment_started", None),
        ("trial_agent_started", 1),
        ("trial_agent_ended", 1),
        ("trial_eval_started", 1),
        ("trial_ended", 1),
        ("trial_agent_started", 2),
        ("trial_agent_ended", 2),
        ("trial_ended", 2),
        ("experiment_ended", None),
    ]
    started, _, scored_agent, eval_started, scored, _, failed_agent, failed, ended = (
        event.event for event in events
    )
    assert (started.trials, started.max_concurrency) == (2, 1)
    assert scored_agent.error is None
    assert eval_started.eval_execution == result.trials[0].outcome.eval
    assert (scored.trial, scored.outcome) == (result.trials[0].trial, result.trials[0].outcome)
    assert failed_agent.error.startswith("UnknownFunction:")
    assert (failed.trial, failed.outcome) == (result.trials[1].trial, result.trials[1].outcome)
    assert ended.outcome == "completed"
    timestamps = [event.timestamp for event in events]
    assert timestamps == sorted(timestamps)


@pytest.mark.asyncio(loop_scope="module")
async def test_stop_cancels_running_agents_and_lists_trials_that_never_ran(experiment_env):
    client = experiment_env
    handle = await client.start_workflow(
        AgentExperiment.run,
        _input(tasks=_waiting_tasks(3), max_concurrency=2),
        id="stop-agents",
        task_queue="experiments",
    )
    await _read_events(client, "stop-agents", until=2, of_type="trial_agent_started")

    ack = await handle.execute_update(
        STOP_EXPERIMENT_UPDATE,
        StopExperimentRequest(reason="every trial is stuck"),
        result_type=StopExperimentAck,
    )
    assert ack == StopExperimentAck(already_stopping=False, in_flight=2, not_started=1)
    async with asyncio.timeout(20):
        result = await handle.result()

    first, second, third = (row.outcome for row in result.trials)
    assert result.stop.reason == "every trial is stuck"
    for stopped in (first, second):
        assert isinstance(stopped, TrialStopped)
        assert stopped.eval is None
        agent = client.get_workflow_handle(stopped.agent.workflow_id, run_id=stopped.agent.run_id)
        async with asyncio.timeout(20):
            while (await agent.describe()).status == WorkflowExecutionStatus.RUNNING:
                await asyncio.sleep(0.1)
        assert (await agent.describe()).status == WorkflowExecutionStatus.CANCELED
    assert third == TrialNotRun()
    stop = await (await handle.describe()).memo_value(
        EXPERIMENT_STOP_MEMO, type_hint=ExperimentStop
    )
    assert stop == result.stop

    events = await _read_events(client, "stop-agents")
    # The stopped trials end in whichever order their agents finish cancelling.
    after_stop = _types(events)[3:]
    assert after_stop[0] == ("experiment_stopping", None)
    assert sorted(after_stop[1:3]) == [("trial_ended", 1), ("trial_ended", 2)]
    assert after_stop[3:] == [("experiment_ended", None)]
    stopping = events[3].event
    assert (stopping.stop, stopping.in_flight, stopping.not_started) == (result.stop, 2, 1)
    assert events[-1].event.outcome == "stopped"

    await Replayer(
        workflows=[AgentExperiment], data_converter=client.data_converter
    ).replay_workflow(await handle.fetch_history())


@pytest.mark.asyncio(loop_scope="module")
async def test_stop_cancels_a_running_eval_suite_after_the_agent_completed(experiment_env):
    client = experiment_env
    handle = await client.start_workflow(
        AgentExperiment.run,
        _input(default_eval_suite="SlowExperimentEvals"),
        id="stop-eval",
        task_queue="experiments",
    )
    await _read_events(client, "stop-eval", until=1, of_type="trial_eval_started")

    ack = await handle.execute_update(
        STOP_EXPERIMENT_UPDATE, StopExperimentRequest(), result_type=StopExperimentAck
    )
    assert ack == StopExperimentAck(already_stopping=False, in_flight=1, not_started=0)
    async with asyncio.timeout(20):
        (trial,) = (await handle.result()).trials

    stopped = trial.outcome
    assert isinstance(stopped, TrialStopped)
    assert stopped.eval is not None
    agent = client.get_workflow_handle(stopped.agent.workflow_id, run_id=stopped.agent.run_id)
    assert (await agent.describe()).status == WorkflowExecutionStatus.COMPLETED
    suite = client.get_workflow_handle(stopped.eval.workflow_id, run_id=stopped.eval.run_id)
    async with asyncio.timeout(20):
        while (await suite.describe()).status == WorkflowExecutionStatus.RUNNING:
            await asyncio.sleep(0.1)
    assert (await suite.describe()).status == WorkflowExecutionStatus.CANCELED


@pytest.mark.asyncio(loop_scope="module")
async def test_a_second_stop_keeps_the_first_reason(experiment_env):
    client = experiment_env
    handle = await client.start_workflow(
        AgentExperiment.run,
        _input(tasks=_waiting_tasks(2), max_concurrency=1),
        id="stop-twice",
        task_queue="experiments",
    )
    await _read_events(client, "stop-twice", until=1, of_type="trial_agent_started")

    first = await handle.execute_update(
        STOP_EXPERIMENT_UPDATE, StopExperimentRequest(reason="first"), result_type=StopExperimentAck
    )
    second = await handle.execute_update(
        STOP_EXPERIMENT_UPDATE,
        StopExperimentRequest(reason="second"),
        result_type=StopExperimentAck,
    )
    async with asyncio.timeout(20):
        result = await handle.result()

    assert first.already_stopping is False
    assert second.already_stopping is True
    assert result.stop.reason == "first"
    assert [type(trial.outcome) for trial in result.trials] == [TrialStopped, TrialNotRun]


@pytest.mark.asyncio(loop_scope="module")
async def test_cancelling_the_experiment_still_ends_it_without_a_result(experiment_env):
    client = experiment_env
    handle = await client.start_workflow(
        AgentExperiment.run,
        _input(tasks=_waiting_tasks(1)),
        id="cancel",
        task_queue="experiments",
        result_type=AgentExperimentResult,
    )
    await _read_events(client, "cancel", until=1, of_type="trial_agent_started")

    await handle.cancel()
    async with asyncio.timeout(20):
        with pytest.raises(WorkflowFailureError):
            await handle.result()
    assert (await handle.describe()).status == WorkflowExecutionStatus.CANCELED
