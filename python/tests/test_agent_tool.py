# ABOUTME: End-to-end tests for the @agent.activity_tool_defn / @agent.tool_defn
# decorators + run_tool, run against the Temporal time-skipping test server (the only
# faithful way — the activity-side publishing path only exists when a real activity
# executes). Validates that:
#   * an ACTIVITY tool (@agent.activity_tool_defn) publishes tool_start/tool_end from
#     INSIDE its activity, carrying the call id run_tool parked for it;
#   * a WORKFLOW tool (@agent.tool_defn) publishes the same lifecycle in-process;
#   * each invocation's events carry the per-call tool_id (the same tool run twice
#     gets two distinct ids), proving the ambient tool call is per-call.
#
# Run with: uv run pytest harness/test_agent_tool.py -v

from __future__ import annotations

import asyncio
import uuid
from datetime import timedelta

import pytest_asyncio
from pydantic import BaseModel
from temporalio import workflow
from temporalio.client import Client
from temporalio.common import RetryPolicy
from temporalio.contrib.pydantic import pydantic_data_converter
from temporalio.contrib.workflow_streams import WorkflowStream, WorkflowStreamClient
from temporalio.exceptions import ActivityError, ApplicationError
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import UnsandboxedWorkflowRunner, Worker
from temporalio.workflow import ActivityConfig

from temporal_agent_kit import AgentWorkflowRunner, agent
from temporal_agent_kit.agent_protocol import (
    SEND_AGENT_MESSAGE_UPDATE,
    TURN_EVENTS_TOPIC,
    AgentConfig,
    AgentEvent,
    AgentEventType,
    AgentMessage,
    TextMessage,
    TextReply,
    ToolApprovalPolicy,
    AgentMessageReply,
    Tool,
    ToolCancellationRequested,
    ToolCancelled,
    ToolErrorEvent,
    ToolEvent,
    ToolStartEvent,
)
from temporal_agent_kit.agent import Injected
from temporal_agent_kit.agent_workflow import _injected_param_names
from temporal_agent_kit.plugin import AgentKitPlugin


# ---------------------------------------------------------------------------
# Tools under test
# ---------------------------------------------------------------------------


class LookupTools:
    def __init__(self, prefix: str) -> None:
        self.prefix = prefix

    @agent.activity_tool_defn()
    async def lookup(self, input: TextMessage) -> str:
        return f"{self.prefix}:{input.text}"


@agent.tool_defn()
async def echo_workflow_tool(text: str) -> str:
    """A workflow tool: runs inline in the workflow, publishes in-process."""
    return f"wf:{text}"


class Receipt(BaseModel):
    order_id: str
    amount_cents: int
    tags: list[str]
    note: str | None = None


@agent.activity_tool_defn()
async def issue_receipt(order_id: str) -> Receipt:
    """An activity tool with a structured result."""
    return Receipt(order_id=order_id, amount_cents=1250, tags=["refund", "card"])


@agent.tool_defn()
async def record_nothing(text: str) -> None:
    """A workflow tool with no result."""


class _Opaque:
    pass


@agent.tool_defn()
async def return_opaque(text: str) -> object:
    """A workflow tool whose result has no JSON form."""
    return _Opaque()


@agent.tool_defn()
async def return_nan(text: str) -> dict[str, float]:
    """A workflow tool whose result holds a float JSON can't carry."""
    return {"ratio": float("nan")}


@agent.tool_defn()
async def wait_forever(text: str) -> str:
    """A workflow tool that never finishes on its own."""
    await workflow.wait_condition(lambda: False)
    return text


@agent.tool_defn()
async def run_inner_tool(text: str) -> str:
    """A workflow tool that runs another tool, like Code Mode's run_code."""
    return await AgentWorkflowRunner.get().run_tool(wait_forever, text, tool_id="inner")


@agent.activity_tool_defn()
async def activity_until_cancelled(text: str) -> None:
    """An activity tool that runs until it is cancelled."""
    await asyncio.Event().wait()


