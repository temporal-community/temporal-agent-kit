# ABOUTME: Unit-tests the OpenAI Agents live translator (OpenAIStreamObserver) in isolation —
# replays a synthetic sequence of raw OpenAI Responses stream events through the observer with a
# fake in-memory publisher (no Temporal server, no OPENAI_API_KEY) and asserts the emitted harness
# turn-stream vocabulary: reply/thought/annotation deltas, and a
# single consolidated tool_requested keyed by the SDK call_id. This is the replay half of the
# conformance plan; the recorded-fixture half (real event shapes) is layered on separately.
#
# Run with: uv run pytest tests/ai_sdks/openai_agents/test_stream_observer.py -v

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest

from openai.types.responses import (
    ResponseCompletedEvent,
    ResponseFunctionCallArgumentsDeltaEvent,
    ResponseFunctionCallArgumentsDoneEvent,
    ResponseFunctionToolCall,
    ResponseOutputItemAddedEvent,
    ResponseOutputTextAnnotationAddedEvent,
    ResponseReasoningSummaryTextDeltaEvent,
    ResponseTextDeltaEvent,
)
from openai.types.responses.response import Response
from openai.types.responses.response_usage import (
    InputTokensDetails,
    OutputTokensDetails,
    ResponseUsage,
)

from temporal_agent_kit.ai_sdks.openai_agents import _kit as h
from temporal_agent_kit.agent_protocol import (
    AgentEvent,
    ModelInteraction as ModelInteractionRef,
    ModelInteractionEnded,
    ModelInteractionStarted,
    ReplyDelta,
    TextAnnotationDelta,
    ThoughtSummaryDelta,
    ToolRequested,
)
from temporal_agent_kit.publishers import DEFAULT_PUBLISH_BATCH_INTERVAL
from temporalio.contrib.workflow_streams import WorkflowStreamClient
from temporal_agent_kit.scopes import ModelInteractionScope
from temporal_agent_kit.stream_context import TurnStreamContext


class _FakePublisher:
    """Stands in for TurnEventPublisher: records every published payload.

    Also records the kwargs each stream client open was given, so a test
    can assert the flush cadence the observer asked for (see ``opened_with``).
    """

    def __init__(self) -> None:
        self.events: list[Any] = []
        self.opened_with: list[dict[str, Any]] = []

    def publish(self, event: AgentEvent) -> None:
        self.events.append(event.event)


@pytest.fixture
def fake_publisher(monkeypatch: pytest.MonkeyPatch) -> _FakePublisher:
    """Replace the stream client so the observer's real publisher runs against an in-memory sink."""
    pub = _FakePublisher()

    class _Client:
        async def __aenter__(self) -> _Client:
            return self

        async def __aexit__(self, *_: Any) -> None:
            return None

        def topic(self, *_: Any, **__: Any) -> _FakePublisher:
            return pub

    def from_within_activity(**kw: Any) -> _Client:
        pub.opened_with.append(kw)
        return _Client()

    monkeypatch.setattr(WorkflowStreamClient, "from_within_activity", staticmethod(from_within_activity))
    return pub


_MODEL = ModelInteractionRef(model_interaction_id="mi-1")


def _ctx(turn_id: str) -> TurnStreamContext:
    return TurnStreamContext(
        turn_id=turn_id,
        turn_number=1,
        agent_id="agent-abc",
        scope=ModelInteractionScope(current=_MODEL),
    )


def _text_delta(text: str) -> ResponseTextDeltaEvent:
    return ResponseTextDeltaEvent.model_construct(
        type="response.output_text.delta", delta=text, item_id="msg_1"
    )


def _reasoning_delta(text: str) -> ResponseReasoningSummaryTextDeltaEvent:
    return ResponseReasoningSummaryTextDeltaEvent.model_construct(
        type="response.reasoning_summary_text.delta", delta=text, item_id="rs_1"
    )


def _annotation_added() -> ResponseOutputTextAnnotationAddedEvent:
    return ResponseOutputTextAnnotationAddedEvent.model_construct(
        type="response.output_text.annotation.added",
        annotation={"type": "url_citation", "url": "https://example.com"},
        item_id="msg_1",
    )


