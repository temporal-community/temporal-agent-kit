import asyncio
import json

import httpx2
from temporalio.typesafe import TypeSafePlugin
from typesafe_sdk import AsyncTypeSafeClient, RetryPolicy

from temporal_agent_kit.agent_protocol import (
    MessageHandlerEnd,
    ModelInteractionEnded,
    ModelInteractionStarted,
    TextReply,
    Tool,
    ToolEndEvent,
    ToolRequested,
    ToolStartEvent,
)
from tests.ai_sdks.integration_helpers.lineage import run_lineage_workflow
from tests.ai_sdks.typesafe.lineage_workflow import DiceGame1, DiceGame2
from tests.dice.harness import dice_scenarios


@dice_scenarios(DiceGame1, DiceGame2)
async def test_lineage_workflow(live: bool, game: type) -> None:
    ready = asyncio.Barrier(2)
    faces = ("1", "2", "3", "4", "5", "6")
    requests = []

    async def respond(request):
        requests.append(json.loads(request.content))
        answer, confidence, probabilities = (
            ("5", 0.60, {"1": 0.10, "2": 0.05, "3": 0.10, "4": 0.05, "5": 0.60, "6": 0.10}),
            ("3", 0.75, {"1": 0.05, "2": 0.05, "3": 0.75, "4": 0.05, "5": 0.05, "6": 0.05}),
        )[await ready.wait()]

        return httpx2.Response(
            200,
            json={
                "model": "jev-1.0",
                "usage": {"input_tokens": 10, "output_tokens": 1},
                "answers": {
                    "roll": {
                        "type": "choice",
                        "choice": answer,
                        "confidence": confidence,
                        "probabilities": probabilities,
                    }
                },
            },
        )

    options = {} if live else {
        "api_key": "fake",
        "model": "jev-latest",
        "transport": httpx2.MockTransport(respond),
    }
    async with AsyncTypeSafeClient(retry=RetryPolicy(max_retries=0), **options) as provider:
        trace = await run_lineage_workflow(
            game, "play", "Roll!", plugins=[TypeSafePlugin(provider)], live=live
        )

    events = [item.event for item in trace]
    assert not any(isinstance(e, ToolRequested) for e in events)
    tools = [e for e in events if isinstance(e, ToolStartEvent)]
    results = [e for e in events if isinstance(e, ToolEndEvent)]
    (reply,) = [e for e in events if isinstance(e, MessageHandlerEnd)]
    expected = {"Red": 1, "Blue": 1} if game is DiceGame1 else {"Referee": 2}
    assert len(tools) == len(results) == len(expected)
    assert all(tool.tool_name == "roll_dice" and tool.parent is None for tool in tools)
    assert {tool.tool_id: tool.tool_input["count"] for tool in tools} == expected
    rolls = {result.tool_id: result.tool_output for result in results}
    assert {key: len(values) for key, values in rolls.items()} == expected
    red, blue = rolls["Red"] + rolls["Blue"] if game is DiceGame1 else rolls["Referee"]
    assert TextReply.model_validate(reply.output).text.startswith(f"Red rolled {red}. Blue rolled {blue}.")

    assert red in faces and blue in faces
    if not live:
        assert {red, blue} == {"5", "3"}
        assert len(requests) == 2
        for body in requests:
            assert body["model"] == "jev-latest"
            assert body["state"] == "Roll!"
            assert body["questions"].keys() == {"roll"}
            roll = body["questions"]["roll"]
            assert roll["type"] == "choice"
            assert roll["criteria"] == dict.fromkeys(faces)

    starts = [e for e in events if isinstance(e, ModelInteractionStarted)]
    ends = [e for e in events if isinstance(e, ModelInteractionEnded)]
    ids = {e.model_interaction_id for e in starts}
    assert len(starts) == len(ends) == len(ids) == 2
    assert {e.model_interaction_id for e in ends} == ids

    for tool in tools:
        children = [e for e in starts if e.parent == Tool(tool_id=tool.tool_id)]
        assert len(children) == expected[tool.tool_id]
        result = next(e for e in results if e.tool_id == tool.tool_id)
        for child in children:
            end = next(e for e in ends if e.model_interaction_id == child.model_interaction_id)
            assert events.index(tool) < events.index(child) < events.index(end) < events.index(result)

    if game is DiceGame2:
        assert events[events.index(tools[0]) + 1 : events.index(results[0])] == [*starts, *ends]
