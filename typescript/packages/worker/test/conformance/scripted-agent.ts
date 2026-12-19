// The scripted integration: a test-only agent whose inner loop plays a Script instead of calling a
// model, the twin of python/tests/conformance/scripted_agent.py. It publishes the events a model
// integration would (model interactions, reply deltas, tool requests), exactly as the script
// states them, and leaves everything else to the harness core, through the public authoring API
// only. A worker bundles this module as its workflows; worker.ts registers the `add` activity.

import { condition, proxyActivities, workflowInfo } from "@temporalio/workflow";
import { z } from "zod";
import {
  AutoApprovalCriteria,
  MidTurn,
  ToolApprovalPolicy,
  activityTool,
  defineAgent,
  handler,
  injected,
  reactLoop,
  state,
  tool,
  AgentWorkflowRunner,
  type TurnStreamContext,
  type AnyKitTool,
  type AutoApprovalDecision,
} from "@temporalio/agent-kit";
import { prepareModelInteraction } from "@temporalio/agent-kit/agent-workflow";
import { Script, ScriptReply, TOOL_NAMES, type ModelCall, type ToolCall } from "./script.ts";

export const SCRIPTED_AGENT = "ScriptedAgent";

export const add = activityTool({
  name: "add",
  description: "Add two integers.",
  inputSchema: z.object({ a: z.number().int(), b: z.number().int() }),
  outputSchema: z.number().int(),
  activityOptions: { startToCloseTimeout: "30 seconds" },
});

export const lookup = activityTool({
  name: "lookup",
  description: "Look up an entry: a structured result.",
  inputSchema: z.object({ key: z.string() }),
  outputSchema: z.object({
    key: z.string(),
    tags: z.array(z.string()),
    count: z.number().int(),
    found: z.boolean(),
    note: z.string().nullable(),
  }),
  activityOptions: { startToCloseTimeout: "30 seconds" },
});

const echo = tool({
  name: "echo",
  description: "Return the text unchanged.",
  inputSchema: z.object({ text: z.string() }),
  outputSchema: z.string(),
  execute: async ({ text }) => text,
});

const noop = tool({
  name: "noop",
  description: "Do nothing: no result.",
  inputSchema: z.object({ text: z.string() }),
  execute: async () => undefined,
});

const fail = tool({
  name: "fail",
  description: "Fail with the message.",
  inputSchema: z.object({ message: z.string() }),
  outputSchema: z.string(),
  execute: async ({ message }) => {
    throw new Error(message);
  },
});

const gated = tool({
  name: "gated",
  description: "An action the approval policy gates.",
  inputSchema: z.object({ action: z.string() }),
  outputSchema: z.string(),
  execute: async ({ action }) => `done: ${action}`,
});

const askClient = tool({
  name: "ask_client",
  description: "Ask the attached client a question.",
  inputSchema: z.object({ question: z.string() }),
  outputSchema: z.string(),
});

const { publishModelCall } = proxyActivities<{
  publishModelCall(context: TurnStreamContext, call: ModelCall): Promise<void>;
}>({ startToCloseTimeout: "30 seconds" });

const simulateModelCall = reactLoop(async (runner: AgentWorkflowRunner, call: ModelCall) => {
  prepareModelInteraction(call.id);
  await publishModelCall(runner.currentStreamContext!, call);

  for (const request of call.tool_calls) {
    await runTool(runner, request);
    runner.claimSteering({ toolId: request.id });
  }

  return call.reply.join("");
});

const callModel = tool({
  name: "call_model",
  description: "Run the scripted model calls and return their replies.",
  inputSchema: z.object({}),
  outputSchema: z.string(),
  injected: { model_calls: injected<ModelCall[]>() },
  execute: async (_, { model_calls }) => {
    const runner = AgentWorkflowRunner.get();
    let reply = "";
    for (const call of model_calls) reply += await simulateModelCall(runner, call);

    return reply;
  },
});

