import { reactLoop } from "@temporalio/agent-kit";
import {
  InteractionConversation,
  functionParam,
  googleGenaiClient,
  type FunctionCallStep,
  type FunctionResultStepParam,
} from "@temporalio/agent-kit/ai-sdks/google-genai-plugin";
import { diceGames, type DicePlayerInput } from "../../dice-workflow.ts";

export const { DiceGame1, DiceGame2 } = diceGames(
  reactLoop(async ({ runner, prompt, instructions, tools, live }: DicePlayerInput) => {
    const gemini = googleGenaiClient({
      runner,
      activityConfig: { startToCloseTimeout: "1 minute" },
    });
    const conversation = new InteractionConversation();
    conversation.addUserText(prompt);

    async function invokeTool(call: FunctionCallStep): Promise<FunctionResultStepParam> {
      const tool = tools.find((candidate) => candidate.name === call.name);
      if (!tool) throw new Error(`Unknown tool: ${call.name}`);

      const output = await runner.runTool(call.id, tool, call.arguments);
      return {
        type: "function_result",
        call_id: call.id,
        name: call.name,
        result: String(output),
        is_error: false,
        ...(call.signature ? { signature: call.signature } : {}),
      };
    }

    while (true) {
      const stream = await gemini.interactions.create({
        model: live ? "gemini-3.8-flash" : "gemini-test-model",
        input: conversation.steps,
        system_instruction: instructions,
        tools: tools.map(functionParam),
        stream: true,
      });
      const reply = await conversation.readReply(stream);
      if (!reply.functionCalls.length) return reply.text;

      conversation.addFunctionResults(await Promise.all(reply.functionCalls.map(invokeTool)));
    }
  }),
);