@agent.activity_tool_defn(
    activity_config=ActivityConfig(
        start_to_close_timeout=timedelta(seconds=1),
        retry_policy=RetryPolicy(maximum_attempts=1),
    )
)
async def activity_never_reporting_back(text: str) -> None:
    """An activity tool that never reports back, like one whose worker died."""
    await asyncio.Event().wait()


# ---------------------------------------------------------------------------
# Probe workflow: each text turn runs the activity tool twice + the workflow tool
# ---------------------------------------------------------------------------


class CancelMessage(TextMessage):
    """Whether to publish a cancellation request before cancelling."""

    requested: bool = True


@agent.defn
class ToolProbeAgent:
    @agent.init
    def __init__(self, config: AgentConfig) -> None:
        self._runner = AgentWorkflowRunner(
            config,
            stream=WorkflowStream(),
            approval_policy_default=ToolApprovalPolicy.dangerously_skip_all(),
        )

    @agent.accepts
    async def probe(self, message: TextMessage) -> TextReply:
        """Run the activity tool twice + the workflow tool, then reply."""
        text = message.text

        # Activity tool: run_tool parks the per-call id, the decorator's
        # dispatcher executes the durable activity and ferries the
        # TurnStreamContext in. Two calls → two distinct ids.
        await self._runner.run_tool(LookupTools("workflow").lookup, message, tool_id="act-1")
        await self._runner.run_tool(LookupTools.lookup, message)

        # Workflow tool: invoked directly; publishes inline.
        await self._runner.run_tool(echo_workflow_tool, text, tool_id="wf-1")

        return TextReply(text=f"done:{text}")

    @agent.accepts
    async def probe_outputs(self, message: TextMessage) -> TextReply:
        """Run tools whose results are a model, nothing, and two values with no JSON form."""
        await self._runner.run_tool(issue_receipt, message.text, tool_id="receipt")
        await self._runner.run_tool(record_nothing, message.text, tool_id="nothing")
        failures: list[str] = []
        for tool_id, tool in (("opaque", return_opaque), ("nan", return_nan)):
            try:
                await self._runner.run_tool(tool, message.text, tool_id=tool_id)
            except ApplicationError as e:
                failures.append(f"{tool_id}:{e.type}")
        return TextReply(text=" ".join(failures))

    @agent.accepts
    async def probe_cancel(self, message: CancelMessage) -> TextReply:
        """Cancel a tool while the tool it runs is still in progress, saying why unless told not to."""
        task = self._runner.run_tool(run_inner_tool, message.text, tool_id="outer")

        await workflow.sleep(1)
        if message.requested:
            self._runner.publish(
                ToolCancellationRequested(
                    tool_id="outer", tool_name="run_inner_tool", reason="failover"
                )
            )

        task.cancel()
        try:
            await task
            return TextReply(text="finished")
        except asyncio.CancelledError:
            return TextReply(text="cancelled")

    @agent.accepts
    async def probe_cancel_activity_tool(self, message: CancelMessage) -> TextReply:
        """Cancel an activity tool while its activity is running, saying why unless told not to."""
        task = self._runner.run_tool(activity_until_cancelled, message.text, tool_id="call")

        await workflow.sleep(1)
        if message.requested:
            self._runner.publish(
                ToolCancellationRequested(
                    tool_id="call", tool_name="activity_until_cancelled", reason="failover"
                )
            )

        task.cancel()
        try:
            await task
            return TextReply(text="finished")
        except ActivityError:
            return TextReply(text="cancelled")

    @agent.accepts
    async def probe_activity_never_reporting_back(self, message: TextMessage) -> TextReply:
        """Run an activity tool that times out."""
        try:
            await self._runner.run_tool(activity_never_reporting_back, message.text, tool_id="call")
            return TextReply(text="finished")
        except ActivityError:
            return TextReply(text="failed")


# ---------------------------------------------------------------------------
# Fixture + helpers
# ---------------------------------------------------------------------------


