"""Real Temporal executions with the canonical plugin and fake provider HTTP."""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
import json
import uuid
from datetime import timedelta
from unittest.mock import ANY, Mock

import httpx2
import pytest
from pydantic_ai import Agent
from pydantic_ai.durable_exec.temporal import AgentPlugin, PydanticAIPlugin
from typesafe_sdk import AsyncTypeSafeClient, Choice, RetryPolicy, Score
from temporalio import workflow
from temporalio.client import Client
from temporalio.common import RetryPolicy as TemporalRetryPolicy
from temporalio.testing import WorkflowEnvironment
from temporalio.typesafe import TypeSafePlugin
from temporalio.worker import Replayer, UnsandboxedWorkflowRunner, Worker

from temporalio.contrib.workflow_streams import WorkflowStream

from temporal_agent_kit import AgentWorkflowRunner, agent
from temporal_agent_kit.agent import (
    AutoApprovalContext,
    AutoApprovalCriteria,
    AutoApprovalCriteriaSet,
    AutoApprovalDecision,
    AutoApprovalVerdict,
)
from temporal_agent_kit.agent_client import AgentClient
from temporal_agent_kit.agent_protocol import (
    AgentConfig,
    AgentEvent,
    TextMessage,
    TextReply,
    ToolApprovalPolicy,
)
from temporal_agent_kit.agent_protocol.events import (
    AgentStreamItem,
    AutoApprovalEvaluationEnded,
    AutoApprovalEvaluationStarted,
    MessageHandlerEnd,
    MessageHandlerStart,
    ModelInteractionEnded,
    ModelInteractionStarted,
    ReplyDelta,
    ToolApprovalRequested,
    ToolApprovalResolved,
    ToolEndEvent,
    ToolRequested,
    ToolStartEvent,
    TurnEnded,
    TurnStarted,
)
from temporal_agent_kit.ai_sdks.pydantic_ai import (
    KitDeps,
    TemporalAgentKitDurability,
    build_kit_toolset,
)
from temporal_agent_kit.ai_sdks.typesafe import KitTypeSafe
from temporal_agent_kit.plugin import AgentKitPlugin


@workflow.defn
class Probe:
    @workflow.run
    async def run(self, mode: str) -> dict:
        self.events = []
        self.task = None
        proxy = KitTypeSafe(
            runner=self, model="requested",
            activity_config={"retry_policy": TemporalRetryPolicy(
                maximum_attempts=2, initial_interval=timedelta(milliseconds=1))},
        )
        self.task = asyncio.create_task(proxy.system_one(
            {"mode": mode},
            {"scope": Choice(criteria={"low": "small fix", "high": "feature"}),
             "size": Score(criteria=["small", "large"])},
            model="override",
        ))
        try:
            result = await self.task
            return {"response": result.response.model_dump(mode="json"),
                    "request_id": result.request_id, "events": self.events}
        except BaseException as exc:
            return {"error": type(exc).__name__, "events": self.events}

    def publish(self, event):
        self.events.append(event.model_dump(mode="json"))

    @workflow.signal
    def cancel_call(self):
        self.task.cancel()


def client_for(handler):
    return AsyncTypeSafeClient(api_key="fake", retry=RetryPolicy(max_retries=0),
        transport=httpx2.MockTransport(handler))


def response():
    return {"model": "served", "usage": {"input_tokens": 10, "output_tokens": 3},
        "answers": {
            "scope": {"type": "choice", "choice": "low", "confidence": .97,
                      "probabilities": {"low": .97, "high": .03}},
            "size": {"type": "score", "score": .2, "confidence": .9,
                     "probabilities": {"0": .8, "1": .2},
                     "legend": {"0": "small", "1": "large"}}}}


