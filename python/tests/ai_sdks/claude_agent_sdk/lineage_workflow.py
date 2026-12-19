from __future__ import annotations

from temporalio import workflow
from temporalio.exceptions import ApplicationError

from tests.dice.workflow import DiceMatch, Referee, TwoPlayers, instructions, tools_for

with workflow.unsafe.imports_passed_through():
    from claude_agent_sdk import ClaudeAgentOptions, ResultMessage

    from temporal_agent_kit import agent
    from temporal_agent_kit.ai_sdks.claude_agent_sdk import AgentKitClaudeSDKClient


class _ClaudeDiceMatch(DiceMatch):
    async def take_turn(self, player: str, prompt: str) -> str:
        options = ClaudeAgentOptions(
            system_prompt=instructions(player),
            tools=[],
            setting_sources=[],
            max_turns=2,
        )
        client = AgentKitClaudeSDKClient(options, runner=self._runner, tools=tools_for(player))
        await client.connect()

        try:
            await client.query(prompt)
            async for message in client.receive_response():
                if isinstance(message, ResultMessage):
                    if message.is_error or not message.result:
                        raise ApplicationError(message.result or "Claude returned no roll.")

                    return message.result

            raise ApplicationError("Claude ended without a result.")
        finally:
            await client.disconnect()


@agent.defn(name="DiceGame1")
class DiceGame1(_ClaudeDiceMatch, TwoPlayers):
    pass


@agent.defn(name="DiceGame2")
class DiceGame2(_ClaudeDiceMatch, Referee):
    pass
