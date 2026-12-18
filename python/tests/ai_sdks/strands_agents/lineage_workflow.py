from datetime import timedelta

from temporal_agent_kit import agent
from temporal_agent_kit.ai_sdks.strands_agents import as_strands_tool, kit_strands_agent
from tests.dice.workflow import DiceMatch, Referee, TwoPlayers, instructions, tools_for

MODEL = "dice"


class _StrandsDiceMatch(DiceMatch):
    async def take_turn(self, player: str, prompt: str) -> str:
        conversation = kit_strands_agent(
            self._runner,
            model=MODEL,
            system_prompt=instructions(player),
            tools=[as_strands_tool(self._runner, tool) for tool in tools_for(player)],
            start_to_close_timeout=timedelta(seconds=60),
            callback_handler=None,
        )

        return str(await conversation.invoke_async(prompt))


@agent.defn(name="DiceGame1")
class DiceGame1(_StrandsDiceMatch, TwoPlayers):
    pass


@agent.defn(name="DiceGame2")
class DiceGame2(_StrandsDiceMatch, Referee):
    pass
