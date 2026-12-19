from typing import Any

import pytest

from temporal_agent_kit.agent_protocol import (
    AgentEvent,
    MessageHandlerEnd,
    MessageHandlerStart,
    ModelInteractionEnded,
    ModelInteractionStarted,
    TextReply,
    ToolEndEvent,
    ToolRequested,
    ToolStartEvent,
)
from tests.ai_sdks.integration_helpers.lineage import lineage_mode, run_lineage_workflow
from tests.dice.workflow import Referee


def dice_scenarios(game1: type, game2: type):
    def decorate(test):
        return pytest.mark.parametrize("game", [game1, game2], ids=["dice_game_1", "dice_game_2"])(
            lineage_mode(test)
        )

    return decorate


async def run_match(workflow: type, *, plugins: list[Any], live: bool) -> list[AgentEvent]:
    refereed = issubclass(workflow, Referee)
    text = "Play a dice match between Red and Blue." if refereed else "Roll!"
    events = await run_lineage_workflow(workflow, "play", text, plugins=plugins, live=live)

    assert_lineage(events, refereed=refereed)
    return events


def assert_lineage(events: list[AgentEvent], *, refereed: bool) -> None:
    (handler,) = [e for e in events if isinstance(e.event, MessageHandlerStart)]
    assert handler.message_id is not None
    (reply,) = [e for e in events if isinstance(e.event, MessageHandlerEnd)]
    assert reply.message_id == handler.message_id
    assert TextReply.model_validate(reply.event.output).text

    trace = [
        e for e in events if isinstance(e.event, (
            ModelInteractionStarted, ModelInteractionEnded, ToolRequested, ToolStartEvent, ToolEndEvent
        ))
    ]
    assert all(e.turn_id == handler.turn_id and e.message_id == handler.message_id for e in trace)
    items = [e.event for e in trace]
    starts = [e for e in items if isinstance(e, ModelInteractionStarted)]
    ends = [e for e in items if isinstance(e, ModelInteractionEnded)]
    model_ids = {e.model_interaction_id for e in starts}
    expected_models = 2 if refereed else 4
    assert all(e.parent is None for e in starts)
    assert len(model_ids) == len(starts) == len(ends) == expected_models
    assert {e.model_interaction_id: e.model for e in ends} == {
        e.model_interaction_id: e.model for e in starts
    }

    requests = [e for e in items if isinstance(e, ToolRequested)]
    expected_tools = ["roll_blue", "roll_red"] if refereed else ["roll_die", "roll_die"]
    assert sorted(e.tool_name for e in requests) == expected_tools
    assert len({e.tool_id for e in requests}) == len(requests)
    assert len([e for e in items if isinstance(e, (ToolStartEvent, ToolEndEvent))]) == 2 * len(requests)

    parents = {e.parent.model_interaction_id for e in requests}
    assert parents <= model_ids
    assert len(parents) == (1 if refereed else 2)

    for request in requests:
        (tool,) = [e for e in items if isinstance(e, ToolStartEvent) and e.tool_id == request.tool_id]
        (result,) = [e for e in items if isinstance(e, ToolEndEvent) and e.tool_id == request.tool_id]
        assert request.tool_name == tool.tool_name == result.tool_name
        assert request.parent == tool.parent
        assert 1 <= result.tool_output <= 6
