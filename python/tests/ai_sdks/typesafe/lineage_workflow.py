import asyncio

from temporalio import workflow

from tests.dice.workflow import Referee, TwoPlayers

with workflow.unsafe.imports_passed_through():
    from typesafe_sdk import Choice

    from temporal_agent_kit import AgentWorkflowRunner, agent
    from temporal_agent_kit.ai_sdks.typesafe import KitTypeSafe


@agent.tool_defn(inherently_safe=True)
async def roll_dice(count: int) -> list[str]:
    client = KitTypeSafe(runner=AgentWorkflowRunner.get())
    question = Choice(
        instructions="Pick 1, 2, 3, 4, 5, or 6 for this roll.",
        criteria={str(face): None for face in range(1, 7)},
    )

    results = await asyncio.gather(
        *(client.system_one("Roll!", {"roll": question}) for _ in range(count))
    )
    return [result.response.choices["roll"].choice for result in results]


@agent.defn(name="DiceGame1")
class DiceGame1(TwoPlayers):
    async def take_turn(self, player: str, prompt: str) -> str:
        (roll,) = await self._runner.run_tool(roll_dice, 1, tool_id=player)
        return roll


@agent.defn(name="DiceGame2")
class DiceGame2(Referee):
    async def take_turn(self, player: str, prompt: str) -> str:
        red, blue = await self._runner.run_tool(roll_dice, 2, tool_id=player)
        if red == blue:
            outcome = "It's a tie!"
        else:
            outcome = "Red wins!" if int(red) > int(blue) else "Blue wins!"

        return f"Red rolled {red}. Blue rolled {blue}. {outcome}"
