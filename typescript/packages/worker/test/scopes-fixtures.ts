import {
  TextMessage,
  TextReply,
  ToolApprovalPolicy,
  activityTool,
  defineAgent,
  handler,
  modelInteraction,
  reactLoop,
  tool,
} from "@temporalio/agent-kit";
import { proxyActivities } from "@temporalio/workflow";
import { z } from "zod";
import type * as activities from "./scopes-activities.ts";

const activityOptions = {
  startToCloseTimeout: "5 seconds",
  retry: { maximumAttempts: 2, initialInterval: "10 milliseconds" },
} as const;

export const probeTool = activityTool({
  name: "probe_tool",
  description: "Fail the first attempt when requested.",
  inputSchema: z.object({ failFirst: z.boolean() }),
  outputSchema: z.string(),
  activityOptions,
});

const { retryModel } = proxyActivities<typeof activities>(activityOptions);

export const ScopeAgent = defineAgent({
  name: "ScopeAgent",
  handlers: {
    probe: handler({
      description: "Probe model and tool scopes.",
      input: TextMessage,
      output: TextReply,
    }),
  },
  approvalPolicyDefault: ToolApprovalPolicy.dangerouslySkipAll(),
  create: ({ runner }) => {
    const callModel = modelInteraction((failFirst: boolean = false) =>
      retryModel(runner.currentStreamContext!, failFirst),
    );

    const outerTool = tool({
      name: "outer_tool",
      description: "Call the probe tool directly.",
      inputSchema: z.object({}),
      outputSchema: z.string(),
      execute: () => runner.runTool("inner", probeTool, { failFirst: false }),
    });

    const loop = reactLoop(async () => {
      for (const toolId of ["tool-1", "tool-2"]) {
        await callModel();
        await runner.runTool(toolId, probeTool, { failFirst: false });
      }
    });

    const standaloneTool = tool({
      name: "standalone_tool",
      description: "Run a ReAct loop.",
      inputSchema: z.object({}),
      outputSchema: z.string(),
      execute: async () => {
        await loop();
        return "ok";
      },
    });

    return {
      async probe({ text }) {
        if (text === "model_retry") await reactLoop(callModel)(true);
        else if (text === "tool_retry")
          await runner.runTool("tool-1", probeTool, { failFirst: true });
        else if (text === "nested_tools") await runner.runTool("outer", outerTool, {});
        else if (text === "react_loop") await loop();
        else if (text === "standalone_tool") await runner.runTool("outer", standaloneTool, {});

        return { text: "ok" };
      },
    };
  },
});
