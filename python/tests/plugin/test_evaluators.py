from __future__ import annotations

import asyncio
import json
from collections.abc import Sequence
from datetime import timedelta

import httpx2
import openai
import pytest
from pydantic import ValidationError
from temporalio import activity, workflow
from temporalio.api.common.v1 import Payload
from temporalio.api.sdk.v1.external_storage_pb2 import ExternalStorageReference
from temporalio.client import WorkflowHandle
from temporalio.converter import (
    DataConverter,
    ExternalStorage,
    JSONProtoPayloadConverter,
    PayloadCodec,
)
from temporalio.service import RPCError, RPCStatusCode
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Replayer, UnsandboxedWorkflowRunner, Worker

with workflow.unsafe.imports_passed_through():
    from examples.openai_hello import evaluators as hello_evals
    from examples.openai_hello.evaluators import count_failed_tools, total_input_tokens
    from temporal_agent_kit import agent
    from temporal_agent_kit.agent_client import AgentClient
    from temporal_agent_kit.agent_protocol import (
        AgentConfig,
        AgentEvent,
        AgentStreamItem,
        MessageAccepted,
        MessageDisposition,
        MessageHandlerEnd,
        MessageHandlerError,
        TokenUsage,
        ToolStartEvent,
        TurnEnded,
        TurnStarted,
    )
    from temporal_agent_kit.ai_sdks.openai_agents import OpenAIAgentsPlugin
    from temporal_agent_kit.evals import (
        EvalSuite,
        Custom,
        EvalSuiteInput,
        NoParams,
        EVAL_SOURCE_MEMO,
        EVAL_VERDICT_MEMO,
        AgentEvents,
        AgentTurn,
        AtMost,
        Check,
        CheckOutcome,
        Equals,
        EvalSuiteResult,
        EvaluatorInput,
        EvaluatorResult,
        ModelTokens,
    )
    from temporal_agent_kit.evals.eval_workflow import eval_suite_schema, is_eval_suite
    from temporal_agent_kit.evals.trajectory_activities import (
        CAPTURE_TRAJECTORY_ACTIVITY,
        CapturedTrajectory,
    )
    from temporal_agent_kit.plugin import AgentKitPlugin
    from temporal_agent_kit.utils.large_payload import LocalFileStorageDriver
    from tests.conformance.script import (
        ModelStep,
        Script,
        SubagentSendStep,
        SubagentStartStep,
        ToolCall,
    )
    from tests.conformance.scripted_agent import ScriptedAgent, publish_model_call
    from tests.plugin.eval_suite_fixture import (
        BrevityAndErrorEvals,
        BrokenRuleEvals,
        LongReplyEvals,
        ObservationOnlyEvals,
        ScriptedAgentEvals,
        collect_reply_facts,
        reported_activity_error,
    )


@pytest.mark.parametrize(
    ("expected", "actual", "matches"),
    [
        pytest.param({"a": 1, "b": 2}, {"b": 2, "a": 1.0}, True, id="object-order-and-numbers"),
        pytest.param([True, False], [1, 0], False, id="booleans-are-not-numbers"),
        pytest.param(1, True, False, id="number-is-not-boolean"),
        pytest.param(1, 1.0, True, id="numbers-by-value"),
        pytest.param({"a": 1}, {"a": 1, "b": 2}, False, id="extra-key"),
        pytest.param([1], 1, False, id="array-and-scalar"),
        pytest.param([True, False], [False, True], False, id="list-order"),
        pytest.param({"answer": None}, {"answer": None}, True, id="nested-null"),
        pytest.param(None, "null", False, id="null-and-string"),
        pytest.param(None, None, True, id="top-level-null"),
    ],
)
def test_equals_compares_json_structure(expected, actual, matches):
    assert Equals(expected)(actual) is matches


