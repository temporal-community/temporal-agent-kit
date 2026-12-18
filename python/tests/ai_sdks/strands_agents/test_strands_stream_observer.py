# ABOUTME: Unit-tests the Strands live translator (StrandsStreamObserver) in isolation: replays raw
# Strands stream events through it with an in-memory publisher and checks the harness events it
# emits. Also checks kit_strands_agent's refusals, which need no worker.

from __future__ import annotations

from datetime import timedelta
from random import Random
from types import SimpleNamespace
from typing import Any, cast

import pytest
from strands import tool as strands_tool
from strands.sandbox.not_a_sandbox_local_environment import NotASandboxLocalEnvironment
from temporalio import workflow

from temporal_agent_kit.ai_sdks.strands_agents import _kit as h
from temporal_agent_kit.agent_protocol import (
    AgentEvent,
    ModelInteraction as ModelInteractionRef,
    ModelInteractionEnded,
    ModelInteractionStarted,
    ReplyDelta,
    ThoughtSummaryDelta,
    TokenUsage,
    ToolRequested,
)
from temporal_agent_kit.agent_workflow import AgentWorkflowRunner
from temporalio.contrib.workflow_streams import WorkflowStreamClient
from temporal_agent_kit.scopes import react_loop, ModelInteractionScope
from temporal_agent_kit.stream_context import TurnStreamContext


class _FakePublisher:
    def __init__(self) -> None:
        self.events: list[Any] = []
        self.opened_with: list[dict[str, Any]] = []

    def publish(self, event: AgentEvent) -> None:
        self.events.append(event.event)


@pytest.fixture
def fake_publisher(monkeypatch: pytest.MonkeyPatch) -> _FakePublisher:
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
_CONTEXT = TurnStreamContext(
    turn_id="t-1", turn_number=1, agent_id="agent-abc", scope=ModelInteractionScope(current=_MODEL)
)


async def _replay(events: list[dict[str, Any]]) -> None:
    token = h._KitStreamToken(context=_CONTEXT, model="claude-x").model_dump(mode="json")
    async with h.kit_observer_factory(token, batch_interval=timedelta(milliseconds=50)) as obs:
        for event in events:
            await obs.on_event(event)


async def test_a_reply_streams_inside_the_model_interaction_bracket_with_its_usage(
    fake_publisher: _FakePublisher,
):
    await _replay(
        [
            {"messageStart": {"role": "assistant"}},
            {"contentBlockDelta": {"delta": {"reasoningContent": {"text": "Thinking"}}}},
            {"contentBlockDelta": {"delta": {"reasoningContent": {"signature": "sig"}}}},
            {"contentBlockDelta": {"delta": {"text": "Hello"}}},
            {"contentBlockDelta": {"delta": {"text": ", world"}}},
            {"contentBlockStop": {}},
            {"messageStop": {"stopReason": "end_turn"}},
            {
                "metadata": {
                    "usage": {
                        "inputTokens": 12,
                        "outputTokens": 5,
                        "totalTokens": 17,
                        "cacheReadInputTokens": 4,
                    },
                    "metrics": {"latencyMs": 1},
                }
            },
        ]
    )

    assert fake_publisher.events == [
        ModelInteractionStarted(model_interaction_id="mi-1", model="claude-x"),
        ThoughtSummaryDelta(model_interaction_id="mi-1", delta={"text": "Thinking"}),
        ThoughtSummaryDelta(model_interaction_id="mi-1", delta={"signature": "sig"}),
        ReplyDelta(model_interaction_id="mi-1", text="Hello"),
        ReplyDelta(model_interaction_id="mi-1", text=", world"),
        ModelInteractionEnded(
            model_interaction_id="mi-1",
            model="claude-x",
            usage=TokenUsage(input_tokens=12, output_tokens=5, total_tokens=17, cached_tokens=4),
        ),
    ]
    assert fake_publisher.opened_with == [{"batch_interval": timedelta(milliseconds=50)}]


