"""Disaster recovery: the agent recovers when Claude Code or its Worker is lost, at each point in a turn.

Each disaster in ``DISASTERS`` hits an idle agent, a model call, a pending tool approval, a running tool, and
steering not yet claimed or already claimed. The turn in progress is repeated on a fresh Claude Code.
"""

from __future__ import annotations

import asyncio
import json
import signal
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from unittest.mock import ANY

import pytest

from temporal_agent_kit.agent_protocol import (
    AgentEvent,
    CancellationReason,
    CancellationRequested,
    ModelInteractionEnded,
    ModelInteractionStarted,
    ModelInteractionTarget,
    SteeringClaimed,
    SteeringDropped,
    SteeringEnqueued,
    ToolApprovalCancelled,
    ToolApprovalRequested,
    ToolCancelled,
    ToolEndEvent,
    ToolEvent,
    ToolRequested,
    ToolStartEvent,
    ToolTarget,
)
from tests.ai_sdks.claude_agent_sdk._helpers import (
    ASK_FIRST,
    MODEL,
    Session,
    agent_session,
    model_reply,
    of_type,
    reply_text,
    signal_claude,
    text,
    tool_results,
    tool_use,
)


@dataclass(frozen=True)
class Disaster:
    name: str
    strike: Callable[[Session], Awaitable[None]]

    def __repr__(self) -> str:
        return self.name


async def _kill_claude(sig: signal.Signals) -> None:
    assert signal_claude(sig) >= 1


async def _lose_worker(session: Session, *, stop_claude: bool) -> None:
    await session.restart_worker(before_start=(lambda: signal_claude(signal.SIGTERM)) if stop_claude else None)


DISASTERS = [
    pytest.param(Disaster("claude_soft_crash", lambda _: _kill_claude(signal.SIGTERM)), id="claude_soft_crash"),
    pytest.param(Disaster("claude_hard_crash", lambda _: _kill_claude(signal.SIGKILL)), id="claude_hard_crash"),
    pytest.param(Disaster("claude_interrupted", lambda _: _kill_claude(signal.SIGINT)), id="claude_interrupted"),
    pytest.param(Disaster("worker_soft_crash", lambda s: _lose_worker(s, stop_claude=True)), id="worker_soft_crash"),
    pytest.param(Disaster("worker_hard_crash", lambda s: _lose_worker(s, stop_claude=False)), id="worker_hard_crash"),
]

WRITE = tool_use("toolu_write", "Write", {"file_path": "out.txt", "content": "written"})
GREET = tool_use("toolu_greet", "mcp__agent_kit__greet", {"name": "Claude"})
SLEEP = tool_use("toolu_sleep", "Bash", {"command": "sleep 20 && touch slept.txt"})
WAIT = tool_use("toolu_wait", "mcp__agent_kit__wait_a_while")
WAIT_IN_AN_ACTIVITY = tool_use("toolu_wait_in_an_activity", "mcp__agent_kit__wait_in_an_activity")
NAP = tool_use("toolu_nap", "Bash", {"command": "sleep 31"})  # Read-only, so Claude Code runs it alongside DOZE
DOZE = tool_use("toolu_doze", "Bash", {"command": "sleep 32"})
STEERING = "Focus on tests."
STEERING_EVENTS = (SteeringEnqueued, SteeringClaimed, SteeringDropped)