def _fn_call_added(item_id: str, call_id: str, name: str) -> ResponseOutputItemAddedEvent:
    item = ResponseFunctionToolCall.model_construct(
        type="function_call", id=item_id, call_id=call_id, name=name, arguments=""
    )
    return ResponseOutputItemAddedEvent.model_construct(
        type="response.output_item.added", item=item, output_index=0
    )


def _args_delta(item_id: str, delta: str) -> ResponseFunctionCallArgumentsDeltaEvent:
    return ResponseFunctionCallArgumentsDeltaEvent.model_construct(
        type="response.function_call_arguments.delta", item_id=item_id, delta=delta
    )


def _args_done(item_id: str, arguments: str) -> ResponseFunctionCallArgumentsDoneEvent:
    # No ``name``: the real SDK event has no such field, and model_construct would
    # happily accept one and hide code that depends on it.
    return ResponseFunctionCallArgumentsDoneEvent.model_construct(
        type="response.function_call_arguments.done",
        item_id=item_id,
        arguments=arguments,
    )


def _completed() -> ResponseCompletedEvent:
    usage = ResponseUsage.model_construct(
        input_tokens=11,
        output_tokens=22,
        total_tokens=33,
        input_tokens_details=InputTokensDetails.model_construct(cached_tokens=5),
        output_tokens_details=OutputTokensDetails.model_construct(reasoning_tokens=7),
    )
    response = Response.model_construct(usage=usage, model="gpt-served")
    return ResponseCompletedEvent.model_construct(
        type="response.completed", response=response
    )


async def _drive(
    events: list[Any], context: TurnStreamContext, *, model: str | None = "gpt-5.1"
) -> None:
    async with h.OpenAIStreamObserver(context, model=model) as obs:
        for event in events:
            await obs.on_event(event)


@pytest.mark.asyncio
async def test_full_turn_translates_to_harness_vocabulary(fake_publisher: _FakePublisher):
    ctx = _ctx("t-1")
    events = [
        _text_delta("Hel"),
        _text_delta("lo"),
        _reasoning_delta("thinking..."),
        _annotation_added(),
        _fn_call_added("fc_item_1", "call_XYZ", "lookup"),
        _args_delta("fc_item_1", '{"q":'),
        _args_delta("fc_item_1", ' "cats"}'),
        _args_done("fc_item_1", '{"q": "cats"}'),
        _completed(),
    ]

    await _drive(events, ctx)

    published = fake_publisher.events
    assert isinstance(published[0], ModelInteractionStarted)
    assert published[0].model == "gpt-5.1"
    assert sum(isinstance(e, ModelInteractionStarted) for e in published) == 1
    assert sum(isinstance(e, ModelInteractionEnded) for e in published) == 1
    assert {e.model_interaction_id for e in published if not isinstance(e, ToolRequested)} == {"mi-1"}

    # Reply text streamed through verbatim, in order.
    replies = [e for e in published if isinstance(e, ReplyDelta)]
    assert [r.text for r in replies] == ["Hel", "lo"]

    # Thought summary + annotation each surfaced once, payload preserved.
    thoughts = [e for e in published if isinstance(e, ThoughtSummaryDelta)]
    assert len(thoughts) == 1 and thoughts[0].delta["delta"] == "thinking..."
    annos = [e for e in published if isinstance(e, TextAnnotationDelta)]
    assert len(annos) == 1 and annos[0].delta["annotation"]["url"] == "https://example.com"

    # Exactly one consolidated tool_requested, keyed by the SDK call_id, with
    # arguments assembled from the streamed fragments.
    requested = [e for e in published if isinstance(e, ToolRequested)]
    assert requested == [
        ToolRequested(
            tool_id="call_XYZ",
            tool_name="lookup",
            tool_input={"q": "cats"},
            parent=ModelInteractionRef(model_interaction_id="mi-1"),
        )
    ]

    ended = published[-1]
    assert isinstance(ended, ModelInteractionEnded)
    assert ended.model == "gpt-5.1"
    assert ended.usage is not None
    assert ended.usage.input_tokens == 11
    assert ended.usage.output_tokens == 22
    assert ended.usage.total_tokens == 33
    assert ended.usage.cached_tokens == 5
    assert ended.usage.thought_tokens == 7
    assert ended.usage.tool_use_tokens is None