@pytest.mark.parametrize("mode", ["success", "retry", "failure", "cancel"])
async def test_native_round_trip_events_and_replay(mode):
    attempts = []
    started = asyncio.Event()
    async def transport(request):
        attempts.append(json.loads(request.content))
        started.set()
        if mode == "cancel":
            await asyncio.Event().wait()
        if mode == "failure" or (mode == "retry" and len(attempts) == 1):
            return httpx2.Response(503, json={"message": "unavailable"}, request=request)
        return httpx2.Response(200, json=response(),
                              headers={"x-request-id": "req-123"}, request=request)

    async with client_for(transport) as provider:
        plugins = [TypeSafePlugin(provider), AgentKitPlugin(large_payload_offload=None)]
        async with await WorkflowEnvironment.start_local() as env:
            client = Client(env.client.service_client, plugins=plugins)
            queue = str(uuid.uuid4())
            async with Worker(client, task_queue=queue, workflows=[Probe],
                              workflow_runner=UnsandboxedWorkflowRunner()):
                handle = await client.start_workflow(Probe.run, mode, id=queue, task_queue=queue)
                if mode == "cancel":
                    await asyncio.wait_for(started.wait(), 20)
                    await handle.signal(Probe.cancel_call)
                result = await handle.result()
                history = await handle.fetch_history()
            await Replayer(workflows=[Probe], workflow_runner=UnsandboxedWorkflowRunner(),
                           data_converter=client.data_converter).replay_workflow(history)
    assert [event["type"] for event in result["events"]] == [
        "model_interaction_started", "model_interaction_ended"]
    assert all(event["model"] == "override" for event in result["events"])
    started, ended = result["events"]
    assert started["model_interaction_id"]
    assert started["model_interaction_id"] == ended["model_interaction_id"]
    if mode in {"success", "retry"}:
        assert result["response"] == response()
        assert result["request_id"] == "req-123"
        assert result["events"][1]["usage"]["input_tokens"] == 10
        assert result["events"][1]["usage"]["output_tokens"] == 3
    else:
        assert "error" in result
        assert result["events"][1]["usage"] is None
    assert len(attempts) == (2 if mode in {"retry", "failure"} else 1)
    assert attempts[0]["model"] == "override"


async def test_failure_is_propagated_and_span_closed(monkeypatch):
    monkeypatch.setattr(workflow, "uuid4", lambda: uuid.UUID(int=1))
    runner = Mock()
    proxy = KitTypeSafe(runner=runner)
    async def fail(*args, **kwargs):
        raise ValueError("provider failure")
    proxy._proxy.system_one = fail
    with pytest.raises(ValueError, match="provider failure"):
        await proxy.system_one("state", {})
    assert runner.publish.call_count == 2
    published = [call.args[0] for call in runner.publish.call_args_list]
    assert {e.model_interaction_id for e in published} == {str(uuid.UUID(int=1))}


async def test_cancellation_is_propagated_and_span_closed(monkeypatch):
    monkeypatch.setattr(workflow, "uuid4", lambda: uuid.UUID(int=1))
    runner = Mock()
    proxy = KitTypeSafe(runner=runner)
    async def fail(*args, **kwargs):
        raise asyncio.CancelledError()
    proxy._proxy.system_one = fail
    with pytest.raises(asyncio.CancelledError):
        await proxy.system_one("state", {})
    assert runner.publish.call_count == 2
    published = [call.args[0] for call in runner.publish.call_args_list]
    assert {e.model_interaction_id for e in published} == {str(uuid.UUID(int=1))}


async def test_typed_example_uses_real_harness_and_sandbox():
    from examples.typesafe_hello.workflow import TypeSafeHelloAgent
    from temporal_agent_kit.agent_protocol import (
        AgentConfig, AgentMessage, AgentMessageReply, SEND_AGENT_MESSAGE_UPDATE)
    from temporalio.contrib.workflow_streams import WorkflowStreamClient
    from temporal_agent_kit.agent_protocol import AgentEvent

    def transport(request):
        body = response()
        body["answers"].pop("size")
        return httpx2.Response(200, json=body, request=request)
    async with client_for(transport) as provider:
        async with await WorkflowEnvironment.start_local() as env:
            client = Client(env.client.service_client, plugins=[TypeSafePlugin(provider),
                AgentKitPlugin(large_payload_offload=None)])
            queue = str(uuid.uuid4())
            async with Worker(client, task_queue=queue, workflows=[TypeSafeHelloAgent]):
                handle = await client.start_workflow(TypeSafeHelloAgent.run, AgentConfig(),
                                                     id=queue, task_queue=queue)
                await handle.execute_update(SEND_AGENT_MESSAGE_UPDATE,
                    AgentMessage(type="classify", payload={"text": "Fix typo"}),
                    result_type=AgentMessageReply)
                stream = WorkflowStreamClient.create(client, queue)
                events = []
                async with asyncio.timeout(10):
                    async for item in stream.subscribe(topics=["turn_events"], from_offset=0, result_type=AgentEvent):
                        events.append(item.data.event.type)
                        if item.data.event.type == "turn_end":
                            break
                assert events.index("model_interaction_started") < events.index("model_interaction_ended")
                await handle.cancel()