class _Model:
    """A mock model that answers each new prompt with the next of ``calls``, and replies once tools return.

    Holds the model calls numbered in ``hold`` until the test releases them, and stops the ones numbered in
    ``stall`` partway through their reply.
    """

    def __init__(
        self, *calls: tuple[dict[str, Any], ...], hold: tuple[int, ...] = (), stall: tuple[int, ...] = ()
    ) -> None:
        self._calls = calls
        self._prompts = 0
        self._requests = 0
        self._stall = stall
        self.reached = {n: asyncio.Event() for n in hold}
        self.release = {n: asyncio.Event() for n in hold + stall}

    def __call__(self, body: dict[str, Any]) -> Awaitable[bytes] | AsyncIterator[bytes]:
        self._requests += 1
        if self._requests in self._stall:
            return self._stalled(self._reply(body), self.release[self._requests])

        return self._held(body, self._requests)

    async def _stalled(self, reply: bytes, release: asyncio.Event) -> AsyncIterator[bytes]:
        message_start, rest = reply.split(b"\n\n", 1)
        yield message_start + b"\n\n"
        await release.wait()
        yield rest

    async def _held(self, body: dict[str, Any], n: int) -> bytes:
        if n in self.reached:
            self.reached[n].set()
            await self.release[n].wait()

        return self._reply(body)

    def _reply(self, body: dict[str, Any]) -> bytes:
        results = tool_results(body)
        if results:
            return model_reply(text(json.dumps({k: v.is_error for k, v in sorted(results.items())})))
        self._prompts += 1
        calls = self._calls[min(self._prompts, len(self._calls)) - 1] if self._calls else ()
        if not calls:
            return model_reply(text("Recovered."))
        return model_reply(*({**c, "id": f"{c['id']}_{self._prompts}"} for c in calls))

    def release_all(self) -> None:
        for event in self.release.values():
            event.set()


async def _until_running(*commands: str) -> None:
    """Wait until a process runs each of ``commands``, for tools that publish no start event."""
    while True:
        found = [
            await (await asyncio.create_subprocess_exec("pgrep", "-f", command)).wait() == 0 for command in commands
        ]
        if all(found):
            return

        await asyncio.sleep(0.1)


def _assert_model_calls_ended(events: list[AgentEvent]) -> None:
    """Each model call that started ended once, even one the disaster cut short."""
    started = sorted(e.model_interaction_id for e in of_type(events, ModelInteractionStarted))
    assert sorted(e.model_interaction_id for e in of_type(events, ModelInteractionEnded)) == started