async def test_a_tool_call_streamed_in_fragments_is_one_tool_requested_keyed_by_tool_use_id(
    fake_publisher: _FakePublisher,
):
    await _replay(
        [
            {"messageStart": {"role": "assistant"}},
            {"contentBlockDelta": {"delta": {"text": "Let me check."}}},
            {"contentBlockStop": {}},
            {"contentBlockStart": {"start": {"toolUse": {"toolUseId": "tu-1", "name": "get_weather"}}}},
            {"contentBlockDelta": {"delta": {"toolUse": {"input": '{"ci'}}}},
            {"contentBlockDelta": {"delta": {"toolUse": {"input": 'ty": "Paris"}'}}}},
            {"contentBlockStop": {}},
            {"contentBlockStart": {"start": {"toolUse": {"toolUseId": "tu-2", "name": "roll"}}}},
            {"contentBlockStop": {}},
            {"messageStop": {"stopReason": "tool_use"}},
        ]
    )

    requested = [e for e in fake_publisher.events if isinstance(e, ToolRequested)]
    assert requested == [
        ToolRequested(
            tool_id="tu-1",
            tool_name="get_weather",
            tool_input={"city": "Paris"},
            parent=ModelInteractionRef(model_interaction_id="mi-1"),
        ),
        ToolRequested(
            tool_id="tu-2",
            tool_name="roll",
            tool_input={},
            parent=ModelInteractionRef(model_interaction_id="mi-1"),
        ),
    ]


@react_loop()
async def test_each_model_interaction_gets_its_own_id(fake_publisher: _FakePublisher, monkeypatch):
    instance = SimpleNamespace()
    monkeypatch.setattr(workflow, "instance", lambda: instance)
    monkeypatch.setattr(workflow, "new_random", lambda name: Random(1))

    class Runner:
        @property
        def current_stream_context(self):
            return _CONTEXT.model_copy(update={"scope": ModelInteractionScope.get()})

    route = h.kit_stream_route(cast(AgentWorkflowRunner, Runner()))
    for text in ("one", "two"):
        token = route("claude")
        assert token is not None
        async with h.kit_observer_factory(token.model_dump(mode="json")) as obs:
            await obs.on_event({"contentBlockDelta": {"delta": {"text": text}}})

    first, second = [e.model_interaction_id for e in fake_publisher.events if isinstance(e, ModelInteractionStarted)]
    assert first and second and first != second
    assert fake_publisher.events == [
        ModelInteractionStarted(model_interaction_id=first, model="claude"),
        ReplyDelta(model_interaction_id=first, text="one"),
        ModelInteractionEnded(model_interaction_id=first, model="claude", usage=None),
        ModelInteractionStarted(model_interaction_id=second, model="claude"),
        ReplyDelta(model_interaction_id=second, text="two"),
        ModelInteractionEnded(model_interaction_id=second, model="claude", usage=None),
    ]


async def test_the_stream_failure_propagates_without_an_end(fake_publisher: _FakePublisher):
    token = h._KitStreamToken(context=_CONTEXT, model="claude")
    with pytest.raises(RuntimeError, match="provider down"):
        async with h.kit_observer_factory(token) as obs:
            await obs.on_event({"contentBlockDelta": {"delta": {"text": "Hel"}}})
            raise RuntimeError("provider down")

    assert fake_publisher.events == [
        ModelInteractionStarted(model_interaction_id="mi-1", model="claude"),
        ReplyDelta(model_interaction_id="mi-1", text="Hel"),
    ]


# The refusals happen before the runner is used, and a real runner needs a workflow.
_NO_RUNNER = cast(AgentWorkflowRunner, object())


@strands_tool
def _roll() -> int:
    """Roll a die."""
    return 4


def test_harness_strands_agent_refuses_a_strands_tool():
    with pytest.raises(TypeError, match="_roll is not an Agent Kit tool"):
        h.kit_strands_agent(_NO_RUNNER, model="m", tools=[_roll])


def test_harness_strands_agent_refuses_a_sandbox_that_is_not_a_temporal_sandbox():
    with pytest.raises(TypeError, match="must be a TemporalSandbox"):
        h.kit_strands_agent(_NO_RUNNER, model="m", sandbox=NotASandboxLocalEnvironment())


@pytest.mark.parametrize("key", ["streaming_topic", "stream_route"])
def test_harness_strands_agent_refuses_its_own_streaming_settings(key: str):
    with pytest.raises(ValueError, match=key):
        h.kit_strands_agent(_NO_RUNNER, model="m", **{key: None})


def test_as_strands_tool_refuses_a_callable_that_is_not_a_harness_tool():
    async def plain(city: str) -> str:
        return city

    with pytest.raises(TypeError, match="not an Agent Kit tool"):
        h.as_strands_tool(_NO_RUNNER, plain)
