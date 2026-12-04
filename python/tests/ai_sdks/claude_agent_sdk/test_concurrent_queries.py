from __future__ import annotations

from pathlib import Path

import pytest

from temporal_agent_kit.agent_protocol import AgentEvent, MessageHandlerError, MessageHandlerStart
from tests.ai_sdks.claude_agent_sdk._helpers import agent_session, of_type


async def test_a_second_query_mid_turn_raises(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    async with agent_session(monkeypatch, tmp_path) as session:
        await session.client.submit_message("ask_without_steering", {"text": "First question"})

        events: list[AgentEvent] = []
        sent_second = False
        async for item in await session.client.attach(on_item=lambda item, _: item):
            if not isinstance(item, AgentEvent):
                continue

            events.append(item)
            if isinstance(item.event, MessageHandlerStart) and not sent_second:
                sent_second = True
                await session.client.submit_message("ask_without_steering", {"text": "Second question"})

    (error,) = of_type(events, MessageHandlerError)
    assert "A query is already running on this client" in error.message
