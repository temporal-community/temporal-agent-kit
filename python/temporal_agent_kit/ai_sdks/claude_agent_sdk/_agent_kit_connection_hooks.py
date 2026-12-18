"""Publishes Claude Code's messages as Agent Kit events from the transport's Activities."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from claude_agent_sdk import AssistantMessage, StreamEvent, ToolUseBlock
from claude_agent_sdk._internal.message_parser import parse_message
from temporalio.claude_agent_sdk import ConnectionHooks, Output
from temporalio.exceptions import ApplicationError

from temporal_agent_kit.agent_protocol import (
    AgentStreamItem,
    ModelInteraction,
    ModelInteractionCancellationRequested,
    ModelInteractionCancelled,
    ModelInteractionEnded,
    ModelInteractionStarted,
    ReplyDelta,
    TextAnnotationDelta,
    ThoughtSummaryDelta,
    TokenUsage,
    Tool,
    ToolRequested,
)
from temporal_agent_kit.agent_workflow import AgentWorkflowRunner
from temporal_agent_kit.ai_sdks.claude_agent_sdk._agent_kit_mcp_server import (
    agent_kit_tool_name,
)
from temporal_agent_kit.stream_context import TurnStreamContext


def _model_interaction_parent(parent_tool_use_id: str | None, query_context: Any) -> Tool | None:
    if parent_tool_use_id is not None:
        return Tool(tool_id=parent_tool_use_id)

    if query_context is None:
        return None

    scope = TurnStreamContext.model_validate(query_context).scope
    current = scope.current if scope is not None else None
    assert current is None or isinstance(current, Tool)
    return current


@dataclass
class _ModelCall:
    """The model call in progress."""

    id: str = ""
    model: str | None = None
    usage: dict[str, int] = field(default_factory=dict)

    def add_usage(self, usage: dict[str, Any] | None) -> None:
        """Record the token counts in a usage. Claude sends running totals, so each replaces the last."""
        if usage is None:
            return
        assert isinstance(usage, dict)

        # Usage also holds non-count fields, such as server_tool_use and cache_creation.
        for key, value in usage.items():
            if isinstance(value, int):
                self.usage[key] = value

    def ended(self) -> ModelInteractionEnded:
        """The event that closes this call."""
        return ModelInteractionEnded(model_interaction_id=self.id, model=self.model, usage=self._token_usage())

    def _token_usage(self) -> TokenUsage | None:
        """Convert Claude's usage to TokenUsage, adding cached tokens back into the input."""
        if not self.usage:
            return None

        input_tokens = (
            self.usage.get("input_tokens", 0)
            + self.usage.get("cache_read_input_tokens", 0)
            + self.usage.get("cache_creation_input_tokens", 0)
        )
        output_tokens = self.usage.get("output_tokens")
        return TokenUsage(
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            cached_tokens=self.usage.get("cache_read_input_tokens"),
            total_tokens=input_tokens + (output_tokens or 0),
        )


class AgentKitConnectionHooks(ConnectionHooks):
    """Publishes Agent Kit events for Claude Code."""

    def __init__(self) -> None:
        self._model_call = _ModelCall()

    async def on_message(self, message: Output, query_context: Any) -> None:
        """Publish the Agent Kit events for one message from Claude Code."""
        match message.get("type"):
            case "stream_event":
                await self._publish_stream_event_message(message, query_context)
            case "assistant":
                await self._publish_tool_requests(message, query_context)
            case "result" if message.get("terminal_reason") in ("aborted_tools", "aborted_streaming"):
                raise ApplicationError("Claude Code was stopped mid-turn.")

    async def _publish(self, event: AgentStreamItem, query_context: Any) -> None:
        """Add an event for the message being published."""
        if query_context is None:
            return

        context = TurnStreamContext.model_validate(query_context)
        async with AgentWorkflowRunner.publisher_from_activity(context) as publisher:
            publisher.publish(event)

    async def _publish_tool_requests(self, message: Output, query_context: Any) -> None:
        """Publish a ToolRequested for each tool call in an assistant message. Claude Code sends it before running them."""
        assistant = parse_message(message)
        assert isinstance(assistant, AssistantMessage)

        # TODO: Publish subagent events.
        if assistant.parent_tool_use_id is not None:
            return

        for block in assistant.content:
            if isinstance(block, ToolUseBlock):
                assert self._model_call.id and assistant.message_id == self._model_call.id
                tool_name = agent_kit_tool_name(block.name) or block.name

                await self._publish(
                    ToolRequested(
                        tool_id=block.id,
                        tool_name=tool_name,
                        tool_input=block.input,
                        parent=ModelInteraction(model_interaction_id=self._model_call.id),
                    ),
                    query_context,
                )

    async def _publish_stream_event_message(self, message: Output, query_context: Any) -> None:
        """Publish the events for a stream_event message, which wraps one Anthropic API stream event."""
        stream_event = parse_message(message)
        assert isinstance(stream_event, StreamEvent)
        event = stream_event.event

        match event["type"]:
            case "message_start":
                self._model_call = _ModelCall(id=event["message"]["id"], model=event["message"].get("model"))
                self._model_call.add_usage(event["message"].get("usage"))

                await self._publish(
                    ModelInteractionStarted(
                        model_interaction_id=self._model_call.id,
                        model=self._model_call.model,
                        parent=_model_interaction_parent(stream_event.parent_tool_use_id, query_context),
                    ),
                    query_context,
                )
            case "message_delta":
                if event["delta"].get("stop_reason") is None:
                    await self._publish(ModelInteractionCancellationRequested(model_interaction_id=self._model_call.id, reason="failover"), query_context)
                    await self._publish(ModelInteractionCancelled(model_interaction_id=self._model_call.id), query_context)
                    self._model_call = _ModelCall()
                else:
                    self._model_call.add_usage(event.get("usage"))
            case "message_stop":
                if self._model_call.id:
                    await self._publish(self._model_call.ended(), query_context)
                self._model_call = _ModelCall()
            case "content_block_delta":
                await self._publish_content_block_delta(event["delta"], query_context)

    async def _publish_content_block_delta(self, delta: dict[str, Any], query_context: Any) -> None:
        """Publish the event for one streamed piece of a content block."""
        match delta["type"]:
            case "text_delta":
                await self._publish(ReplyDelta(model_interaction_id=self._model_call.id, text=delta["text"]), query_context)
            case "thinking_delta":
                # Thinking text uses the thought summary's text field.
                await self._publish(ThoughtSummaryDelta(model_interaction_id=self._model_call.id, delta={"type": "thinking_delta", "text": delta["thinking"]}), query_context)
            case "signature_delta":
                # The signature is opaque metadata for the thinking block.
                await self._publish(ThoughtSummaryDelta(model_interaction_id=self._model_call.id, delta={"type": "signature_delta", "signature": delta["signature"]}), query_context)
            case "citations_delta":
                # Attach the citation to the streamed reply as an annotation.
                await self._publish(TextAnnotationDelta(model_interaction_id=self._model_call.id, delta={"annotations": [delta["citation"]]}), query_context)
