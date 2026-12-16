# ABOUTME: The scripted integration: a test-only agent whose inner loop plays a Script instead
# of calling a model. It publishes the events a model integration would (model interactions,
# reply deltas, tool requests), exactly as the script states them, and leaves everything else to
# the harness core, through the public authoring API only.

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import timedelta
from typing import Any

from pydantic import BaseModel
from temporalio import workflow
from temporalio.contrib.workflow_streams import WorkflowStream
from temporalio.workflow import ActivityConfig

from temporal_agent_kit import AgentWorkflowRunner, agent
from temporal_agent_kit.agent_protocol import (
    AgentConfig,
    AutoApprovalContext,
    AutoApprovalCriteria,
    AutoApprovalCriteriaSet,
    AutoApprovalDecision,
    MidTurn,
    ModelInteraction,
    ModelInteractionEnded,
    ModelInteractionStarted,
    ReplyDelta,
    ToolApprovalPolicy,
    ToolRequested,
)
from temporal_agent_kit.agent_workflow import Injected
from temporal_agent_kit.state import AgentState
from temporal_agent_kit.stream_context import (
    ModelInteractionScope,
    ModelInteractionScopeOptions,
    run_with_scope,
)
from tests.conformance.script import (
    ModelCall,
    ModelStep,
    RaiseStep,
    Script,
    ScriptReply,
    StandaloneToolCallStep,
    StateDeleteStep,
    StateSetStep,
    SteerStep,
    SubagentSendStep,
    SubagentStartStep,
    SubagentStopStep,
    ToolCall,
)

SCRIPTED_AGENT = "ScriptedAgent"


async def _run_tool(runner: AgentWorkflowRunner, call: ToolCall) -> None:
    try:
        await runner.run_tool(
            call.id,
            TOOLS[call.name],
            **call.args,
            injections={"model_calls": call.model_calls},
        )
    except Exception:  # noqa: BLE001 — a failed call is the model's next input
        pass


async def _simulate_model_call(runner: AgentWorkflowRunner, call: ModelCall) -> list[str]:
    runner.prepare_model_interaction(model_interaction_id=call.id)
    runner.publish(
        ModelInteractionStarted(
            model_interaction_id=call.id,
            model=call.model,
            parent=ModelInteractionScope.get().parent,
        )
    )
    for chunk in call.reply:
        runner.publish(ReplyDelta(model_interaction_id=call.id, text=chunk))
    for tc in call.tool_calls:
        runner.publish(
            ToolRequested(
                tool_id=tc.id,
                tool_name=tc.name,
                tool_input=tc.args,
                parent=ModelInteraction(model_interaction_id=call.id),
            )
        )
    runner.publish(
        ModelInteractionEnded(model_interaction_id=call.id, model=call.model, usage=call.usage)
    )

    for tc in call.tool_calls:
        await _run_tool(runner, tc)
        runner.claim_steering(tool_id=tc.id)
    return list(call.reply)


@agent.activity_tool_defn(
    activity_config=ActivityConfig(start_to_close_timeout=timedelta(seconds=30)),
)
async def add(a: int, b: int) -> int:
    """Add two integers."""
    return a + b


class Entry(BaseModel):
    key: str
    tags: list[str]
    count: int
    found: bool
    note: str | None = None


@agent.activity_tool_defn(
    activity_config=ActivityConfig(start_to_close_timeout=timedelta(seconds=30)),
)
async def lookup(key: str) -> Entry:
    """Look up an entry: a structured result."""
    return Entry(key=key, tags=["a", "b"], count=2, found=True)


@agent.tool_defn()
async def echo(text: str) -> str:
    """Return the text unchanged."""
    return text


@agent.tool_defn()
async def noop(text: str) -> None:
    """Do nothing: no result."""


@agent.tool_defn()
async def fail(message: str) -> str:
    """Fail with the message."""
    raise ValueError(message)


@agent.tool_defn()
async def gated(action: str) -> str:
    """An action the approval policy gates."""
    return f"done: {action}"


