import uuid
from datetime import timedelta

from temporalio import activity, workflow
from temporalio.common import RetryPolicy
from temporalio.contrib.pydantic import pydantic_data_converter
from temporalio.contrib.workflow_streams import WorkflowStream
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import UnsandboxedWorkflowRunner, Worker
from temporalio.workflow import ActivityConfig

from temporal_agent_kit import AgentWorkflowRunner, agent
from temporal_agent_kit.agent_client import AgentClient
from temporal_agent_kit.agent_protocol import (
    AgentConfig,
    AgentEvent,
    ModelInteraction,
    ModelInteractionStarted,
    TextMessage,
    TextReply,
    Tool,
    ToolApprovalPolicy,
    ToolStartEvent,
)
from temporal_agent_kit.publishers import ModelInteractionPublisher
from temporal_agent_kit.stream_context import TurnStreamContext

_RETRY = ActivityConfig(
    start_to_close_timeout=timedelta(seconds=5),
    retry_policy=RetryPolicy(maximum_attempts=2, initial_interval=timedelta(milliseconds=10)),
)


@activity.defn
async def model(ctx: TurnStreamContext, fail_first: bool) -> None:
    async with ModelInteractionPublisher(ctx):
        if fail_first and activity.info().attempt == 1:
            raise RuntimeError("retry")


@agent.activity_tool_defn(activity_config=_RETRY)
async def tool(fail_first: bool = False) -> str:
    if fail_first and activity.info().attempt == 1:
        raise RuntimeError("retry")

    return "ok"


@agent.defn
class ScopeAgent:
    @agent.init
    def __init__(self, config: AgentConfig) -> None:
        self.runner = AgentWorkflowRunner(
            config,
            stream=WorkflowStream(),
            approval_policy_default=ToolApprovalPolicy.dangerously_skip_all(),
        )

    @agent.model_interaction()
    async def call_model(self) -> None:
        await workflow.execute_activity(
            model, args=[self.runner.current_stream_context, False], **_RETRY
        )

    @agent.model_interaction(new_scope=True)
    async def call_standalone_model(self) -> None:
        await workflow.execute_activity(
            model, args=[self.runner.current_stream_context, True], **_RETRY
        )

    @agent.tool_defn()
    async def outer_tool(self) -> str:
        return await self.runner.run_tool(tool, tool_id="inner")

    @agent.react_loop()
    async def react_loop(self) -> None:
        for tool_id in ("tool-1", "tool-2"):
            await self.call_model()
            await self.runner.run_tool(tool, tool_id=tool_id)

    @agent.tool_defn()
    async def standalone_tool(self) -> None:
        await self.react_loop()

    @agent.accepts
    async def probe(self, message: TextMessage) -> TextReply:
        """Run a model retry, a tool retry, a ReAct loop, or a standalone tool."""
        if message.text == "model_retry":
            await self.call_standalone_model()
        elif message.text == "tool_retry":
            await self.runner.run_tool(tool, tool_id="tool-1", fail_first=True)
        elif message.text == "nested_tools":
            await self.runner.run_tool(self.outer_tool, tool_id="outer")
        elif message.text == "react_loop":
            await self.react_loop()
        elif message.text == "standalone_tool":
            await self.runner.run_tool(self.standalone_tool, tool_id="outer")

        return TextReply(text="ok")


async def probe(text: str):
    queue = str(uuid.uuid4())
    async with await WorkflowEnvironment.start_time_skipping(
        data_converter=pydantic_data_converter
    ) as env:
        async with Worker(
            env.client,
            task_queue=queue,
            workflows=[ScopeAgent],
            activities=[model, agent.tool_activity(tool)],
            workflow_runner=UnsandboxedWorkflowRunner(),
        ):
            handle = await env.client.start_workflow(
                ScopeAgent.run, AgentConfig(), id=queue, task_queue=queue
            )
            stream = await AgentClient(env.client, handle.id).send_message(
                "probe", {"text": text}, on_item=lambda item, _: item
            )
            events = []
            async for item in stream:
                assert isinstance(item, AgentEvent), str(item)
                events.append(item.event)

            return events


async def test_model_interaction_id_survives_activity_retry():
    events = await probe("model_retry")

    model_interaction_ids = [
        event.model_interaction_id for event in events if isinstance(event, ModelInteractionStarted)
    ]

    assert len(model_interaction_ids) == 2
    assert model_interaction_ids[0] == model_interaction_ids[1]


async def test_tool_id_survives_activity_retry():
    events = await probe("tool_retry")

    tool_ids = [event.tool_id for event in events if isinstance(event, ToolStartEvent)]

    assert tool_ids == ["tool-1", "tool-1"]


async def test_standalone_tool_parents_the_tool_it_calls_directly():
    events = await probe("nested_tools")

    outer, inner = [event for event in events if isinstance(event, ToolStartEvent)]

    assert outer.parent is None
    assert inner.parent == Tool(tool_id=outer.tool_id)


async def test_react_loop_parents_each_tool_to_its_model_interaction():
    events = await probe("react_loop")

    models = [event for event in events if isinstance(event, ModelInteractionStarted)]
    tools = [event for event in events if isinstance(event, ToolStartEvent)]

    assert tools[0].parent == ModelInteraction(model_interaction_id=models[0].model_interaction_id)
    assert tools[1].parent == ModelInteraction(model_interaction_id=models[1].model_interaction_id)


async def test_standalone_tool_parents_the_model_interactions_in_its_react_loop():
    events = await probe("standalone_tool")

    standalone_tool = next(event for event in events if isinstance(event, ToolStartEvent))
    models = [event for event in events if isinstance(event, ModelInteractionStarted)]

    assert models[0].parent == Tool(tool_id=standalone_tool.tool_id)
    assert models[1].parent == Tool(tool_id=standalone_tool.tool_id)
