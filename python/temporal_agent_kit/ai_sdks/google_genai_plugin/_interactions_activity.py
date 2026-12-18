"""Worker-side activity for the Interactions API.

``gemini_interactions_create_streamed`` is the Interactions-API counterpart
of :func:`gemini_api_client_async_request_streamed` in
:mod:`google_genai_plugin._gemini_activity`. It holds the real
``genai.Client``, calls ``client.aio.interactions.create(**kwargs)``,
publishes ``reply_delta`` events for streaming text content (when a
``stream_context`` was forwarded by the shim), and returns the full,
unredacted sequence of SSE events.

The contract is: the activity returns events in the same order and shape
the SDK would have yielded them, so workflow-side code can consume the
result via the :class:`TemporalAsyncInteractions` shim with the same
``async for event in stream`` pattern it would use against the SDK
directly.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any, TypeAlias

from google.genai import Client as GeminiClient
from google.genai._interactions import AsyncStream
from google.genai._interactions.resources import AsyncInteractionsResource
from google.genai._interactions.types import (
    CodeExecutionCallStep,
    CodeExecutionResultStep,
    FileSearchCallStep,
    FileSearchResultStep,
    FunctionCallStep,
    GoogleMapsCallStep,
    GoogleMapsResultStep,
    GoogleSearchCallStep,
    GoogleSearchResultStep,
    InteractionCompletedEvent,
    InteractionSSEEvent,
    MCPServerToolCallStep,
    MCPServerToolResultStep,
    StepDelta,
    StepStart,
    StepStop,
    URLContextCallStep,
    URLContextResultStep,
)
from google.genai._interactions.types.step_delta import (
    DeltaArgumentsDelta,
    DeltaText,
    DeltaTextAnnotationDelta,
    DeltaThoughtSummary,
)
from temporal_agent_kit.agent_protocol import TokenUsage
from temporal_agent_kit.publishers import ModelInteractionPublisher
from temporal_agent_kit.stream_context import TurnStreamContext
from temporalio import activity

from temporal_agent_kit.ai_sdks.google_genai_plugin._errors import translate_gemini_errors
from temporal_agent_kit.ai_sdks.google_genai_plugin._interactions_models import (
    _InteractionResult,
)


def make_gemini_interactions_create_streamed(client: GeminiClient):
    """Build the activity that calls ``interactions.create`` against ``client``."""

    @activity.defn
    async def gemini_interactions_create_streamed(
        kwargs: dict[str, Any],
        stream_context: TurnStreamContext | None,
    ) -> _InteractionResult:
        """Run one streamed ``interactions.create`` call.

        ``kwargs`` is forwarded straight into the SDK — the shim is
        responsible for building exactly the dict it wants
        ``client.aio.interactions.create`` to receive. Iterates the SSE
        stream, collects every event verbatim (serialized as a JSON-safe
        dict), and republishes streaming text content as ``reply_delta``
        events on the parent workflow's stream when a ``stream_context``
        was provided.

        A Gemini client error (4xx other than 408/429) fails the activity
        non-retryably; every other failure stays retryable. The SDK makes one
        request per attempt: Temporal's retry policy owns retries.
        """
        async with _ModelCall.stream(stream_context, kwargs.get("model")) as model_call:
            with translate_gemini_errors():
                stream: AsyncStream[InteractionSSEEvent] = await _interactions_without_sdk_retries(
                    client
                ).create(**kwargs)

                async for event in stream:
                    model_call.add_event(event)

            return _InteractionResult(events=model_call.events)

    return gemini_interactions_create_streamed


def _interactions_without_sdk_retries(client: GeminiClient) -> AsyncInteractionsResource:
    """``client.aio.interactions`` with the SDK's own retries off.

    The Interactions client retries 408, 409, 429 and 5xx inside each call, so every
    activity attempt would make several requests under Temporal's retry policy. A call
    cannot turn that off, so this is a copy of the client with ``max_retries=0``. The
    copy does not carry the Vertex settings ``google.genai.Client`` sets on the client
    after constructing it, so they are copied too.
    """
    nextgen = client.aio.interactions._client
    without_retries = nextgen.with_options(max_retries=0)
    without_retries._is_vertex = nextgen._is_vertex
    without_retries._vertex_project = nextgen._vertex_project
    without_retries._vertex_location = nextgen._vertex_location
    return without_retries.interactions


_BuiltInToolCallStep: TypeAlias = (
    CodeExecutionCallStep
    | URLContextCallStep
    | GoogleSearchCallStep
    | FileSearchCallStep
    | GoogleMapsCallStep
    | MCPServerToolCallStep
)

_BuiltInToolResultStep: TypeAlias = (
    CodeExecutionResultStep
    | URLContextResultStep
    | GoogleSearchResultStep
    | FileSearchResultStep
    | GoogleMapsResultStep
    | MCPServerToolResultStep
)


# ---------------------------------------------------------------------------
# Step vs. delta = container vs. contents
#
# A step is one unit of work the model does in a turn — emit output text, run a
# thought, call file_search, return file_search results. Each step has a
# three-event lifecycle:
#
#   step.start  (StepStart)  ── "a step of kind X is beginning"   ← carries a `step: Step`
#   step.delta  (StepDelta)  ── "here's more content for it"      ← carries a `delta: Delta`   (repeats N times)
#   step.delta  (StepDelta)  ── "...and more"
#      ...
#   step.stop   (StepStop)   ── "that step is done"               ← carries nothing but `index`
#
# The trap: `Step` (on step.start) and `Delta` (on step.delta) are two SEPARATE
# discriminated unions with near-identical member names. As a rule a step's
# *content* arrives on its step.delta, not on the step.start that merely opens
# it (e.g. reply text streams as DeltaText, never on the ModelOutputStep that
# opens it) — so match the delta, not just the start, or you silently drop the
# payload. file_search is the exception that proves the rule: confirmed via live
# event logs, BOTH its call/result steps AND deltas are empty {type, signature}
# markers — the backend never sends queries or result chunks through them. Its
# retrieved content surfaces as FileCitation `text_annotation` deltas instead.
# ---------------------------------------------------------------------------
class _ModelCall:
    """Republishes interaction-stream events as workflow turn events.

    ``StepStop`` carries only an ``index`` (no step kind), so we record
    ``index -> …`` when each call/result step *starts*, letting the otherwise
    anonymous stop be matched back to the tool (and phase) it closes.
    """

    def __init__(self, pub: ModelInteractionPublisher | None) -> None:
        self._pub = pub
        self.events: list[dict[str, Any]] = []
        # Gemini streams tool calls and results in chunks, so we assemble each by index until step.stop.
        self._tools: dict[int, dict[str, Any]] = {}

    @classmethod
    @asynccontextmanager
    async def stream(
        cls, stream_context: TurnStreamContext | None, model: str | None
    ) -> AsyncIterator[_ModelCall]:
        if stream_context is None:
            yield cls(None)
            return

        async with ModelInteractionPublisher(stream_context, model=model) as pub:
            yield cls(pub)

    def add_event(self, event: InteractionSSEEvent) -> None:
        data = event.model_dump(exclude_none=True, mode="json")
        self.events.append(data)

        if self._pub is None:
            return

        match event:
            case StepStart():
                if isinstance(event.step, (FunctionCallStep, _BuiltInToolCallStep, _BuiltInToolResultStep)):
                    self._tools[event.index] = data["step"].copy()
            case StepDelta():
                self._on_step_delta(event, data["delta"])
            case StepStop():
                self._on_step_stop(event)
            case InteractionCompletedEvent():
                usage = event.interaction.usage
                if usage is not None:
                    self._pub.set_usage(
                        TokenUsage(
                            input_tokens=usage.total_input_tokens,
                            output_tokens=usage.total_output_tokens,
                            thought_tokens=usage.total_thought_tokens,
                            cached_tokens=usage.total_cached_tokens,
                            tool_use_tokens=usage.total_tool_use_tokens,
                            total_tokens=usage.total_tokens,
                        )
                    )

    def _on_step_delta(self, event: StepDelta, data: dict[str, Any]) -> None:
        """Incremental CONTENT for the open step (``event.delta`` sub-union)."""
        assert self._pub is not None
        match event.delta:
            case DeltaText(text=text) if text:
                self._pub.reply_delta(text)
            case DeltaThoughtSummary():
                self._pub.thought_summary_delta(data)
            case DeltaTextAnnotationDelta():
                # FileCitation.start_index / end_index are UTF-8 BYTE offsets
                # into the assembled reply text (per the SDK docstring), not
                # character indices. To slice them onto the rendered text,
                # concatenate the reply_delta chunks, ``.encode("utf-8")``,
                # then slice ``[start_index:end_index]``. Indexing the Python
                # string directly only works for pure-ASCII output.
                self._pub.text_annotation_delta(data)
            case _:
                tool = self._tools.get(event.index)
                if tool is None:
                    return

                if isinstance(event.delta, DeltaArgumentsDelta) and tool["type"] == "function_call":
                    tool["arguments_json"] = tool.get("arguments_json", "") + (event.delta.arguments or "")
                elif data["type"] == tool["type"]:
                    tool.update(data)

    def _on_step_stop(self, event: StepStop) -> None:
        """A step is complete. ``StepStop`` carries only ``index``.

        Publish the consolidated ``tool_requested`` (if a custom function-call step
        closed), ``tool_requested`` then ``tool_start`` (if a built-in call step
        closed) or ``tool_end`` (if a built-in result step closed).
        """
        assert self._pub is not None
        tool = self._tools.pop(event.index, None)
        if tool is None:
            return

        match tool.pop("type"):
            case "function_call":
                self._pub.request_tool(tool["id"], tool["name"], self._consolidated_args(tool))
            case type if type.endswith("_call"):
                # Gemini runs this built-in tool during the model interaction.
                tool_name = type.removesuffix("_call")
                arguments = self._consolidated_args(tool)
                self._pub.request_tool(tool["id"], tool_name, arguments)
                self._pub.start_tool(tool["id"], tool_name, arguments)
            case type if type.endswith("_result"):
                # Gemini returns the built-in tool's result with the original call ID.
                tool.pop("signature", None)
                self._pub.end_tool(tool.pop("call_id"), type.removesuffix("_result"), tool or None)

    def _consolidated_args(self, tool: dict[str, Any]) -> dict[str, Any]:
        """Resolve a function call's args: prefer the buffered JSON-string deltas,
        else fall back to any args inlined on the ``FunctionCallStep`` itself.

        Best-effort for display/approval: a malformed buffer yields ``{}`` rather
        than failing the activity (the workflow-side reducer does the authoritative
        parse on its own copy of the stream).
        """
        raw = tool.get("arguments_json")
        if raw:
            try:
                parsed = json.loads(raw)
            except json.JSONDecodeError:
                return {}
            return parsed if isinstance(parsed, dict) else {}
        return tool.get("arguments") or {}
