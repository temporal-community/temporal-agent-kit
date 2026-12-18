from __future__ import annotations

import math
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import timedelta
from types import TracebackType
from typing import Any, Self, cast

from pydantic import JsonValue
from pydantic_core import PydanticSerializationError, to_jsonable_python
from temporalio.contrib.workflow_streams import TopicHandle, WorkflowStreamClient
from temporalio.exceptions import ApplicationError

from temporal_agent_kit.agent_protocol import (
    TURN_EVENTS_TOPIC,
    AgentEvent,
    AgentStreamItem,
    ModelInteraction as ModelInteractionRef,
    ModelInteractionEnded,
    ModelInteractionStarted,
    ReplyDelta,
    TextAnnotationDelta,
    ThoughtSummaryDelta,
    TokenUsage,
    ToolEndEvent,
    ToolErrorEvent,
    ToolRequested,
    ToolStartEvent,
)
from temporal_agent_kit.scopes import ModelInteractionScope, Scope, ToolScope
from temporal_agent_kit.stream_context import TurnStreamContext

# The model text deltas an agent drops when ``stream_model_deltas`` resolves to ``False``. ``ToolProgressDelta`` is
# a tool event, not model output, so it streams either way.
_MODEL_DELTA_EVENTS = (ReplyDelta, ThoughtSummaryDelta, TextAnnotationDelta)

# Harness default publish-flush cadence for activity-side stream publishers (see
# ``AgentWorkflowRunner.publisher_from_activity``). Each flush is one Signal into the
# workflow, so this is the knob that trades UI snappiness against workflow-history
# volume. It is only the fallback: a caller that has its own configured cadence — an SDK
# plugin threading ``streaming_batch_interval``, say — passes that instead.
DEFAULT_PUBLISH_BATCH_INTERVAL = timedelta(milliseconds=50)


class TurnEventPublisher:
    """Activity-side handle that publishes events to a workflow's stream.

    Bound to a :class:`TurnStreamContext` at construction so call sites
    don't have to re-thread turn metadata on every publish. Obtain one
    via :meth:`AgentWorkflowRunner.publisher_from_activity` (an async
    context manager that owns the underlying
    :class:`WorkflowStreamClient` lifecycle so deltas batch and drain
    correctly).
    """

    def __init__(
        self,
        events: TopicHandle[AgentEvent],
        context: TurnStreamContext,
    ) -> None:
        self._events = events
        self._context = context

    def publish(self, event: AgentStreamItem) -> None:
        """Wrap ``event`` in an :class:`AgentEvent` envelope and publish it.

        Producers build the typed payload (e.g.
        ``ReplyDelta(model_interaction_id=…, text=…)``); the envelope adds the routing metadata only the harness controls — ``turn_id``
        / ``turn_number`` / ``message_id`` / ``agent_id`` (all from the bound
        :class:`TurnStreamContext`, which the workflow side threaded into the activity) and
        ``timestamp`` (wall-clock; the workflow side uses ``workflow.time()`` — both
        serialize identically).

        ``message_id`` rides in on the carrier because a ``ContextVar`` cannot cross the
        activity boundary: the workflow side resolved the ambient one when it built the
        context, so an activity streaming a model call attributes its deltas to the right
        message without ever knowing there is such a thing.

        Model text deltas are dropped here, before they reach the stream client, when the agent
        turned them off (``TurnStreamContext.stream_model_deltas``).
        """
        if not self._context.stream_model_deltas and isinstance(event, _MODEL_DELTA_EVENTS):
            return

        self._events.publish(
            AgentEvent(
                event=event,
                agent_id=self._context.agent_id,
                turn_id=self._context.turn_id,
                turn_number=self._context.turn_number,
                message_id=self._context.message_id,
                timestamp=time.time(),
            )
        )


@asynccontextmanager
async def publisher_from_activity(
    context: TurnStreamContext,
    *,
    batch_interval: timedelta | None = None,
) -> AsyncIterator[TurnEventPublisher]:
    """Open a :class:`TurnEventPublisher` from inside a Temporal activity.

    Use from within a ``@activity.defn`` that needs to publish
    turn events (e.g. ``reply_delta`` chunks from a streaming model
    call) to its parent workflow's :class:`WorkflowStream`.

    Encapsulates the :class:`WorkflowStreamClient` lifecycle (entered
    for batched flushing, exited so the tail drains before the
    activity returns) and the topic binding. Activities just call
    ``publisher.publish(...)``.

    Args:
        context: Carrier identifying the workflow + turn to publish
            against. Built on the workflow side via
            :attr:`AgentWorkflowRunner.current_stream_context` and
            forwarded opaquely through activity inputs.
        batch_interval: Background flush cadence on the underlying
            stream client — each flush is one Signal, so a longer interval
            trades UI snappiness for fewer workflow-history events. ``None``
            takes :data:`DEFAULT_PUBLISH_BATCH_INTERVAL` (50ms), which keeps
            the UI feel snappy. An SDK integration should pass its own
            configured cadence (e.g. the OpenAI plugin's
            ``ModelActivityParameters.streaming_batch_interval``).

    Yields:
        A :class:`TurnEventPublisher` bound to the active workflow
        (resolved from the activity context) and the given turn.
    """
    client = WorkflowStreamClient.from_within_activity(
        batch_interval=(
            DEFAULT_PUBLISH_BATCH_INTERVAL if batch_interval is None else batch_interval
        ),
    )
    # ``from_within_activity`` targets the workflow that SCHEDULED this activity (always the
    # publishing agent), so events land on the right stream. The agent's SHORT id to stamp them
    # with is not derivable from ``activity.info()`` (which only knows the workflow_id), so it
    # rides in on the threaded ``context`` (TurnStreamContext.agent_id).
    async with client:
        yield TurnEventPublisher(
            events=client.topic(TURN_EVENTS_TOPIC, type=AgentEvent),
            context=context,
        )


