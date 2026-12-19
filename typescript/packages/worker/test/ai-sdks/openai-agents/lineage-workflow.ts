import { Agent } from "@openai/agents-core";
import { asOpenAIAgentTools, runStreamed } from "@temporalio/agent-kit/ai-sdks/openai-agents";
import { diceGames } from "../../dice-workflow.ts";

export const { DiceGame1, DiceGame2 } = diceGames(
  async ({ runner, player, prompt, instructions, tools, live }) => {
    const agent = new Agent({
      name: player,
      instructions,
      model: live ? "gpt-4.1-mini" : "dice",
      modelSettings: { parallelToolCalls: true },
      tools: asOpenAIAgentTools(runner, tools),
    });
    const result = await runStreamed(runner, agent, prompt);
    for await (const event of result) void event;
    await result.completed;

    return String(result.finalOutput);
  },
);
