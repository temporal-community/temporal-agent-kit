import { z } from "zod";
import {
  type AgentWorkflowRunner,
  TextMessage,
  TextReply,
  ToolApprovalPolicy,
  defineAgent,
  handler,
  tool,
} from "@temporalio/agent-kit";

function die(name: string) {
  return tool({
    name,
    description: "Roll one six-sided die.",
    inputSchema: z.object({}),
    outputSchema: z.number(),
    inherentlySafe: true,
    execute: async () => 1 + Math.floor(Math.random() * 6),
  });
}

export interface DicePlayerInput {
  runner: AgentWorkflowRunner;
  player: "Red" | "Blue" | "Referee";
  prompt: string;
  instructions: string;
  tools: ReturnType<typeof die>[];
  live: boolean;
}

export function diceGames(runPlayer: (input: DicePlayerInput) => Promise<string>) {
  const handlers = {
    play: handler({ description: "Play a dice match.", input: TextMessage, output: TextReply }),
  };
  const initData = { schema: z.object({ live: z.boolean() }), required: true } as const;
  const approvalPolicyDefault = ToolApprovalPolicy.dangerouslySkipAll();
  const roll = die("roll_die");
  const refereeTools = [die("roll_red"), die("roll_blue")];

  const DiceGame1 = defineAgent({
    name: "DiceGame1",
    handlers,
    initData,
    approvalPolicyDefault,
    create: ({ runner, data }) => ({
      async play({ text }) {
        const rollFor = (player: "Red" | "Blue") =>
          runPlayer({
            runner,
            player,
            prompt: text,
            instructions: `You are ${player}. Call roll_die exactly once to roll a six-sided die. Reply with only the digit you rolled.`,
            tools: [roll],
            live: data.live,
          });

        const [redReply, blueReply] = await Promise.all([rollFor("Red"), rollFor("Blue")]);
        const red = Number(redReply);
        const blue = Number(blueReply);
        const outcome = red === blue ? "It's a tie!" : red > blue ? "Red wins!" : "Blue wins!";
        return { text: `Red rolled ${red}. Blue rolled ${blue}. ${outcome}` };
      },
    }),
  });

  const DiceGame2 = defineAgent({
    name: "DiceGame2",
    handlers,
    initData,
    approvalPolicyDefault,
    create: ({ runner, data }) => ({
      async play({ text }) {
        const reply = await runPlayer({
          runner,
          player: "Referee",
          prompt: text,
          instructions:
            "You are the Referee. Call roll_red and roll_blue exactly once each in parallel in your first response. Report both rolls and who wins. Highest roll wins.",
          tools: refereeTools,
          live: data.live,
        });
        return { text: reply };
      },
    }),
  });

  return { DiceGame1, DiceGame2 };
}