const TOOLS: Record<(typeof TOOL_NAMES)[number], AnyKitTool> = {
  add,
  lookup,
  echo,
  noop,
  fail,
  gated,
  ask_client: askClient,
  call_model: callModel,
};

const CRITERIA = AutoApprovalCriteria.parse({
  sets: {
    actions: {
      effect: "Runs the named action, such as a deploy or a delete. A delete cannot be undone.",
      escalate_when: ["The action deletes something."],
    },
  },
  default: "actions",
});

const evaluateUntilCancelled = Object.assign(
  async (): Promise<AutoApprovalDecision> => {
    await condition(() => false);
    throw new Error("unreachable");
  },
  { evaluatorLabel: "evaluate_until_cancelled" },
);

const Entries = z.object({ values: z.record(z.string(), z.string()).default({}) });

const play = (description: string, midTurn: MidTurn) =>
  handler({ description, input: Script, output: ScriptReply, midTurn });

async function runTool(runner: AgentWorkflowRunner, call: ToolCall): Promise<void> {
  const injections = call.name === "call_model" ? { model_calls: call.model_calls } : {};

  // A failed call is the model's next input.
  await runner.runTool(call.id, TOOLS[call.name], call.args, { injections }).catch(() => undefined);
}

async function playScript(
  runner: AgentWorkflowRunner,
  entries: { mutate(recipe: (d: { values: Record<string, string> }) => void): void },
  subagents: Map<string, string>,
  script: Script,
): Promise<z.output<typeof ScriptReply>> {
  const reply: string[] = [];
  for (const step of script.steps) {
    switch (step.step) {
      case "model":
        reply.push(await simulateModelCall(runner, step));
        break;
      case "standalone_tool_call":
        await runTool(runner, step);
        break;
      case "steer":
        runner.steer(step.text);
        break;
      case "state_set":
        entries.mutate((d) => {
          d.values[step.key] = step.value;
        });
        break;
      case "state_delete":
        entries.mutate((d) => {
          // As Python's `del`: a missing key fails the step.
          if (!(step.key in d.values)) throw new Error(`'${step.key}'`);
          delete d.values[step.key];
        });
        break;
      case "subagent_start": {
        const info = workflowInfo();
        subagents.set(
          step.name,
          await runner.startSubagent("scripted", info.workflowType, info.taskQueue),
        );
        break;
      }
      case "subagent_send":
        // A failed turn is the model's next input.
        await runner
          .runSubagentTurn(subagents.get(step.name)!, step.handler, step.script)
          .catch(() => undefined);
        break;
      case "subagent_stop": {
        const handle = subagents.get(step.name)!;
        subagents.delete(step.name);
        await runner.stopSubagent(handle);
        break;
      }
      case "raise":
        throw new Error(step.message);
    }
  }
  return { text: reply.join("") };
}

export const ScriptedAgent = defineAgent({
  name: SCRIPTED_AGENT,
  approvalPolicyDefault: ToolApprovalPolicy.allowTools([
    "add",
    "lookup",
    "echo",
    "noop",
    "fail",
    "ask_client",
    "call_model",
  ]),
  autoApprovalCriteriaDefault: CRITERIA,
  autoModeEvaluator: evaluateUntilCancelled,
  states: { entries: state(Entries) },
  handlers: {
    run_reject: play("Play the script; refused while a turn is open.", MidTurn.REJECT),
    run_enqueue: play("Play the script; queued behind an open turn.", MidTurn.ENQUEUE),
    run_accept: play("Play the script; joins an open turn.", MidTurn.ACCEPT),
  },
  create: ({ runner, state: { entries } }) => {
    const subagents = new Map<string, string>();
    const run = (script: Script) => playScript(runner, entries, subagents, script);
    return {
      run_reject: run,
      run_enqueue: run,
      run_accept: run,
      // Keep a closed agent's workflow running, so a message sent after close reaches the agent
      // and is refused by it rather than by the server for a completed workflow.
      teardown: () => condition(() => false),
    };
  },
});
