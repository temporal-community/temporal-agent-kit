import asyncio
import os
from unittest.mock import AsyncMock, Mock

from google.genai import Client

from temporal_agent_kit.agent_protocol import MessageHandlerEnd, TextReply, ToolEndEvent
from temporal_agent_kit.ai_sdks.google_genai_plugin import GoogleGenAIPlugin
from temporal_agent_kit.ai_sdks.google_genai_plugin._temporal_interactions import _deserialize_event
from tests.ai_sdks.google_genai_plugin.lineage_workflow import DiceGame1, DiceGame2
from tests.dice.harness import dice_scenarios, run_match


@dice_scenarios(DiceGame1, DiceGame2)
async def test_lineage_workflow(live: bool, game: type):
    if live:
        with Client(api_key=os.environ["GEMINI_API_KEY"]) as client:
            await run_match(game, plugins=[GoogleGenAIPlugin(client)], live=True)

        return

    refereed = game is DiceGame2
    ready = asyncio.Barrier(2)
    histories = {}

    async def respond(player, steps):
        if steps[-1]["type"] == "user_input":
            if not refereed:
                await ready.wait()

            names = ["roll_red", "roll_blue"] if refereed else ["roll_die"]
            outputs = [
                {"type": "function_call", "id": f"{player}-{name}", "name": name, "arguments": {}}
                for name in names
            ]
            status = "requires_action"
        else:
            histories[player] = steps
            reply = "Blue wins!" if refereed else "2" if player == "Red" else "5"
            outputs = [{"type": "model_output", "content": [{"type": "text", "text": reply}]}]
            status = "completed"

        for index, step in enumerate(outputs):
            yield _deserialize_event({"event_type": "step.start", "index": index, "step": step})
            yield _deserialize_event({"event_type": "step.stop", "index": index})

        yield _deserialize_event({
            "event_type": "interaction.completed",
            "interaction": {"id": f"{player}-{status}", "status": status},
        })

    def create(*, system_instruction, input, **kwargs):
        player = "Referee" if refereed else "Red" if "Red" in system_instruction else "Blue"
        return respond(player, input)

    gemini = Mock()
    gemini.aio.interactions._client.with_options.return_value.interactions.create = AsyncMock(
        side_effect=create
    )
    trace = await run_match(game, plugins=[GoogleGenAIPlugin(gemini)], live=False)
    events = [item.event for item in trace]
    rolls = {e.tool_id: str(e.tool_output) for e in events if isinstance(e, ToolEndEvent)}
    assert set(histories) == ({"Referee"} if refereed else {"Red", "Blue"})
    for player, steps in histories.items():
        assert steps[0]["type"] == "user_input"
        calls = {step["id"] for step in steps if step["type"] == "function_call"}
        results = {step["call_id"]: step["result"] for step in steps if step["type"] == "function_result"}
        assert calls == results.keys()
        assert results == {key: value for key, value in rolls.items() if key.startswith(player)}

    output = next(e.output for e in events if isinstance(e, MessageHandlerEnd))
    expected = "Blue wins!" if refereed else "Red rolled 2. Blue rolled 5. Blue wins!"
    assert TextReply.model_validate(output).text == expected