SCOPE = {"scope": Choice(criteria={"low": "small fix", "high": "feature"})}


@agent.tool_defn()
async def classify(text: str) -> str:
    """Classify the scope of an issue."""
    runner = workflow.instance().runner
    result = await KitTypeSafe(runner=runner).system_one(text, SCOPE)
    return result.response.answers["scope"].choice


@agent.tool_defn()
async def noop() -> str:
    """Do nothing."""
    return "done"


async def _typesafe_evaluator(ctx: AutoApprovalContext) -> AutoApprovalDecision:
    await KitTypeSafe(runner=workflow.instance().runner).system_one(ctx.tool_name, SCOPE)
    return AutoApprovalDecision(AutoApprovalVerdict.APPROVE, reason="approved")


_TOOL_AGENT = Agent(
    "test",
    name="typesafe-tool-agent",
    deps_type=KitDeps,
    toolsets=[build_kit_toolset([classify], id="classify-tools")],
    capabilities=[TemporalAgentKitDurability()],
)


@agent.defn
class ToolCallsTypeSafeAgent:
    @agent.init
    def __init__(self, config: AgentConfig) -> None:
        self.runner = AgentWorkflowRunner(
            config,
            stream=WorkflowStream(),
            approval_policy_default=ToolApprovalPolicy.dangerously_skip_all(),
        )

    @agent.accepts()
    async def go(self, message: TextMessage) -> TextReply:
        """Run the classify tool via a Pydantic AI agent."""
        result = await _TOOL_AGENT.run(message.text, deps=KitDeps(runner=self.runner))
        return TextReply(text=str(result.output))


@agent.defn
class TypeSafeEvaluatorAgent:
    @agent.init
    def __init__(self, config: AgentConfig) -> None:
        self.runner = AgentWorkflowRunner(
            config,
            stream=WorkflowStream(),
            approval_policy_default=ToolApprovalPolicy.auto_mode(),
            auto_approval_criteria_default=AutoApprovalCriteria(
                sets={"all": AutoApprovalCriteriaSet(effect="Does nothing.")}, default="all"
            ),
            auto_mode_evaluator=_typesafe_evaluator,
        )

    @agent.accepts()
    async def go(self, message: TextMessage) -> TextReply:
        """Run the noop tool, approved by a TypeSafe evaluator."""
        return TextReply(text=await self.runner.run_tool("call-noop", noop))


@asynccontextmanager
async def _scope_provider():
    def transport(request):
        body = response()
        body["answers"].pop("size")
        return httpx2.Response(200, json=body, request=request)

    async with client_for(transport) as provider:
        yield provider


async def _collect_events(stream) -> list[AgentStreamItem]:
    events: list[AgentStreamItem] = []
    async with asyncio.timeout(10):
        async for item in stream:
            if isinstance(item, AgentEvent):
                events.append(item.event)

    return events


