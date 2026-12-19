import asyncio

from temporalio import workflow
from temporalio.contrib.workflow_streams import WorkflowStream

with workflow.unsafe.imports_passed_through():
    from temporal_agent_kit import AgentWorkflowRunner, agent
    from temporal_agent_kit.agent_protocol import AgentConfig, TextMessage, TextReply, ToolApprovalPolicy


@agent.tool_defn(inherently_safe=True)
async def roll_die() -> int:
    return workflow.random().randint(1, 6)


@agent.tool_defn(inherently_safe=True)
async def roll_red() -> int:
    return workflow.random().randint(1, 6)


@agent.tool_defn(inherently_safe=True)
async def roll_blue() -> int:
    return workflow.random().randint(1, 6)


def tools_for(player: str):
    return (roll_red, roll_blue) if player == "Referee" else (roll_die,)


def instructions(player: str) -> str:
    if player == "Referee":
        return (
            "You are the Referee. Call roll_red and roll_blue exactly once each in parallel "
            "in your first response. Report both rolls and who wins. Highest roll wins."
        )

    return (
        f"You are {player}. Call roll_die exactly once to roll a six-sided die. "
        "Reply with only the digit you rolled."
    )


class DiceMatch:
    @agent.init
    def __init__(self, config: AgentConfig) -> None:
        self._runner = AgentWorkflowRunner(
            config,
            stream=WorkflowStream(),
            approval_policy_default=ToolApprovalPolicy.dangerously_skip_all(),
        )

    async def take_turn(self, player: str, prompt: str) -> str:
        raise NotImplementedError


class TwoPlayers(DiceMatch):
    @agent.accepts
    async def play(self, message: TextMessage) -> TextReply:
        """Play one round of dice in two independent conversations."""
        replies = await asyncio.gather(
            self.take_turn("Red", message.text),
            self.take_turn("Blue", message.text),
        )
        red, blue = map(int, replies)
        if red == blue:
            outcome = "It's a tie!"
        else:
            outcome = "Red wins!" if red > blue else "Blue wins!"

        return TextReply(text=f"Red rolled {red}. Blue rolled {blue}. {outcome}")


class Referee(DiceMatch):
    @agent.accepts
    async def play(self, message: TextMessage) -> TextReply:
        """Ask the referee to run the match."""
        return TextReply(text=await self.take_turn("Referee", message.text))