@pytest_asyncio.fixture
async def client_and_queue():
    env = await WorkflowEnvironment.start_time_skipping(
        data_converter=pydantic_data_converter
    )
    task_queue = f"agent-tool-test-{uuid.uuid4()}"
    async with Worker(
        env.client,
        task_queue=task_queue,
        workflows=[ToolProbeAgent],
        plugins=[AgentKitPlugin(tools=[LookupTools("worker").lookup])],
        activities=[
            agent.tool_activity(issue_receipt),
            agent.tool_activity(activity_until_cancelled),
            agent.tool_activity(activity_never_reporting_back),
        ],
        workflow_runner=UnsandboxedWorkflowRunner(),
    ):
        try:
            yield env.client, task_queue
        finally:
            await env.shutdown()


async def _collect_until_turn_end(
    client: Client, workflow_id: str
) -> list[AgentEvent]:
    stream = WorkflowStreamClient.create(client, workflow_id)
    events: list[AgentEvent] = []
    async for item in stream.subscribe(
        topics=[TURN_EVENTS_TOPIC],
        from_offset=0,
        result_type=AgentEvent,
        poll_cooldown=timedelta(milliseconds=10),
    ):
        envelope: AgentEvent = item.data
        events.append(envelope)
        if envelope.event.type == AgentEventType.TURN_END:
            break
    return events


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


async def test_activity_and_workflow_tools_publish_lifecycle(client_and_queue):
    client, task_queue = client_and_queue
    handle = await client.start_workflow(
        ToolProbeAgent.run,  # type: ignore[attr-defined]  # added by @agent.defn
        AgentConfig(),
        id=f"ToolProbeAgent-{uuid.uuid4()}",
        task_queue=task_queue,
    )
    await handle.execute_update(
        SEND_AGENT_MESSAGE_UPDATE,
        AgentMessage(type="probe", payload={"text": "ping"}),
        result_type=AgentMessageReply,
    )

    events = await _collect_until_turn_end(client, handle.id)

    starts = [e.event for e in events if e.event.type == AgentEventType.TOOL_START]
    ends = [e.event for e in events if e.event.type == AgentEventType.TOOL_END]

    # Two activity-tool calls + one workflow-tool call, each a start + an end.
    by_id_start = {s.tool_id: s for s in starts}
    by_id_end = {e.tool_id: e for e in ends}
    (generated_id,) = by_id_start.keys() - {"act-1", "wf-1"}
    assert uuid.UUID(generated_id).version == 4
    assert by_id_start[generated_id].tool_name == "lookup"
    assert by_id_end[generated_id].tool_output == "worker:ping"
    assert by_id_start.keys() == by_id_end.keys()

    # Activity tool: name + input captured inside the activity; output from the run.
    assert by_id_start["act-1"].tool_name == "lookup"
    assert by_id_start["act-1"].tool_input == {"input": {"text": "ping"}}
    assert by_id_end["act-1"].tool_output == "worker:ping"

    # Workflow tool: published in-process.
    assert by_id_start["wf-1"].tool_name == "echo_workflow_tool"
    assert by_id_start["wf-1"].tool_input == {"text": "ping"}
    assert by_id_end["wf-1"].tool_output == "wf:ping"

    # Every tool event belongs to turn 1, and start precedes end per tool.
    assert all(e.turn_number == 1 for e in events if e.event.type.startswith("tool_"))
    for tool_id in by_id_start:
        order = [
            e.event.type
            for e in events
            if getattr(e.event, "tool_id", None) == tool_id
        ]
        assert order == [AgentEventType.TOOL_START, AgentEventType.TOOL_END], (
            tool_id,
            order,
        )