async def test_model_call_in_a_tool_names_the_tool():
    async with _scope_provider() as provider:
        async with await WorkflowEnvironment.start_local() as env:
            client = Client(
                env.client.service_client,
                plugins=[
                    TypeSafePlugin(provider),
                    PydanticAIPlugin(),
                    AgentKitPlugin(large_payload_offload=None),
                ],
            )
            queue = str(uuid.uuid4())
            async with Worker(
                client,
                task_queue=queue,
                workflows=[ToolCallsTypeSafeAgent],
                plugins=[AgentPlugin(_TOOL_AGENT)],
                workflow_runner=UnsandboxedWorkflowRunner(),
            ):
                handle = await client.start_workflow(
                    ToolCallsTypeSafeAgent.run, AgentConfig(), id=queue, task_queue=queue
                )
                agent_client = AgentClient(client, handle.id)
                stream = await agent_client.send_message(
                    "go", {"text": "Fix typo"}, on_item=lambda item, _: item
                )
                events = await _collect_events(stream)
                await handle.cancel()

    tool_id = next(e.tool_id for e in events if isinstance(e, ToolRequested))
    outer, nested, final = (
        e.model_interaction_id for e in events if isinstance(e, ModelInteractionStarted)
    )
    assert [e for e in events if not isinstance(e, ReplyDelta)] == [
        TurnStarted(),
        MessageHandlerStart(),
        ModelInteractionStarted(model_interaction_id=outer, model="test", parent_tool_id=None),
        ToolRequested(
            model_interaction_id=outer,
            tool_id=tool_id,
            tool_name="classify",
            tool_input={"text": "a"},
        ),
        ModelInteractionEnded.model_construct(
            model_interaction_id=outer, model="test", usage=ANY, cancelled=False
        ),
        ToolStartEvent(tool_id=tool_id, tool_name="classify", tool_input={"text": "a"}),
        ModelInteractionStarted(model_interaction_id=nested, model=None, parent_tool_id=tool_id),
        ModelInteractionEnded.model_construct(
            model_interaction_id=nested, model=None, usage=ANY, cancelled=False
        ),
        ToolEndEvent(tool_id=tool_id, tool_name="classify", tool_output="low"),
        ModelInteractionStarted(model_interaction_id=final, model="test", parent_tool_id=None),
        ModelInteractionEnded.model_construct(
            model_interaction_id=final, model="test", usage=ANY, cancelled=False
        ),
        MessageHandlerEnd(output={"text": '{"classify":"low"}'}),
        TurnEnded(),
    ]


async def test_model_call_in_an_approval_evaluator_names_no_tool():
    async with _scope_provider() as provider:
        async with await WorkflowEnvironment.start_local() as env:
            client = Client(
                env.client.service_client,
                plugins=[TypeSafePlugin(provider), AgentKitPlugin(large_payload_offload=None)],
            )
            queue = str(uuid.uuid4())
            async with Worker(
                client,
                task_queue=queue,
                workflows=[TypeSafeEvaluatorAgent],
                workflow_runner=UnsandboxedWorkflowRunner(),
            ):
                handle = await client.start_workflow(
                    TypeSafeEvaluatorAgent.run, AgentConfig(), id=queue, task_queue=queue
                )
                agent_client = AgentClient(client, handle.id)
                stream = await agent_client.send_message(
                    "go", {"text": "Fix typo"}, on_item=lambda item, _: item
                )
                events = await _collect_events(stream)
                await handle.cancel()

    (interaction,) = (
        e.model_interaction_id for e in events if isinstance(e, ModelInteractionStarted)
    )
    assert events == [
        TurnStarted(),
        MessageHandlerStart(),
        ToolApprovalRequested(tool_id="call-noop", tool_name="noop", tool_input={}),
        AutoApprovalEvaluationStarted.model_construct(
            tool_id="call-noop",
            tool_name="noop",
            evaluation_id=ANY,
            evaluator=ANY,
        ),
        ModelInteractionStarted(model_interaction_id=interaction, model=None, parent_tool_id=None),
        ModelInteractionEnded.model_construct(
            model_interaction_id=interaction, model=None, usage=ANY, cancelled=False
        ),
        AutoApprovalEvaluationEnded.model_construct(
            tool_id="call-noop",
            tool_name="noop",
            evaluation_id=ANY,
            evaluator=ANY,
            verdict=AutoApprovalVerdict.APPROVE,
            reason="approved",
            details={},
            cancelled=False,
            applied=True,
        ),
        ToolApprovalResolved(
            tool_id="call-noop", tool_name="noop", approved=True, reason="approved", remember=False
        ),
        ToolStartEvent(tool_id="call-noop", tool_name="noop", tool_input={}),
        ToolEndEvent(tool_id="call-noop", tool_name="noop", tool_output="done"),
        MessageHandlerEnd(output={"text": "done"}),
        TurnEnded(),
    ]
