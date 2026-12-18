# ABOUTME: Tests turning model text deltas off, by the runner's stream_model_deltas_default or the
# caller's AgentConfig.stream_model_deltas: with them off, an activity publishing through
# publisher_from_activity (the path every AI SDK integration uses) sends no reply_delta,
# thought_summary or text_annotation events, so no Signal in workflow History carries one, while
# its other events and the handler's reply still arrive. By default they all stream, and the
# caller's value overrides the agent's default either way.

from __future__ import annotations

import asyncio
import base64
import json
import uuid
from datetime import timedelta

import pytest
import pytest_asyncio
from pydantic import BaseModel
from temporalio import activity, workflow
from temporalio.api.common.v1 import Payload
from temporalio.api.enums.v1 import EventType
from temporalio.client import Client, WorkflowHandle
from temporalio.contrib.pydantic import pydantic_data_converter
from temporalio.contrib.workflow_streams import WorkflowStream, WorkflowStreamClient
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import UnsandboxedWorkflowRunner, Worker

from temporal_agent_kit import AgentWorkflowRunner, agent
from temporal_agent_kit.agent_protocol import (
    SEND_AGENT_MESSAGE_UPDATE,
    AgentConfig,
    AgentEvent,
    AgentEventType,
    AgentMessage,
    AgentMessageReply,
    MessageHandlerEnd,
    ModelInteractionEnded,
    ModelInteractionStarted,
    ReplyDelta,
    TextAnnotationDelta,
    TextMessage,
    TextReply,
    ThoughtSummaryDelta,
    ToolApprovalPolicy,
    ToolProgressDelta,
)
from temporal_agent_kit.stream_context import TurnStreamContext

MODEL_DELTA_TYPES = {
    AgentEventType.REPLY_DELTA,
    AgentEventType.THOUGHT_SUMMARY,
    AgentEventType.TEXT_ANNOTATION,
}


@activity.defn
async def stream_model_call(context: TurnStreamContext) -> str:
    """Publish what a streaming model call publishes, plus a tool progress chunk."""
    async with AgentWorkflowRunner.publisher_from_activity(context) as pub:
        pub.publish(ModelInteractionStarted(model_interaction_id="mi-1"))
        pub.publish(ThoughtSummaryDelta(model_interaction_id="mi-1", delta={"text": "thinking"}))
        pub.publish(ReplyDelta(model_interaction_id="mi-1", text="Hello"))
        pub.publish(TextAnnotationDelta(model_interaction_id="mi-1", delta={"url": "https://example.com"}))
        pub.publish(ToolProgressDelta(tool_id="t-1", tool_name="search", progress_delta="50%"))
        pub.publish(ModelInteractionEnded(model_interaction_id="mi-1"))
    return "Hello"


class DeltaProbeData(BaseModel):
    """The agent's stream_model_deltas_default; None leaves the runner's own default."""

    stream_model_deltas_default: bool | None = None


@agent.defn(name="DeltaProbeAgent")
class DeltaProbeAgent:
    @agent.init
    def __init__(self, config: AgentConfig, data: DeltaProbeData | None = None) -> None:
        option = {} if data is None or data.stream_model_deltas_default is None else {
            "stream_model_deltas_default": data.stream_model_deltas_default
        }
        self._runner = AgentWorkflowRunner(
            config,
            stream=WorkflowStream(),
            approval_policy_default=ToolApprovalPolicy.dangerously_skip_all(),
            **option,
        )

    @agent.accepts
    async def ask(self, message: TextMessage) -> TextReply:
        """Run one streaming model call and reply with its text."""
        text = await workflow.execute_activity(
            stream_model_call,
            self._runner.current_stream_context,
            start_to_close_timeout=timedelta(seconds=30),
        )
        return TextReply(text=text)


@pytest_asyncio.fixture
async def env_and_queue():
    env = await WorkflowEnvironment.start_time_skipping(data_converter=pydantic_data_converter)
    task_queue = f"stream-model-deltas-{uuid.uuid4()}"
    async with Worker(
        env.client,
        task_queue=task_queue,
        workflows=[DeltaProbeAgent],
        activities=[stream_model_call],
        workflow_runner=UnsandboxedWorkflowRunner(),
    ):
        try:
            yield env, task_queue
        finally:
            await env.shutdown()