async def test_tool_end_carries_the_result_as_json(client_and_queue):
    client, task_queue = client_and_queue
    handle = await client.start_workflow(
        ToolProbeAgent.run,  # type: ignore[attr-defined]  # added by @agent.defn
        AgentConfig(),
        id=f"ToolProbeAgent-{uuid.uuid4()}",
        task_queue=task_queue,
    )
    await handle.execute_update(
        SEND_AGENT_MESSAGE_UPDATE,
        AgentMessage(type="probe_outputs", payload={"text": "A-17"}),
        result_type=AgentMessageReply,
    )

    events = await _collect_until_turn_end(client, handle.id)
    ends = {e.event.tool_id: e.event for e in events if e.event.type == AgentEventType.TOOL_END}
    errors = {
        e.event.tool_id: e.event for e in events if e.event.type == AgentEventType.TOOL_ERROR
    }

    # A model is published as the JSON object it travels as, every field included.
    assert ends["receipt"].tool_output == {
        "order_id": "A-17",
        "amount_cents": 1250,
        "tags": ["refund", "card"],
        "note": None,
    }
    # No result is null, not "None".
    assert ends["nothing"].tool_output is None
    # A result with no JSON form fails the call instead of publishing a repr, and so does a
    # float JSON would turn into null.
    assert "opaque" not in ends and "nan" not in ends
    assert "_Opaque" in errors["opaque"].message
    assert errors["nan"].message.endswith(
        "tool 'return_nan' returned a value with no JSON form at $.ratio: nan"
    )
    [handler_end] = [
        e.event for e in events if e.event.type == AgentEventType.MESSAGE_HANDLER_END
    ]
    assert handler_end.output == {"text": "opaque:ToolOutputNotJson nan:ToolOutputNotJson"}


# ---------------------------------------------------------------------------
# Injected[...] parameter detection (pure unit tests)
# ---------------------------------------------------------------------------


def test_injected_param_names_detects_injected_annotations():
    """Parameters annotated Injected[...] are reported (these get hidden from the model
    and supplied by the workflow); ordinary parameters are not. Note this module uses
    `from __future__ import annotations`, so it also covers the stringized-annotation
    path that _injected_param_names must resolve."""

    async def fn(store: Injected[str], page_url: str, n: Injected[int] = 0) -> None: ...

    assert _injected_param_names(fn) == ("store", "n")


def test_injected_param_names_empty_when_none_injected():
    async def fn(page_url: str, limit: int = 5) -> None: ...

    assert _injected_param_names(fn) == ()


async def test_cancelled_tools_publish_cancellations_innermost_first(client_and_queue):
    client, task_queue = client_and_queue
    handle = await client.start_workflow(
        ToolProbeAgent.run,  # type: ignore[attr-defined]  # added by @agent.defn
        AgentConfig(),
        id=f"ToolProbeAgent-{uuid.uuid4()}",
        task_queue=task_queue,
    )
    await handle.execute_update(
        SEND_AGENT_MESSAGE_UPDATE,
        AgentMessage(type="probe_cancel", payload={"text": "ping"}),
        result_type=AgentMessageReply,
    )

    events = await _collect_until_turn_end(client, handle.id)

    assert [e.event for e in events if isinstance(e.event, ToolEvent)] == [
        ToolStartEvent(
            tool_id="outer",
            tool_name="run_inner_tool",
            tool_input={"text": "ping"},
        ),
        ToolStartEvent(
            tool_id="inner",
            tool_name="wait_forever",
            tool_input={"text": "ping"},
            parent=Tool(tool_id="outer"),
        ),
        ToolCancellationRequested(tool_id="outer", tool_name="run_inner_tool", reason="failover"),
        ToolCancelled(
            tool_id="inner",
            tool_name="wait_forever",
        ),
        ToolCancelled(
            tool_id="outer",
            tool_name="run_inner_tool",
        ),
    ]


async def test_cancelled_activity_tool_publishes_a_cancellation(client_and_queue):
    client, task_queue = client_and_queue
    handle = await client.start_workflow(
        ToolProbeAgent.run,  # type: ignore[attr-defined]  # added by @agent.defn
        AgentConfig(),
        id=f"ToolProbeAgent-{uuid.uuid4()}",
        task_queue=task_queue,
    )
    await handle.execute_update(
        SEND_AGENT_MESSAGE_UPDATE,
        AgentMessage(type="probe_cancel_activity_tool", payload={"text": "ping"}),
        result_type=AgentMessageReply,
    )

    events = await _collect_until_turn_end(client, handle.id)

    assert [e.event for e in events if isinstance(e.event, ToolEvent)] == [
        ToolStartEvent(
            tool_id="call",
            tool_name="activity_until_cancelled",
            tool_input={"text": "ping"},
        ),
        ToolCancellationRequested(
                tool_id="call", tool_name="activity_until_cancelled", reason="failover"
            ),
        ToolCancelled(
            tool_id="call",
            tool_name="activity_until_cancelled",
        ),
    ]