class _WrappingCodec(PayloadCodec):
    async def encode(self, payloads: Sequence[Payload]) -> list[Payload]:
        return [
            Payload(metadata={"encoding": b"binary/test"}, data=item.SerializeToString()[::-1])
            for item in payloads
        ]

    async def decode(self, payloads: Sequence[Payload]) -> list[Payload]:
        assert all(item.metadata == {"encoding": b"binary/test"} for item in payloads)
        return [Payload.FromString(item.data[::-1]) for item in payloads]


@pytest.mark.parametrize(
    ("result", "message"),
    [
        ({"status": "completed"}, "completed outcomes require a value"),
        (
            {"status": "skipped", "value": 1, "reasoning": "No reply"},
            "cannot include a value",
        ),
        ({"status": "error", "reasoning": " "}, "require reasoning"),
        (
            {"status": "completed", "value": 1, "error_kind": "reported"},
            "error_kind is only allowed for error outcomes",
        ),
        ({"status": "completed", "value": "not a number"}, "valid integer"),
    ],
)
def test_evaluator_result_validates_status_and_value_type(result, message):
    with pytest.raises(ValidationError, match=message):
        EvaluatorResult[int].model_validate(result)


async def test_suite_applies_its_own_rules_to_typed_activity_results():
    @activity.defn(name=CAPTURE_TRAJECTORY_ACTIVITY)
    async def capture(source: AgentTurn) -> CapturedTrajectory:
        turn_id = "turn-1"
        return CapturedTrajectory(
            turn_id=turn_id,
            events=[
                AgentEvent(
                    agent_id="source",
                    turn_id=turn_id,
                    turn_number=source.turn_number,
                    timestamp=0,
                    event=event,
                )
                for event in (
                    TurnStarted(),
                    MessageHandlerEnd(output={"text": " ".join(["word"] * source.turn_number)}),
                    TurnEnded(),
                )
            ],
        )

    async with (
        await WorkflowEnvironment.start_local(plugins=[AgentKitPlugin()]) as env,
        Worker(
            env.client,
            task_queue="evals",
            workflows=[
                BrevityAndErrorEvals,
                LongReplyEvals,
                BrokenRuleEvals,
                ObservationOnlyEvals,
            ],
            activities=[
                capture,
                hello_evals.reply_word_count.activity,
                collect_reply_facts.activity,
                reported_activity_error.activity,
            ],
        ),
    ):

        async def evaluate(suite, words):
            return await env.client.execute_workflow(
                suite.run,
                EvalSuiteInput(source=AgentTurn(workflow_id="source", run_id="run", turn_number=words)),
                id=f"{suite.__name__}-{words}",
                task_queue="evals",
            )

        async with asyncio.timeout(15):
            strict, mixed, loose, broken, observed = await asyncio.gather(
                evaluate(BrevityAndErrorEvals, 52),
                evaluate(BrevityAndErrorEvals, 20),
                evaluate(LongReplyEvals, 52),
                evaluate(BrokenRuleEvals, 52),
                evaluate(ObservationOnlyEvals, 52),
            )

        run = await env.client.get_workflow_handle("LongReplyEvals-52").describe()
        recorded = await run.memo_value(EVAL_SOURCE_MEMO, type_hint=AgentTurn)
        recorded_verdict = await run.memo_value(EVAL_VERDICT_MEMO, type_hint=str)

        strict_run = env.client.get_workflow_handle(f"{BrevityAndErrorEvals.__name__}-52")
        scheduled = {}
        for event in (await strict_run.fetch_history()).events:
            if event.HasField("activity_task_scheduled_event_attributes"):
                attrs = event.activity_task_scheduled_event_attributes
                scheduled[attrs.activity_type.name] = attrs

    assert recorded == AgentTurn(workflow_id="source", run_id="run", turn_number=52)
    assert recorded_verdict == "pass"
    configured = scheduled["reported_activity_error"]
    assert configured.start_to_close_timeout.ToTimedelta() == timedelta(minutes=10)
    assert configured.retry_policy.maximum_attempts == 1
    timeout_only = scheduled["reply_facts"]
    assert timeout_only.start_to_close_timeout.ToTimedelta() == timedelta(minutes=8)
    assert timeout_only.retry_policy.maximum_attempts == 3
    default = scheduled["reply_word_count"]
    assert default.start_to_close_timeout.ToTimedelta() == timedelta(minutes=5)
    assert default.retry_policy.maximum_attempts == 3

    strict_count = strict.checks["reply_word_count"]
    loose_count = loose.checks["reply_word_count"]
    assert strict_count.result.value == loose_count.result.value == 52
    assert strict_count.criterion == AtMost(40)
    assert loose_count.criterion == AtMost(200)
    assert strict_count.outcome is CheckOutcome.FAIL
    assert loose_count.outcome is CheckOutcome.PASS
    assert strict.verdict == "fail"
    assert loose.verdict == "pass"

    reported = EvaluatorResult(
        status="error",
        error_kind="reported",
        reasoning="Could not score in the Activity.",
    )
    for result in (strict, mixed):
        error = result.checks["reported_activity_error"]
        assert error.outcome is CheckOutcome.ERROR
        assert error.result == reported
    assert mixed.verdict == "incomplete"
    assert mixed.checks["reply_word_count"].outcome is CheckOutcome.PASS

    reply_facts = loose.checks["reply_facts"]
    assert reply_facts.outcome is CheckOutcome.PASS
    assert reply_facts.result.value == {"characters": 259}
    broken_check = broken.checks["reply_facts"]
    assert broken.verdict == "incomplete"
    assert broken_check.outcome is CheckOutcome.ERROR
    assert broken_check.error == "ValueError: Cannot check a 259-character reply."
    assert broken_check.result == reply_facts.result

    for result in (broken, observed):
        assert result.observations["reply_word_count"].value == 52
    assert observed.verdict == "unscored"
    assert not observed.checks