@pytest.mark.parametrize("disaster", DISASTERS)
async def test_a_disaster_while_idle_between_turns(
    disaster: Disaster, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    async with agent_session(monkeypatch, tmp_path) as session:
        await session.turn("First")
        await disaster.strike(session)
        events = await session.turn("Second")

    assert reply_text(events) == "ECHO:Second"
    assert [e.event for e in events if isinstance(e.event, (ToolEvent, CancellationRequested))] == []
    _assert_model_calls_ended(events)


@pytest.mark.parametrize("disaster", DISASTERS)
async def test_a_disaster_during_a_model_call_repeats_the_turn(
    disaster: Disaster, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    model = _Model(hold=(1,))
    async with agent_session(monkeypatch, tmp_path, model) as session:
        turn = asyncio.create_task(session.collect(session.start_turn("Hi")))
        await model.reached[1].wait()
        await disaster.strike(session)
        model.release_all()
        events = await turn

    assert reply_text(events) == "Recovered."
    _assert_model_calls_ended(events)


@pytest.mark.parametrize("disaster", DISASTERS)
async def test_a_disaster_while_a_model_call_streams_cancels_it(
    disaster: Disaster, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    model = _Model(stall=(1,))
    async with agent_session(monkeypatch, tmp_path, model) as session:
        struck = False

        async def strike_once_it_streams(event: AgentEvent) -> None:
            nonlocal struck
            if isinstance(event.event, ModelInteractionStarted) and not struck:
                struck = True
                await disaster.strike(session)

        events = await session.collect(session.start_turn("Hi"), on_event=strike_once_it_streams)
        model.release_all()

    assert reply_text(events) == "Recovered."
    assert [
        e.event for e in events if isinstance(e.event, (ModelInteractionStarted, ModelInteractionEnded, CancellationRequested))
    ] == [
        ModelInteractionStarted.model_construct(model_interaction_id=ANY, model=MODEL),
        CancellationRequested(
            reason=CancellationReason.FAILOVER,
            target=ModelInteractionTarget.model_construct(model_interaction_id=ANY),
        ),
        ModelInteractionEnded.model_construct(model_interaction_id=ANY, cancelled=True),
        ModelInteractionStarted.model_construct(model_interaction_id=ANY, model=MODEL),
        ModelInteractionEnded.model_construct(model_interaction_id=ANY, model=MODEL, usage=ANY, cancelled=False),
    ]

    started = of_type(events, ModelInteractionStarted)
    (requested,) = of_type(events, CancellationRequested)
    ended = of_type(events, ModelInteractionEnded)
    assert [e.model_interaction_id for e in started] == [e.model_interaction_id for e in ended]
    assert requested.target == ModelInteractionTarget(model_interaction_id=started[0].model_interaction_id)


@pytest.mark.parametrize(
    ("pending", "expected"),
    [
        pytest.param(
            WRITE,
            [
                ToolRequested.model_construct(
                    model_interaction_id=ANY,
                    tool_id="toolu_write_1",
                    tool_name="Write",
                    tool_input={"content": "written", "file_path": "out.txt"},
                ),
                ToolApprovalRequested(
                    tool_id="toolu_write_1",
                    tool_name="Write",
                    tool_input={"content": "written", "file_path": ANY},
                ),
                CancellationRequested(reason=CancellationReason.FAILOVER, target=ToolTarget(tool_id="toolu_write_1")),
                ToolApprovalCancelled(tool_id="toolu_write_1", tool_name="Write", cancelled=True),
                ToolCancelled(tool_id="toolu_write_1", tool_name="Write", cancelled=True),
            ],
            id="built_in",
        ),
        pytest.param(
            GREET,
            [
                ToolRequested.model_construct(
                    model_interaction_id=ANY,
                    tool_id="toolu_greet_1",
                    tool_name="greet",
                    tool_input={"name": "Claude"},
                ),
                ToolApprovalRequested(tool_id="toolu_greet_1", tool_name="greet", tool_input={"name": "Claude"}),
                CancellationRequested(reason=CancellationReason.FAILOVER, target=ToolTarget(tool_id="toolu_greet_1")),
                ToolApprovalCancelled(tool_id="toolu_greet_1", tool_name="greet", cancelled=True),
            ],
            id="agent_kit",
        ),
    ],
)
@pytest.mark.parametrize("disaster", DISASTERS)
async def test_a_disaster_during_a_pending_tool_approval_cancels_it(
    disaster: Disaster,
    pending: dict[str, Any],
    expected: list[ToolEvent | CancellationRequested],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    tool_id = f"{pending['id']}_1"
    model = _Model((pending,), ())
    async with agent_session(monkeypatch, tmp_path, model, config=ASK_FIRST) as session:

        async def strike_when_asked(event: AgentEvent) -> None:
            if isinstance(event.event, ToolApprovalRequested) and event.event.tool_id == tool_id:
                await disaster.strike(session)

        events = await session.collect(session.start_turn("Use the tool"), on_event=strike_when_asked)

    assert reply_text(events) == "Recovered."
    assert [e.event for e in events if isinstance(e.event, (ToolEvent, CancellationRequested))] == expected
    assert not (tmp_path / "out.txt").exists()
    _assert_model_calls_ended(events)


RUNNING = [
    pytest.param(SLEEP, "Bash", id="built_in"),
    pytest.param(WAIT, "wait_a_while", id="agent_kit"),
    pytest.param(WAIT_IN_AN_ACTIVITY, "wait_in_an_activity", id="agent_kit_activity"),
]


@pytest.mark.parametrize(("running", "tool_name"), RUNNING)
@pytest.mark.parametrize("disaster", DISASTERS)
async def test_a_disaster_during_a_running_tool_cancels_it(
    disaster: Disaster, running: dict[str, Any], tool_name: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    tool_id = f"{running['id']}_1"
    model = _Model((running,), ())
    async with agent_session(monkeypatch, tmp_path, model) as session:
        struck = False

        async def strike_once_it_runs(event: AgentEvent) -> None:
            nonlocal struck
            if isinstance(event.event, ToolStartEvent) and event.event.tool_id == tool_id and not struck:
                struck = True
                await asyncio.sleep(0.5)  # Let it get going
                await disaster.strike(session)

        events = await session.collect(session.start_turn("Use the tool"), on_event=strike_once_it_runs)

    assert reply_text(events) == "Recovered."
    assert [e.event for e in events if isinstance(e.event, (ToolEvent, CancellationRequested))] == [
        ToolRequested.model_construct(
            model_interaction_id=ANY,
            tool_id=tool_id,
            tool_name=tool_name,
            tool_input=running["input"],
        ),
        ToolStartEvent(tool_id=tool_id, tool_name=tool_name, tool_input=running["input"]),
        CancellationRequested(reason=CancellationReason.FAILOVER, target=ToolTarget(tool_id=tool_id)),
        ToolCancelled(tool_id=tool_id, tool_name=tool_name, cancelled=True),
    ]
    assert not (tmp_path / "slept.txt").exists()
    _assert_model_calls_ended(events)


@pytest.mark.parametrize("disaster", DISASTERS)
async def test_a_disaster_while_built_in_tools_run_in_parallel_cancels_each(
    disaster: Disaster, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    model = _Model((NAP, DOZE), ())
    async with agent_session(monkeypatch, tmp_path, model) as session:
        struck = False

        async def strike_once_both_run(event: AgentEvent) -> None:
            nonlocal struck
            if isinstance(event.event, ModelInteractionEnded) and not struck:
                struck = True
                await _until_running(NAP["input"]["command"], DOZE["input"]["command"])
                await disaster.strike(session)

        events = await session.collect(session.start_turn("Use the tools"), on_event=strike_once_both_run)

    assert reply_text(events) == "Recovered."
    tool_events = [e.event for e in events if isinstance(e.event, (ToolEvent, CancellationRequested))]
    by_tool = sorted(tool_events, key=lambda e: e.target.tool_id if isinstance(e, CancellationRequested) else e.tool_id)
    assert by_tool == [
        ToolRequested.model_construct(model_interaction_id=ANY, tool_id="toolu_doze_1", tool_name="Bash", tool_input=DOZE["input"]),
        CancellationRequested(reason=CancellationReason.FAILOVER, target=ToolTarget(tool_id="toolu_doze_1")),
        ToolCancelled(tool_id="toolu_doze_1", tool_name="Bash", cancelled=True),
        ToolRequested.model_construct(model_interaction_id=ANY, tool_id="toolu_nap_1", tool_name="Bash", tool_input=NAP["input"]),
        CancellationRequested(reason=CancellationReason.FAILOVER, target=ToolTarget(tool_id="toolu_nap_1")),
        ToolCancelled(tool_id="toolu_nap_1", tool_name="Bash", cancelled=True),
    ]
    _assert_model_calls_ended(events)


@pytest.mark.parametrize(("running", "tool_name"), RUNNING[:2])
async def test_cancelling_the_workflow_during_a_running_tool_cancels_it_without_a_request(
    running: dict[str, Any], tool_name: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    tool_id = f"{running['id']}_1"
    model = _Model((running,), ())
    async with agent_session(monkeypatch, tmp_path, model) as session:
        cancelled = False

        async def cancel_once_it_runs(event: AgentEvent) -> None:
            nonlocal cancelled
            if isinstance(event.event, ToolStartEvent) and event.event.tool_id == tool_id and not cancelled:
                cancelled = True
                await asyncio.sleep(0.5)  # Let it get going
                await session.handle.cancel()

        events = await session.collect(session.start_turn("Use the tool"), on_event=cancel_once_it_runs)

    assert [e.event for e in events if isinstance(e.event, (ToolEvent, CancellationRequested))] == [
        ToolRequested.model_construct(
            model_interaction_id=ANY,
            tool_id=tool_id,
            tool_name=tool_name,
            tool_input=running["input"],
        ),
        ToolStartEvent(tool_id=tool_id, tool_name=tool_name, tool_input=running["input"]),
        ToolCancelled(tool_id=tool_id, tool_name=tool_name, cancelled=True),
    ]
    assert not (tmp_path / "slept.txt").exists()
    _assert_model_calls_ended(events)


@pytest.mark.parametrize("disaster", DISASTERS)
async def test_steering_not_yet_claimed_survives_a_disaster(
    disaster: Disaster, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # The first attempt's tool never finishes, so the retried turn's tool brings the steering to Claude.
    model = _Model((WAIT,), (GREET,))
    async with agent_session(monkeypatch, tmp_path, model) as session:
        struck = False

        async def steer_then_strike(event: AgentEvent) -> None:
            nonlocal struck
            if isinstance(event.event, ToolStartEvent) and event.event.tool_id == "toolu_wait_1" and not struck:
                struck = True
                await session.steer(STEERING)
                await disaster.strike(session)

        events = await session.collect(session.start_turn("Do the work"), on_event=steer_then_strike)
        after_tools = json.dumps(session.api.requests[-1]["messages"])

    assert [e.event for e in events if isinstance(e.event, (ToolEvent, CancellationRequested, *STEERING_EVENTS))] == [
        ToolRequested.model_construct(
            model_interaction_id=ANY,
            tool_id="toolu_wait_1",
            tool_name="wait_a_while",
            tool_input={},
        ),
        ToolStartEvent(tool_id="toolu_wait_1", tool_name="wait_a_while", tool_input={}),
        SteeringEnqueued.model_construct(steering_id=ANY, text=STEERING),
        CancellationRequested(reason=CancellationReason.FAILOVER, target=ToolTarget(tool_id="toolu_wait_1")),
        ToolCancelled(tool_id="toolu_wait_1", tool_name="wait_a_while", cancelled=True),
        ToolRequested.model_construct(
            model_interaction_id=ANY,
            tool_id="toolu_greet_2",
            tool_name="greet",
            tool_input={"name": "Claude"},
        ),
        ToolStartEvent(tool_id="toolu_greet_2", tool_name="greet", tool_input={"name": "Claude"}),
        ToolEndEvent(tool_id="toolu_greet_2", tool_name="greet", tool_output="Hello Claude"),
        SteeringClaimed.model_construct(steering_ids=[ANY], tool_id="toolu_greet_2"),
    ]

    (enqueued,) = of_type(events, SteeringEnqueued)
    (claimed,) = of_type(events, SteeringClaimed)
    assert claimed.steering_ids == [enqueued.steering_id]
    assert STEERING in after_tools


@pytest.mark.parametrize("disaster", DISASTERS)
async def test_steering_already_claimed_is_not_claimed_again(
    disaster: Disaster, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # The first attempt's tool claims the steering, then the disaster hits the model call after it.
    model = _Model((GREET,), (), hold=(1, 2))
    async with agent_session(monkeypatch, tmp_path, model) as session:
        turn = asyncio.create_task(session.collect(session.start_turn("Do the work")))
        await model.reached[1].wait()
        await session.steer(STEERING)
        model.release[1].set()
        await model.reached[2].wait()
        await disaster.strike(session)
        model.release_all()
        events = await turn

    assert [e.event for e in events if isinstance(e.event, (ToolEvent, CancellationRequested, *STEERING_EVENTS))] == [
        SteeringEnqueued.model_construct(steering_id=ANY, text=STEERING),
        ToolRequested.model_construct(
            model_interaction_id=ANY,
            tool_id="toolu_greet_1",
            tool_name="greet",
            tool_input={"name": "Claude"},
        ),
        ToolStartEvent(tool_id="toolu_greet_1", tool_name="greet", tool_input={"name": "Claude"}),
        ToolEndEvent(tool_id="toolu_greet_1", tool_name="greet", tool_output="Hello Claude"),
        SteeringClaimed.model_construct(steering_ids=[ANY], tool_id="toolu_greet_1"),
    ]

    (enqueued,) = of_type(events, SteeringEnqueued)
    (claimed,) = of_type(events, SteeringClaimed)
    assert claimed.steering_ids == [enqueued.steering_id]