async def _run_one_turn(
    client: Client, task_queue: str, data: DeltaProbeData, config: AgentConfig | None = None
) -> tuple[WorkflowHandle, list[AgentEvent]]:
    handle = await client.start_workflow(
        "DeltaProbeAgent",
        args=[config or AgentConfig(), data],
        id=f"DeltaProbeAgent-{uuid.uuid4()}",
        task_queue=task_queue,
    )
    await handle.execute_update(
        SEND_AGENT_MESSAGE_UPDATE,
        AgentMessage(type="ask", payload={"text": "hi"}),
        result_type=AgentMessageReply,
    )
    return handle, await asyncio.wait_for(_read_turn(client, handle.id), timeout=30)


async def _read_turn(client: Client, workflow_id: str) -> list[AgentEvent]:
    events: list[AgentEvent] = []
    stream = WorkflowStreamClient.create(client, workflow_id).subscribe(
        topics=["turn_events"],
        from_offset=0,
        result_type=AgentEvent,
        poll_cooldown=timedelta(milliseconds=10),
    )
    async for item in stream:
        events.append(item.data)
        if item.data.event.type == AgentEventType.TURN_END:
            break
    return events


async def _signaled_event_types(handle: WorkflowHandle) -> list[str]:
    """The type of every event the workflow received by Signal, read from its History.

    A stream publish Signal carries a batch of entries, each a base64-encoded ``Payload`` holding
    one ``AgentEvent``.
    """
    types: list[str] = []
    async for event in handle.fetch_history_events():
        if event.event_type != EventType.EVENT_TYPE_WORKFLOW_EXECUTION_SIGNALED:
            continue
        for signal_payload in event.workflow_execution_signaled_event_attributes.input.payloads:
            for entry in json.loads(signal_payload.data).get("items", []):
                payload = Payload()
                payload.ParseFromString(base64.b64decode(entry["data"]))
                types.append(json.loads(payload.data)["event"]["type"])
    return types


@pytest.mark.parametrize(
    ("data", "config"),
    [
        (DeltaProbeData(stream_model_deltas_default=False), AgentConfig()),
        (DeltaProbeData(), AgentConfig(stream_model_deltas=False)),
        (DeltaProbeData(stream_model_deltas_default=True), AgentConfig(stream_model_deltas=False)),
    ],
    ids=["agent_default_off", "caller_off", "caller_off_overrides_agent_default_on"],
)
async def test_turning_model_deltas_off_drops_them_from_the_stream_and_history(
    env_and_queue, data, config
):
    env, task_queue = env_and_queue
    handle, events = await _run_one_turn(env.client, task_queue, data, config)

    types = [e.event.type for e in events]
    assert not MODEL_DELTA_TYPES & set(types)
    assert AgentEventType.MODEL_INTERACTION_STARTED in types
    assert AgentEventType.TOOL_PROGRESS_DELTA in types
    assert AgentEventType.MODEL_INTERACTION_ENDED in types
    (end,) = [e.event for e in events if isinstance(e.event, MessageHandlerEnd)]
    assert end.output == {"text": "Hello"}

    signaled = set(await _signaled_event_types(handle))
    assert AgentEventType.TOOL_PROGRESS_DELTA in signaled
    assert not MODEL_DELTA_TYPES & signaled


@pytest.mark.parametrize(
    ("data", "config"),
    [
        (DeltaProbeData(), AgentConfig()),
        (DeltaProbeData(stream_model_deltas_default=True), AgentConfig()),
        (DeltaProbeData(stream_model_deltas_default=False), AgentConfig(stream_model_deltas=True)),
    ],
    ids=["default", "agent_default_on", "caller_on_overrides_agent_default_off"],
)
async def test_model_deltas_stream_by_default_and_when_turned_on(env_and_queue, data, config):
    env, task_queue = env_and_queue
    handle, events = await _run_one_turn(env.client, task_queue, data, config)

    assert MODEL_DELTA_TYPES <= {e.event.type for e in events}
    assert MODEL_DELTA_TYPES <= set(await _signaled_event_types(handle))


def test_a_stream_context_written_before_the_option_existed_keeps_streaming():
    context = TurnStreamContext.model_validate(
        {"turn_id": "t", "turn_number": 1, "agent_id": "a", "scope": {"parent": None, "current": None}}
    )
    assert context.stream_model_deltas is True