def test_a_suites_schema_names_its_checks_and_observations_in_declaration_order():
    assert is_eval_suite(BrokenRuleEvals)
    assert not is_eval_suite(ScriptedAgent)
    assert eval_suite_schema(BrokenRuleEvals) == {
        "eval_suite": "BrokenRuleEvals",
        "source": "tests.plugin.eval_suite_fixture:BrokenRuleEvals",
        "checks": ["reply_facts"],
        "observations": ["reply_word_count"],
        "params": NoParams.model_json_schema(),
    }
    assert eval_suite_schema(BrevityAndErrorEvals)["checks"] == [
        "reported_activity_error",
        "reply_word_count",
    ]
    with pytest.raises(ValueError, match="not an @agent.eval_suite_defn class"):
        eval_suite_schema(ScriptedAgent)


def test_suite_rejects_invalid_evaluator_declarations():
    async def undecorated(_):
        return 0

    with pytest.raises(TypeError, match=r"Undecorated\.observations\[0\].*@agent.evaluator_defn"):

        @agent.eval_suite_defn
        class Undecorated(EvalSuite):
            observations = (undecorated,)

    with pytest.raises(ValueError, match="DuplicateChecks.*count_failed_tools.*twice in checks"):

        @agent.eval_suite_defn
        class DuplicateChecks(EvalSuite):
            checks = (
                Check(count_failed_tools, criterion=AtMost(0)),
                Check(count_failed_tools, criterion=AtMost(1)),
            )

    with pytest.raises(
        ValueError,
        match="DuplicateObservations.*count_failed_tools.*twice in observations",
    ):

        @agent.eval_suite_defn
        class DuplicateObservations(EvalSuite):
            observations = (count_failed_tools, count_failed_tools)

    with pytest.raises(
        ValueError, match="Overlap.*count_failed_tools.*both checks and observations"
    ):

        @agent.eval_suite_defn
        class Overlap(EvalSuite):
            checks = (Check(count_failed_tools, criterion=AtMost(0)),)
            observations = (count_failed_tools,)

    async def async_rule(value: int) -> bool:
        return value == 0

    with pytest.raises(TypeError, match="count_failed_tools.*synchronous"):

        @agent.eval_suite_defn
        class AsyncRule(EvalSuite):
            checks = (Check(count_failed_tools, criterion=Custom(async_rule, description="Async rule")),)

    with pytest.raises(TypeError, match="Empty requires at least one check or observation"):

        @agent.eval_suite_defn
        class Empty(EvalSuite):
            pass

    with pytest.raises(TypeError, match="AuthoredRun defines run"):

        @agent.eval_suite_defn
        class AuthoredRun(EvalSuite):
            observations = (count_failed_tools,)

            async def run(self, source: AgentTurn) -> None: ...


