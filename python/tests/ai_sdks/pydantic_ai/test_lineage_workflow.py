from pydantic_ai.durable_exec.temporal import AgentPlugin, PydanticAIPlugin

from tests.ai_sdks.pydantic_ai.lineage_workflow import DiceGame1, DiceGame2, LiveDiceGame1, LiveDiceGame2
from tests.dice.harness import dice_scenarios, run_match


@dice_scenarios(DiceGame1, DiceGame2)
async def test_lineage_workflow(live: bool, game: type):
    if live:
        game = LiveDiceGame1 if game is DiceGame1 else LiveDiceGame2

    await run_match(
        game,
        plugins=[PydanticAIPlugin(), AgentPlugin(game.dice_agent)],
        live=live,
    )