@pytest.mark.asyncio
async def test_tool_requested_falls_back_to_buffer_when_done_args_empty(
    fake_publisher: _FakePublisher,
):
    ctx = _ctx("t-2")
    events = [
        _fn_call_added("fc_item_9", "call_BUF", "search"),
        _args_delta("fc_item_9", '{"n": '),
        _args_delta("fc_item_9", "42}"),
        _args_done("fc_item_9", ""),  # done event carries no arguments
        _completed(),
    ]
    await _drive(events, ctx)

    requested = [e for e in fake_publisher.events if isinstance(e, ToolRequested)]
    assert len(requested) == 1
    assert requested[0].tool_id == "call_BUF"
    assert requested[0].tool_input == {"n": 42}


@pytest.mark.asyncio
async def test_tool_requested_degrades_when_output_item_added_missed(
    fake_publisher: _FakePublisher,
):
    # No output_item.added for this call, and the done event has no ``name`` field
    # (as in the real SDK): still publish the request, keyed by the item id.
    ctx = _ctx("t-5")
    events = [
        _args_delta("fc_orphan", '{"x": 1}'),
        _args_done("fc_orphan", '{"x": 1}'),
        _completed(),
    ]
    await _drive(events, ctx)

    requested = [e for e in fake_publisher.events if isinstance(e, ToolRequested)]
    assert len(requested) == 1
    assert requested[0].tool_id == "fc_orphan"
    assert requested[0].tool_name == "<unnamed tool fc_orphan>"
    assert requested[0].tool_input == {"x": 1}


@pytest.mark.asyncio
async def test_started_emitted_at_dispatch_before_any_event(fake_publisher: _FakePublisher):
    async with h.OpenAIStreamObserver(_ctx("t-4"), model="gpt-5.1") as obs:
        assert fake_publisher.events == [
            ModelInteractionStarted(model_interaction_id="mi-1", model="gpt-5.1")
        ]
        await obs.on_event(_text_delta("hi"))

    assert isinstance(fake_publisher.events[-1], ModelInteractionEnded)


@pytest.mark.asyncio
async def test_bracket_closes_even_with_no_content(fake_publisher: _FakePublisher):
    await _drive([], _ctx("t-3"), model=None)

    assert fake_publisher.events == [
        ModelInteractionStarted(model_interaction_id="mi-1", model=None),
        ModelInteractionEnded(model_interaction_id="mi-1", model=None, usage=None),
    ]


# ---------------------------------------------------------------------------
# Flush cadence: the plugin's streaming_batch_interval reaches the publisher
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_factory_threads_batch_interval_to_the_publisher(
    fake_publisher: _FakePublisher,
):
    # ModelActivityParameters.streaming_batch_interval is handed to the factory by
    # select_observer; it must reach the turn publisher, or configuring the field would
    # silently do nothing on the harness path (each flush is one Signal, so this is the
    # knob that trades UI snappiness for workflow-history volume).
    ctx = _ctx("t-5")
    token = h._KitStreamToken(context=ctx, model="gpt-5.1")

    observer = h.kit_observer_factory(
        token.model_dump(mode="json"), batch_interval=timedelta(milliseconds=750)
    )
    async with observer:
        pass

    assert fake_publisher.opened_with == [{"batch_interval": timedelta(milliseconds=750)}]


@pytest.mark.asyncio
async def test_factory_without_interval_defers_to_the_harness_default(
    fake_publisher: _FakePublisher,
):
    ctx = _ctx("t-6")
    token = h._KitStreamToken(context=ctx, model="gpt-5.1")

    async with h.kit_observer_factory(token):
        pass

    assert fake_publisher.opened_with == [{"batch_interval": DEFAULT_PUBLISH_BATCH_INTERVAL}]