def test_evaluator_annotation_error_names_the_function():
    with pytest.raises(TypeError, match=r"returns_int.*EvaluatorResult\[T\]"):

        @agent.activity_evaluator_defn
        async def returns_int(evaluation: EvaluatorInput) -> int:
            return 1


async def test_hello_judges_receive_the_selected_request_and_earlier_context(monkeypatch):
    def event(turn: int, payload: AgentStreamItem) -> AgentEvent:
        return AgentEvent(
            agent_id="hello",
            turn_id=f"turn-{turn}",
            turn_number=turn,
            message_id=f"msg-{turn}",
            timestamp=turn,
            event=payload,
        )

    def message(text: str) -> MessageAccepted:
        return MessageAccepted(
            handler="ask", payload={"text": text}, disposition=MessageDisposition.OPENED
        )

    first = [
        event(1, message("Hi, I'm in Seattle.")),
        event(1, MessageHandlerEnd(output={"text": "Hello!"})),
    ]
    second = [
        event(2, message("What's the weather here?")),
        event(2, TurnStarted()),
        event(2, ToolStartEvent(
            tool_id="weather", tool_name="get_weather", tool_input={"city": "Seattle"}
        )),
        event(2, MessageHandlerEnd(output={"text": "It's 72°F and sunny in Seattle."})),
        event(2, TurnEnded()),
    ]
    judged = []
    formats = []
    judgments = iter(
        [
            {"request_type": "greeting", "reason": "Introduced their location."},
            {"verdict": "pass", "reason": "The lookup used Seattle."},
            {"request_type": "weather_request", "reason": "Asked for local weather."},
        ]
    )

    def respond(request: httpx2.Request) -> httpx2.Response:
        assert request.method == "POST"
        assert request.url.path == "/v1/responses"
        body = json.loads(request.content)
        judged.append(json.loads(body["input"]))
        response_format = body["text"]["format"]
        assert response_format["type"] == "json_schema"
        formats.append(response_format["name"])
        return httpx2.Response(
            200,
            json={
                "id": "resp_test",
                "created_at": 0,
                "model": body["model"],
                "object": "response",
                "status": "completed",
                "output": [
                    {
                        "id": "msg_test",
                        "type": "message",
                        "role": "assistant",
                        "status": "completed",
                        "content": [
                            {
                                "type": "output_text",
                                "text": json.dumps(next(judgments)),
                                "annotations": [],
                            }
                        ],
                    }
                ],
            },
        )

    def make_client() -> openai.AsyncOpenAI:
        return openai.AsyncOpenAI(
            api_key="test",
            base_url="https://example.invalid/v1",
            http_client=httpx2.AsyncClient(transport=httpx2.MockTransport(respond)),
        )

    monkeypatch.setattr(hello_evals, "AsyncOpenAI", make_client)

    trailing = event(3, ToolStartEvent(tool_id="later", tool_name="get_weather", tool_input={}))
    child_message = event(2, message("Internal subagent request.")).model_copy(
        update={"agent_id": "hello-child", "turn_id": "child-turn"}
    )
    child_tool = child_message.model_copy(
        update={"event": ToolStartEvent(tool_id="child", tool_name="internal", tool_input={})}
    )
    trailing_child = child_message.model_copy(update={"turn_id": "later-child-turn"})
    second_tree = [*second[:2], child_message, child_tool, *second[2:]]
    first_turn = EvaluatorInput(turn_id="turn-1", events=AgentEvents(first), trial_uuid="trial")
    later_turn = EvaluatorInput(
        turn_id="turn-2",
        events=AgentEvents([*first, *second_tree, trailing, trailing_child]),
        trial_uuid="trial",
    )

    async def run_activity(evaluator, evaluation: EvaluatorInput) -> EvaluatorResult:
        return await evaluator.activity(
            evaluation.events.all, evaluation.turn_id, evaluation.trial_uuid
        )

    assert later_turn.turn_events.all == second_tree
    assert later_turn.turn_events.source_events.all == second
    assert (await run_activity(hello_evals.full_context_understanding, first_turn)).status == "skipped"
    assert (await run_activity(hello_evals.request_type, first_turn)).value == "greeting"
    context = await run_activity(hello_evals.full_context_understanding, later_turn)
    assert context.value is hello_evals.ContextJudgment.PASS
    assert (await run_activity(hello_evals.request_type, later_turn)).value == "weather_request"
    assert (await run_activity(total_input_tokens, later_turn)).status == "skipped"
    assert formats == ["_RequestClassification", "_ContextJudgment", "_RequestClassification"]
    earlier = [
        {"role": "user", "text": "Hi, I'm in Seattle."},
        {"role": "assistant", "text": "Hello!"},
    ]
    assert judged == [
        {"earlier": [], "requests": ["Hi, I'm in Seattle."]},
        {
            "earlier": earlier,
            "requests": ["What's the weather here?"],
            "replies": ["It's 72°F and sunny in Seattle."],
            "tool_calls": [{"name": "get_weather", "arguments": {"city": "Seattle"}}],
        },
        {"earlier": earlier, "requests": ["What's the weather here?"]},
    ]


