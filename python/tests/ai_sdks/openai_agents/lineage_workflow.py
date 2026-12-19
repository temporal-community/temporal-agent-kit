from __future__ import annotations

from temporalio import workflow

with workflow.unsafe.imports_passed_through():
    from agents import Agent, ModelSettings, Runner

    from temporal_agent_kit import agent
    from temporal_agent_kit.ai_sdks.openai_agents import as_openai_agent_tool

from tests.dice.workflow import DiceMatch, Referee, TwoPlayers, instructions, tools_for


class _OpenAIDiceMatch(DiceMatch):
    async def take_turn(self, player: str, prompt: str) -> str:
        sdk_agent = Agent(
            name=player,
            instructions=instructions(player),
            tools=[as_openai_agent_tool(self._runner, tool) for tool in tools_for(player)],
            model_settings=ModelSettings(parallel_tool_calls=True),
        )
        result = Runner.run_streamed(sdk_agent, input=prompt, context=self._runner)
        async for _ in result.stream_events():
            pass

        return str(result.final_output)


@agent.defn(name="DiceGame1")
class DiceGame1(_OpenAIDiceMatch, TwoPlayers):
    pass


@agent.defn(name="DiceGame2")
class DiceGame2(_OpenAIDiceMatch, Referee):
    pass