async def test_tools_cancelled_without_a_request_publish_cancellations(client_and_queue):
    """A cancel from outside the application, such as a cancelled workflow, has no request."""
    client, task_queue = client_and_queue
    handle = await client.start_workflow(
        ToolProbeAgent.run,  # type: ignore[attr-defined]  # added by @agent.defn
        AgentConfig(),
        id=f"ToolProbeAgent-{uuid.uuid4()}",
        task_queue=task_queue,
    )
    await handle.execute_update(
        SEND_AGENT_MESSAGE_UPDATE,
        AgentMessage(type="probe_cancel", payload={"text": "ping", "requested": False}),
        result_type=AgentMessageReply,
    )

    events = await _collect_until_turn_end(client, handle.id)

    assert [e.event for e in events if isinstance(e.event, ToolEvent)] == [
        ToolStartEvent(
            tool_id="outer",
            tool_name="run_inner_tool",
            tool_input={"text": "ping"},
        ),
        ToolStartEvent(
            tool_id="inner",
            tool_name="wait_forever",
            tool_input={"text": "ping"},
            parent=Tool(tool_id="outer"),
        ),
        ToolCancelled(
            tool_id="inner",
            tool_name="wait_forever",
        ),
        ToolCancelled(
            tool_id="outer",
            tool_name="run_inner_tool",
        ),
    ]


async def test_activity_tool_cancelled_without_a_request_publishes_a_cancellation(client_and_queue):
    """A cancel from outside the application, such as a cancelled workflow, has no request."""
    client, task_queue = client_and_queue
    handle = await client.start_workflow(
        ToolProbeAgent.run,  # type: ignore[attr-defined]  # added by @agent.defn
        AgentConfig(),
        id=f"ToolProbeAgent-{uuid.uuid4()}",
        task_queue=task_queue,
    )
    await handle.execute_update(
        SEND_AGENT_MESSAGE_UPDATE,
        AgentMessage(type="probe_cancel_activity_tool", payload={"text": "ping", "requested": False}),
        result_type=AgentMessageReply,
    )

    events = await _collect_until_turn_end(client, handle.id)

    assert [e.event for e in events if isinstance(e.event, ToolEvent)] == [
        ToolStartEvent(
            tool_id="call",
            tool_name="activity_until_cancelled",
            tool_input={"text": "ping"},
        ),
        ToolCancelled(
            tool_id="call",
            tool_name="activity_until_cancelled",
        ),
    ]


async def test_activity_tool_timeout_publishes_an_error(client_and_queue):
    client, task_queue = client_and_queue
    handle = await client.start_workflow(
        ToolProbeAgent.run,  # type: ignore[attr-defined]  # added by @agent.defn
        AgentConfig(),
        id=f"ToolProbeAgent-{uuid.uuid4()}",
        task_queue=task_queue,
    )
    await handle.execute_update(
        SEND_AGENT_MESSAGE_UPDATE,
        AgentMessage(type="probe_activity_never_reporting_back", payload={"text": "ping"}),
        result_type=AgentMessageReply,
    )

    events = await _collect_until_turn_end(client, handle.id)

    assert [e.event for e in events if isinstance(e.event, ToolEvent)] == [
        ToolStartEvent(
            tool_id="call",
            tool_name="activity_never_reporting_back",
            tool_input={"text": "ping"},
        ),
        ToolErrorEvent(
            tool_id="call",
            tool_name="activity_never_reporting_back",
            message="Activity task timed out: Timeout",
        ),
    ]