async def test_context_judge_skips_completed_turn_without_reply(monkeypatch):
    def event(turn: int, payload: AgentStreamItem) -> AgentEvent:
        return AgentEvent(
            agent_id="hello",
            turn_id=f"turn-{turn}",
            turn_number=turn,
            message_id=f"msg-{turn}",
            timestamp=turn,
            event=payload,
        )

    def request(text: str) -> MessageAccepted:
        return MessageAccepted(
            handler="ask", payload={"text": text}, disposition=MessageDisposition.OPENED
        )

    def unexpected_openai_client():
        pytest.fail("The context judge should skip before creating an OpenAI client")

    monkeypatch.setattr(hello_evals, "AsyncOpenAI", unexpected_openai_client)
    events = [
        event(1, request("Hi, I'm in Seattle.")),
        event(1, TurnStarted()),
        event(1, MessageHandlerEnd(output={"text": "Hello!"})),
        event(1, TurnEnded()),
        event(2, request("What's the weather here?")),
        event(2, TurnStarted()),
        event(2, MessageHandlerError(message="Weather lookup failed.")),
        event(2, TurnEnded()),
    ]

    result = await hello_evals.full_context_understanding.activity(events, "turn-2", "trial")

    assert result == EvaluatorResult(
        status="skipped", reasoning="No request and reply pair to judge."
    )


def test_plugin_rejects_distinct_evaluators_with_the_same_activity_name():
    @agent.activity_evaluator_defn(name="count_failed_tools")
    async def other_check(evaluation: EvaluatorInput) -> EvaluatorResult:
        return EvaluatorResult(status="completed", value=0)

    with pytest.raises(ValueError, match="duplicate evaluator Activity 'count_failed_tools'"):
        AgentKitPlugin(evaluators=[count_failed_tools, other_check])


