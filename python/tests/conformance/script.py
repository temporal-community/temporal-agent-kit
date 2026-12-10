# ABOUTME: The script the scripted integration plays in place of a model: one message's steps,
# and the events the integration itself must publish for them. Shared by the agent that plays a
# script and by the driver that checks the integration against it.

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, JsonValue

from temporal_agent_kit.agent_protocol.events import (
    AgentEventType,
    AgentStreamItem,
    ModelInteractionEnded,
    ModelInteractionStarted,
    ReplyDelta,
    TokenUsage,
    ToolRequested,
)

Handler = Literal["run_reject", "run_enqueue", "run_accept"]
"""The scripted agent's handlers, one per ``MidTurn`` mode."""

ToolName = Literal["add", "lookup", "echo", "noop", "fail", "gated", "ask_client", "call_model"]

INTEGRATION_EVENT_TYPES = frozenset(
    {
        AgentEventType.MODEL_INTERACTION_STARTED,
        AgentEventType.MODEL_INTERACTION_ENDED,
        AgentEventType.REPLY_DELTA,
        AgentEventType.TOOL_REQUESTED,
    }
)
"""The event types the integration publishes; the core publishes every other one."""


class _Step(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class ToolCall(_Step):
    """One tool call a model interaction requests."""

    id: str
    name: ToolName
    args: dict[str, JsonValue] = {}
    model_calls: list[ModelCall] = []

    def events(self) -> list[AgentStreamItem]:
        return [event for call in self.model_calls for event in call.events(parent_tool_id=self.id)]


class ModelCall(_Step):
    """One model interaction streaming ``reply`` and requesting ``tool_calls``, which then run."""

    id: str
    model: str = "scripted"
    reply: list[str] = []
    tool_calls: list[ToolCall] = []
    usage: TokenUsage | None = None

    def interaction_events(self, parent_tool_id: str | None) -> list[AgentStreamItem]:
        return [
            ModelInteractionStarted(
                model_interaction_id=self.id, model=self.model, parent_tool_id=parent_tool_id
            ),
            *(ReplyDelta(model_interaction_id=self.id, text=chunk) for chunk in self.reply),
            *(
                ToolRequested(
                    model_interaction_id=self.id,
                    tool_id=tc.id,
                    tool_name=tc.name,
                    tool_input=tc.args,
                )
                for tc in self.tool_calls
            ),
            ModelInteractionEnded(model_interaction_id=self.id, model=self.model, usage=self.usage),
        ]

    def events(self, parent_tool_id: str | None) -> list[AgentStreamItem]:
        return [
            *self.interaction_events(parent_tool_id),
            *(event for tc in self.tool_calls for event in tc.events()),
        ]


class ModelStep(ModelCall):
    """One top-level model interaction step."""

    step: Literal["model"] = "model"


class StandaloneToolCallStep(ToolCall):
    """One standalone tool call the agent's code makes, outside any model interaction."""

    step: Literal["standalone_tool_call"] = "standalone_tool_call"


class StateSetStep(_Step):
    step: Literal["state_set"] = "state_set"
    key: str
    value: str


class StateDeleteStep(_Step):
    step: Literal["state_delete"] = "state_delete"
    key: str


class SubagentStartStep(_Step):
    step: Literal["subagent_start"] = "subagent_start"
    name: str


class SubagentSendStep(_Step):
    step: Literal["subagent_send"] = "subagent_send"
    name: str
    handler: Handler = "run_reject"
    script: Script


class SubagentStopStep(_Step):
    step: Literal["subagent_stop"] = "subagent_stop"
    name: str


class SteerStep(_Step):
    """The handler steers the open turn with ``text`` (``runner.steer``)."""

    step: Literal["steer"] = "steer"
    text: str


class RaiseStep(_Step):
    """The handler raises ``message``; later steps never run."""

    step: Literal["raise"] = "raise"
    message: str


Step = Annotated[
    ModelStep
    | StandaloneToolCallStep
    | StateSetStep
    | StateDeleteStep
    | SubagentStartStep
    | SubagentSendStep
    | SubagentStopStep
    | SteerStep
    | RaiseStep,
    Field(discriminator="step"),
]


class Script(BaseModel):
    """The steps one message plays, in order."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    steps: list[Step]


ToolCall.model_rebuild()
ModelCall.model_rebuild()
ModelStep.model_rebuild()
StandaloneToolCallStep.model_rebuild()
SubagentSendStep.model_rebuild()


class ScriptReply(BaseModel):
    """The text every model step of the script streamed."""

    text: str


def integration_events(script: Script) -> list[AgentStreamItem]:
    """The events the integration publishes playing ``script``, in order."""
    events: list[AgentStreamItem] = []
    for step in script.steps:
        match step:
            case ModelStep():
                events.extend(step.events(parent_tool_id=None))
            case StandaloneToolCallStep():
                events.extend(step.events())
            case RaiseStep():
                break
            case _:
                pass
    return events
