from collections.abc import AsyncIterable
from typing import Any
from uuid import uuid4

from strands.models import Model
from strands.models.openai import OpenAIModel
from strands.types.streaming import StreamEvent

from temporal_agent_kit.ai_sdks.strands_agents import StrandsPlugin, kit_observer_factory
from tests.ai_sdks.strands_agents.lineage_workflow import MODEL, DiceGame1, DiceGame2
from tests.dice.harness import dice_scenarios, run_match


class _RollThenEchoModel(Model):
    def update_config(self, **_model_config: Any) -> None:
        return None

    def get_config(self) -> dict[str, Any]:
        return {"model_id": MODEL}

    def structured_output(self, *_args: Any, **_kwargs: Any) -> Any:
        raise NotImplementedError

    async def stream(
        self, messages: Any, tool_specs: Any = None, *_args: Any, **_kwargs: Any
    ) -> AsyncIterable[StreamEvent]:
        yield {"messageStart": {"role": "assistant"}}
        rolls = [
            block["toolResult"]["content"][0]["text"] for block in messages[-1]["content"] if "toolResult" in block
        ]
        if rolls:
            reply = rolls[0] if len(rolls) == 1 else f"Rolls: {', '.join(rolls)}"
            yield {"contentBlockDelta": {"delta": {"text": reply}}}
            yield {"contentBlockStop": {}}
            yield {"messageStop": {"stopReason": "end_turn"}}
            return

        for spec in tool_specs:
            tool_use = {"toolUseId": uuid4().hex, "name": spec["name"]}
            yield {"contentBlockStart": {"start": {"toolUse": tool_use}}}
            yield {"contentBlockDelta": {"delta": {"toolUse": {"input": "{}"}}}}
            yield {"contentBlockStop": {}}

        yield {"messageStop": {"stopReason": "tool_use"}}


def _live_model() -> OpenAIModel:
    return OpenAIModel(model_id="gpt-6-sol", params={"reasoning_effort": "none"})


@dice_scenarios(DiceGame1, DiceGame2)
async def test_lineage_workflow(live: bool, game: type) -> None:
    plugin = StrandsPlugin(
        models={MODEL: _live_model if live else _RollThenEchoModel},
        observer_factory=kit_observer_factory,
    )

    await run_match(game, plugins=[plugin], live=live)
