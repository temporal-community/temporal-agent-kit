import { asStrandsTools, kitStrandsAgent } from "@temporalio/agent-kit/ai-sdks/strands-agents";
import { diceGames } from "../../dice-workflow.ts";

export const { DiceGame1, DiceGame2 } = diceGames(async ({ runner, prompt, instructions, tools }) => {
  const agent = kitStrandsAgent(runner, {
    model: "dice",
    systemPrompt: instructions,
    tools: asStrandsTools(runner, tools),
    activityOptions: { startToCloseTimeout: "60 seconds" },
    printer: false,
  });

  const result = await agent.invoke(prompt);
  return result.lastMessage.content
    .flatMap((block) => (block.type === "textBlock" ? [block.text] : []))
    .join("");
});
