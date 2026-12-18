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
    rolls = [workflow.random().randint(1, 6) for _ in range(count)]
    question = Choice(
        instructions="Which number was rolled?",
        criteria={str(n): f"The die shows {n}." for n in range(1, 7)},
    )
    results = await asyncio.gather(
        *(client.system_one(f"The die shows {roll}.", {"roll": question}) for roll in rolls)
    )
    return [result.response.choices["roll"].choice for result in results]


@agent.defn(name="DiceGame1")
class DiceGame1(TwoPlayers):
    async def take_turn(self, player: str, prompt: str) -> str:
        (roll,) = await self._runner.run_tool(player, roll_dice, 1)
        return roll


@agent.defn(name="DiceGame2")
class DiceGame2(Referee):
    async def take_turn(self, player: str, prompt: str) -> str:
        red, blue = await self._runner.run_tool(player, roll_dice, 2)
        if red == blue:
            outcome = "It's a tie!"
        else:
            outcome = "Red wins!" if int(red) > int(blue) else "Blue wins!"

        return f"Red rolled {red}. Blue rolled {blue}. {outcome}"
