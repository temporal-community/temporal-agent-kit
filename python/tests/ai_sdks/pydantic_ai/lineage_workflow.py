from collections.abc import AsyncIterator
from uuid import uuid4

from pydantic_ai import Agent
from pydantic_ai.messages import ModelMessage, ModelRequest, ToolReturnPart
from pydantic_ai.models import Model
from pydantic_ai.models.function import AgentInfo, DeltaToolCall, DeltaToolCalls, FunctionModel

from temporal_agent_kit import agent
from temporal_agent_kit.ai_sdks.pydantic_ai import (
    KitDeps,
    TemporalAgentKitDurability,
    build_kit_toolset,
    kit_model,
)
from tests.dice.workflow import DiceMatch, Referee, TwoPlayers, instructions, tools_for


async def _roll_then_echo(
    messages: list[ModelMessage], info: AgentInfo
) -> AsyncIterator[str | DeltaToolCalls]:
    request = messages[-1]
    assert isinstance(request, ModelRequest)

    rolls = {
        part.tool_name: part.model_response_str()
        for part in request.parts
        if isinstance(part, ToolReturnPart)
    }
    if "roll_die" in rolls:
        yield rolls["roll_die"]
        return

    if rolls:
        yield f"Red rolled {rolls['roll_red']}. Blue rolled {rolls['roll_blue']}."
        return

    yield {
        index: DeltaToolCall(name=tool.name, json_args="{}", tool_call_id=uuid4().hex)
        for index, tool in enumerate(info.function_tools)
    }


def _dice_agent(player: str, model: Model | str) -> Agent[KitDeps, str]:
    return Agent(
        model,
        name=f"pydantic-ai-dice-{player.lower()}",
        deps_type=KitDeps,
        toolsets=[build_kit_toolset(tools_for(player), id="dice-tools")],
        capabilities=[TemporalAgentKitDurability()],
    )


class _PydanticDice(DiceMatch):
    dice_agent: Agent[KitDeps, str]

    async def take_turn(self, player: str, prompt: str) -> str:
        result = await self.dice_agent.run(
            prompt, instructions=instructions(player), deps=KitDeps(runner=self._runner)
        )
        return result.output


@agent.defn(name="DiceGame1")
class DiceGame1(_PydanticDice, TwoPlayers):
    dice_agent = _dice_agent("Player", kit_model(FunctionModel(stream_function=_roll_then_echo)))


@agent.defn(name="DiceGame2")
class DiceGame2(_PydanticDice, Referee):
    dice_agent = _dice_agent("Referee", kit_model(FunctionModel(stream_function=_roll_then_echo)))


@agent.defn(name="DiceGame1")
class LiveDiceGame1(_PydanticDice, TwoPlayers):
    dice_agent = _dice_agent("Player", "openai:gpt-6-sol")


@agent.defn(name="DiceGame2")
class LiveDiceGame2(_PydanticDice, Referee):
    dice_agent = _dice_agent("Referee", "openai:gpt-6-sol")