@agent.tool_defn()
async def call_model(model_calls: Injected[list[ModelCall]]) -> str:
    """Make model calls of its own and return what they replied."""
    runner = AgentWorkflowRunner.get()
    reply: list[str] = []
    for call in model_calls:
        reply.extend(
            await run_with_scope(
                _simulate_model_call(runner, call), options=ModelInteractionScopeOptions()
            )
        )
    return "".join(reply)


@agent.callback_tool_defn()
async def ask_client(question: str) -> str:
    """Ask the attached client a question."""
    ...


TOOLS: dict[str, Callable[..., Awaitable[Any]]] = {
    "add": add,
    "lookup": lookup,
    "echo": echo,
    "noop": noop,
    "fail": fail,
    "gated": gated,
    "ask_client": ask_client,
    "call_model": call_model,
}

CRITERIA = AutoApprovalCriteria(
    sets={
        "actions": AutoApprovalCriteriaSet(
            effect=(
                "Runs the named action, such as a deploy or a delete. A delete cannot be undone."
            ),
            escalate_when=("The action deletes something.",),
        )
    },
    default="actions",
)


async def evaluate_until_cancelled(ctx: AutoApprovalContext) -> AutoApprovalDecision:
    await workflow.wait_condition(lambda: False)
    raise AssertionError("unreachable")


class Entries(AgentState):
    values: dict[str, str] = {}


@agent.defn(name=SCRIPTED_AGENT)
class ScriptedAgent:
    entries = agent.state(Entries)

    @agent.init
    def __init__(self, config: AgentConfig) -> None:
        self._runner = AgentWorkflowRunner(
            config,
            stream=WorkflowStream(),
            approval_policy_default=ToolApprovalPolicy.allow_tools(
                ["add", "lookup", "echo", "noop", "fail", "ask_client", "call_model"]
            ),
            auto_approval_criteria_default=CRITERIA,
            auto_mode_evaluator=evaluate_until_cancelled,
        )
        self._subagents: dict[str, str] = {}

    @agent.teardown
    async def hold_open(self) -> None:
        """Keep a closed agent's workflow running, so a message sent after close reaches the
        agent and is refused by it rather than by the server for a completed workflow."""
        await workflow.wait_condition(lambda: False)

    @agent.accepts(mid_turn=MidTurn.REJECT)
    async def run_reject(self, script: Script) -> ScriptReply:
        """Play the script; refused while a turn is open."""
        return await self._play(script)

    @agent.accepts(mid_turn=MidTurn.ENQUEUE)
    async def run_enqueue(self, script: Script) -> ScriptReply:
        """Play the script; queued behind an open turn."""
        return await self._play(script)

    @agent.accepts(mid_turn=MidTurn.ACCEPT)
    async def run_accept(self, script: Script) -> ScriptReply:
        """Play the script; joins an open turn."""
        return await self._play(script)

    async def _play(self, script: Script) -> ScriptReply:
        reply: list[str] = []
        for step in script.steps:
            match step:
                case ModelStep():
                    reply.extend(
                        await run_with_scope(
                            _simulate_model_call(self._runner, step),
                            options=ModelInteractionScopeOptions(),
                        )
                    )
                case StandaloneToolCallStep():
                    await _run_tool(self._runner, step)
                case SteerStep():
                    self._runner.steer(step.text)
                case StateSetStep():
                    with self.entries.mutate() as d:
                        d.values[step.key] = step.value
                case StateDeleteStep():
                    with self.entries.mutate() as d:
                        del d.values[step.key]
                case SubagentStartStep():
                    info = workflow.info()
                    self._subagents[step.name] = await self._runner.start_subagent(
                        "scripted", info.workflow_type, info.task_queue
                    )
                case SubagentSendStep():
                    try:
                        await self._runner.run_subagent_turn(
                            self._subagents[step.name],
                            step.handler,
                            step.script.model_dump(mode="json"),
                        )
                    except Exception:  # noqa: BLE001 — a failed turn is the model's next input
                        pass
                case SubagentStopStep():
                    await self._runner.stop_subagent(self._subagents.pop(step.name))
                case RaiseStep():
                    raise RuntimeError(step.message)
        return ScriptReply(text="".join(reply))