class ToolExecution:
    def __init__(self, scope: Scope | None, tool_name: str, tool_input: dict[str, Any]) -> None:
        if not isinstance(scope, ToolScope) or scope.current is None:
            raise RuntimeError("no current tool — ToolExecution requires a prepared tool scope")

        self._tool_id = scope.current.tool_id
        self._parent = scope.parent
        self._tool_name = tool_name
        self._tool_input = tool_input

    def start(self) -> ToolStartEvent:
        return ToolStartEvent(
            tool_id=self._tool_id,
            tool_name=self._tool_name,
            tool_input=self._tool_input,
            parent=self._parent,
        )

    def error(self, message: str) -> ToolErrorEvent:
        return ToolErrorEvent(tool_id=self._tool_id, tool_name=self._tool_name, message=message)

    def end(self, output: object) -> ToolEndEvent:
        return ToolEndEvent(
            tool_id=self._tool_id,
            tool_name=self._tool_name,
            tool_output=_tool_output_json(self._tool_name, output),
        )


class ModelInteractionPublisher:
    def __init__(
        self,
        context: TurnStreamContext,
        *,
        model: str | None = None,
        batch_interval: timedelta | None = None,
    ) -> None:
        scope = context.scope
        if not isinstance(scope, ModelInteractionScope) or scope.current is None:
            raise RuntimeError(
                "no current model interaction — ModelInteractionPublisher() requires "
                "a prepared model interaction scope"
            )

        self.model_interaction_id = scope.current.model_interaction_id
        self._parent = scope.parent
        self._model = model
        self._usage: TokenUsage | None = None
        self._lifecycle = self._publish_interaction(context, batch_interval)

    async def __aenter__(self) -> Self:
        self._stream = await self._lifecycle.__aenter__()
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> bool:
        return await self._lifecycle.__aexit__(exc_type, exc, tb)

    @asynccontextmanager
    async def _publish_interaction(
        self, context: TurnStreamContext, batch_interval: timedelta | None
    ) -> AsyncIterator[TurnEventPublisher]:
        async with publisher_from_activity(context, batch_interval=batch_interval) as stream:
            stream.publish(
                ModelInteractionStarted(
                    model_interaction_id=self.model_interaction_id,
                    model=self._model,
                    parent=self._parent,
                )
            )

            yield stream

            stream.publish(
                ModelInteractionEnded(
                    model_interaction_id=self.model_interaction_id,
                    model=self._model,
                    usage=self._usage,
                )
            )

    def set_usage(self, usage: TokenUsage) -> None:
        self._usage = usage

    def reply_delta(self, text: str) -> None:
        self._stream.publish(
            ReplyDelta(model_interaction_id=self.model_interaction_id, text=text)
        )

    def thought_summary_delta(self, delta: dict[str, Any]) -> None:
        self._stream.publish(
            ThoughtSummaryDelta(model_interaction_id=self.model_interaction_id, delta=delta)
        )

    def text_annotation_delta(self, delta: dict[str, Any]) -> None:
        self._stream.publish(
            TextAnnotationDelta(model_interaction_id=self.model_interaction_id, delta=delta)
        )

    def request_tool(self, tool_id: str, tool_name: str, tool_input: dict[str, Any]) -> None:
        self._stream.publish(
            ToolRequested(
                tool_id=tool_id,
                tool_name=tool_name,
                tool_input=tool_input,
                parent=ModelInteractionRef(model_interaction_id=self.model_interaction_id),
            )
        )

    # Some integrations run built-in tools during the model interaction.
    def start_tool(self, tool_id: str, tool_name: str, tool_input: dict[str, Any]) -> None:
        self._stream.publish(
            ToolStartEvent(
                tool_id=tool_id,
                tool_name=tool_name,
                tool_input=tool_input,
                parent=ModelInteractionRef(model_interaction_id=self.model_interaction_id),
            )
        )

    def end_tool(self, tool_id: str, tool_name: str, tool_output: JsonValue) -> None:
        self._stream.publish(
            ToolEndEvent(tool_id=tool_id, tool_name=tool_name, tool_output=tool_output)
        )


def _tool_output_json(tool_name: str, result: Any) -> JsonValue:
    """``tool_end``'s ``tool_output``: the result as JSON, encoded as the pydantic data converter
    encodes it, so an activity tool's output is the value its result carries in history.

    A result with no JSON form fails the call, as does a float that is not finite (which JSON
    would carry as ``null``): the protocol carries tool results as JSON, and a value that reaches
    readers changed would mean something other than what the tool returned.
    """

    def not_json(what: str) -> ApplicationError:
        return ApplicationError(
            f"tool {tool_name!r} returned a value with no JSON form{what}",
            type="ToolOutputNotJson",
            non_retryable=True,
        )

    def check_finite(value: JsonValue, path: str) -> None:
        if isinstance(value, float) and not math.isfinite(value):
            raise not_json(f" at {path}: {value}")
        if isinstance(value, list):
            for i, item in enumerate(value):
                check_finite(item, f"{path}[{i}]")
        elif isinstance(value, dict):
            for k, item in value.items():
                check_finite(item, f"{path}.{k}")

    try:
        output = cast("JsonValue", to_jsonable_python(result))
    except PydanticSerializationError as e:
        raise not_json(f": {e}") from None
    check_finite(output, "$")
    return output