async def test_suite_scores_source_evaluators_when_subagent_unavailable(monkeypatch):
    async with await WorkflowEnvironment.start_local(
        plugins=[AgentKitPlugin(evaluators=ScriptedAgentEvals.evaluators)],
    ) as env:
        client = env.client
        async with (
            Worker(
                client,
                task_queue="eval-source",
                workflows=[ScriptedAgent],
                activities=[publish_model_call],
                workflow_runner=UnsandboxedWorkflowRunner(),
            ),
            Worker(client, task_queue="evals", workflows=[ScriptedAgentEvals]),
        ):
            handle = await client.start_workflow(
                ScriptedAgent.run, AgentConfig(), id="eval-agent", task_queue="eval-source"
            )
            assert handle.result_run_id is not None
            source = AgentClient(client, handle.id)
            script = Script(
                steps=[
                    SubagentStartStep(name="child"),
                    SubagentSendStep(
                        name="child",
                        script=Script(steps=[ModelStep(id="model-call-1", reply=["Child reply."])]),
                    ),
                    ModelStep(id="model-call-1", reply=["Parent reply."]),
                ],
            )
            accepted = await source.submit_message("run_enqueue", script.model_dump(mode="json"))
            async with asyncio.timeout(5):
                while True:
                    status = await source.get_status()
                    if status.current_turn == accepted.turn_number and not status.turn_active:
                        break
                    await asyncio.sleep(0.01)
            [child] = status.subagents
            start_update = WorkflowHandle.start_update
            attempts: set[int] = set()

            async def fail_child_poll(poll_handle, update, *args, **kwargs):
                if (
                    poll_handle.id == child.workflow_id
                    and update == "__temporal_workflow_stream_poll"
                    and activity.in_activity()
                    and activity.info().activity_type == CAPTURE_TRAJECTORY_ACTIVITY
                ):
                    attempts.add(activity.info().attempt)
                    raise RPCError("Child stream unavailable", RPCStatusCode.NOT_FOUND, b"")
                return await start_update(poll_handle, update, *args, **kwargs)

            monkeypatch.setattr(WorkflowHandle, "start_update", fail_child_poll)
            result = await client.execute_workflow(
                ScriptedAgentEvals.run,
                EvalSuiteInput(source=AgentTurn(
                    workflow_id=handle.id,
                    run_id=handle.result_run_id,
                    turn_number=accepted.turn_number,
                )),
                id="eval-missing-child",
                task_queue="evals",
                execution_timeout=timedelta(seconds=15),
            )

    assert attempts == {1, 2, 3}
    assert result.verdict == "pass"
    assert result.checks["inline_reply_length"].result.value == len("Parent reply.")
    assert result.checks["reply_word_count"].outcome is CheckOutcome.PASS
    assert result.checks["full_context_understanding"].outcome is CheckOutcome.SKIPPED
    assert result.observations["count_failed_tools"] == EvaluatorResult(
        status="error",
        error_kind="reported",
        reasoning=f"Missing subagent evidence for {child.subagent_id} turn 1.",
    )


@pytest.mark.parametrize(
    ("threshold", "codec", "offloaded"),
    [(3_000, _WrappingCodec(), True), (1_000_000, None, False)],
    ids=["offloaded-with-codec", "inline"],
)
async def test_suite_uses_configured_storage_and_keeps_evaluator_outcomes_independent(
    tmp_path, codec, threshold, offloaded
):
    unused = LocalFileStorageDriver(tmp_path / "unused")
    archive = LocalFileStorageDriver(tmp_path / "archive", driver_name="archive")
    converter = DataConverter(
        payload_codec=codec,
        external_storage=ExternalStorage(
            drivers=[unused, archive],
            driver_selector=lambda context, payload: archive,
            payload_size_threshold=threshold,
        ),
    )
    async with await WorkflowEnvironment.start_local(
        plugins=[
            OpenAIAgentsPlugin(register_activities=False),
            AgentKitPlugin(
                evaluators=(*ScriptedAgentEvals.evaluators, *hello_evals.OpenAIHelloEvals.evaluators)
            ),
        ],
        data_converter=converter,
    ) as env:
        client = env.client

        @activity.defn(name="capture_trajectory")
        async def application_capture() -> None:
            raise AssertionError("Expected the Kit's capture Activity")

        async with (
            Worker(
                client,
                task_queue="eval-source",
                workflows=[ScriptedAgent],
                activities=[publish_model_call],
                workflow_runner=UnsandboxedWorkflowRunner(),
            ),
            Worker(
                client,
                task_queue="evals",
                workflows=[ScriptedAgentEvals, hello_evals.OpenAIHelloEvals],
                activities=[application_capture],
            ),
        ):
            handle = await client.start_workflow(
                ScriptedAgent.run, AgentConfig(), id="eval-agent", task_queue="eval-source"
            )
            assert handle.result_run_id is not None
            source = AgentClient(client, handle.id)
            source_text = "A captured source reply. " * 200
            script = Script(
                steps=[
                    ModelStep(
                        id="model-call-1",
                        reply=[source_text],
                        tool_calls=[
                            ToolCall(id="failing-tool", name="fail", args={"message": "failed"})
                        ],
                        usage=TokenUsage(input_tokens=19),
                    ),
                ],
            )
            failed = await source.submit_message("run_enqueue", script.model_dump(mode="json"))
            clean = await source.submit_message("run_enqueue", {"steps": []})
            async with asyncio.timeout(5):
                while True:
                    status = await source.get_status()
                    if status.current_turn == clean.turn_number and not status.turn_active:
                        break
                    await asyncio.sleep(0.01)
            first_turn = AgentTurn(
                workflow_id=handle.id, run_id=handle.result_run_id, turn_number=failed.turn_number
            )
            failed_eval = await client.start_workflow(
                ScriptedAgentEvals.run, EvalSuiteInput(source=first_turn), id="eval-first", task_queue="evals"
            )
            clean_eval = await client.start_workflow(
                ScriptedAgentEvals.run,
                EvalSuiteInput(source=first_turn.model_copy(update={"turn_number": clean.turn_number})),
                id="eval-second",
                task_queue="evals",
            )
            failed_result = await failed_eval.result()
            clean_result = await clean_eval.result()
            history = await clean_eval.fetch_history()
        await Replayer(
            workflows=[ScriptedAgentEvals], data_converter=client.data_converter
        ).replay_workflow(history)

    assert isinstance(failed_result, EvalSuiteResult)
    assert failed_result.schema_version == 2
    assert failed_result.source == first_turn
    assert clean_result.source.turn_number == clean.turn_number
    assert failed_result.verdict == "fail"
    assert clean_result.verdict == "unscored"
    # The call reported input but no output, so it is counted but not summed.
    assert failed_result.usage == [
        ModelTokens(
            model="scripted",
            calls=1,
            input_tokens=0,
            cached_tokens=0,
            output_tokens=0,
            thought_tokens=0,
            unreported_calls=1,
        )
    ]
    assert clean_result.usage == [], "usage covers only the evaluated turn"
    assert set(clean_result.checks) == {
        "full_context_understanding",
        "inline_reply_length",
        "reply_word_count",
    }
    assert set(clean_result.observations) == {
        "clear_reply_text",
        "count_failed_tools",
        "crashing_inline_evaluator",
        "dispatched_prior_tool_errors",
        "invalid_inline_result",
        "prior_tool_errors",
        "reported_inline_error",
        "total_input_tokens",
        "unavailable_judge",
    }
    assert failed_result.observations["clear_reply_text"].value == 1
    assert failed_result.checks["inline_reply_length"].result.value == len(source_text)
    assert failed_result.checks["inline_reply_length"].outcome is CheckOutcome.PASS
    assert failed_result.observations["count_failed_tools"].value == 1
    assert clean_result.observations["count_failed_tools"].value == 0
    assert clean_result.observations["count_failed_tools"].error_kind is None
    long_reply = failed_result.checks["reply_word_count"]
    assert long_reply.outcome is CheckOutcome.FAIL
    assert long_reply.result.value == len(source_text.split())
    assert long_reply.criterion == AtMost(40)
    assert clean_result.checks["reply_word_count"].outcome is CheckOutcome.SKIPPED
    assert failed_result.observations["total_input_tokens"].value == 19
    assert clean_result.observations["total_input_tokens"].value == 19
    invalid = clean_result.observations["invalid_inline_result"]
    assert invalid.status == "error"
    assert invalid.value is None
    assert invalid.error_kind == "execution"
    assert invalid.reasoning == (
        "InvalidEvaluatorResult: Value error, skipped and error outcomes require reasoning "
        "and cannot include a value"
    )
    previous = failed_result.observations["prior_tool_errors"]
    assert previous.status == "skipped"
    assert previous.reasoning == "No earlier replies."
    assert previous.value is None
    assert previous.error_kind is None
    assert clean_result.observations["prior_tool_errors"].value == 1
    assert clean_result.observations["dispatched_prior_tool_errors"].value == 1
    assert clean_result.observations["unavailable_judge"] == EvaluatorResult(
        status="error",
        error_kind="execution",
        reasoning="JudgeUnavailable: Judge unavailable.",
    )
    assert clean_result.observations["crashing_inline_evaluator"] == EvaluatorResult(
        status="error", error_kind="execution", reasoning="KeyError: 'text'"
    )
    assert clean_result.observations["reported_inline_error"] == EvaluatorResult(
        status="error", error_kind="reported", reasoning="Could not score inline."
    )

    scheduled = {
        event.event_id: event.activity_task_scheduled_event_attributes
        for event in history.events
        if event.HasField("activity_task_scheduled_event_attributes")
    }
    names = [event.activity_type.name for event in scheduled.values()]
    assert "count_failed_tools" in names
    assert names.count("prior_tool_errors") == 2
    [capture_id] = [
        event_id
        for event_id, event in scheduled.items()
        if event.activity_type.name == "agentkit.eval.capture_trajectory"
    ]
    completed_activities = [
        event.activity_task_completed_event_attributes
        for event in history.events
        if event.HasField("activity_task_completed_event_attributes")
    ]
    activity_results = {event.scheduled_event_id: event.result for event in completed_activities}
    [capture_payload] = activity_results[capture_id].payloads
    [captured] = await client.data_converter.decode([capture_payload], [CapturedTrajectory])
    assert captured.turn_id == clean.turn_id
    assert AgentEvents(captured.events).for_turn(failed.turn_id).reply_text == source_text

    evaluator_inputs = [
        event.input.payloads
        for event_id, event in scheduled.items()
        if event_id != capture_id
    ]
    assert len(evaluator_inputs) == 7
    trajectory_payloads = [capture_payload]
    for events_payload, turn_id_payload, _ in evaluator_inputs:
        assert await client.data_converter.decode([turn_id_payload], [str]) == [clean.turn_id]
        [events] = await client.data_converter.decode([events_payload], [list[AgentEvent]])
        assert events == captured.events
        trajectory_payloads.append(events_payload)
    for payload in trajectory_payloads:
        if offloaded:
            [details] = payload.external_payloads
            assert details.size_bytes >= threshold
            claim = JSONProtoPayloadConverter().from_payload(payload, ExternalStorageReference)
            assert claim.driver_name == "archive"
        else:
            assert not payload.external_payloads
            assert payload.ByteSize() < threshold
    for event_id, result in activity_results.items():
        if event_id != capture_id:
            [score_payload] = result.payloads
            assert not score_payload.external_payloads
    [completion] = [
        event.workflow_execution_completed_event_attributes
        for event in history.events
        if event.HasField("workflow_execution_completed_event_attributes")
    ]
    [result_payload] = completion.result.payloads
    assert not result_payload.external_payloads
