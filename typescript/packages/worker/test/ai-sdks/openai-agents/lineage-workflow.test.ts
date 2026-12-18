import { randomUUID } from "node:crypto";
import type { ModelRequest, StreamEvent } from "@openai/agents-core";
import { OpenAIAgentsPlugin } from "../../../src/ai-sdks/openai-agents/index.ts";
import { lineageTests } from "../../lineage.ts";
import {
  functionCallItem,
  messageItem,
  responseDone,
  scriptedProvider,
  textDelta,
} from "./scripted-model.ts";

function dice({ input, tools }: ModelRequest): StreamEvent[] {
  const rolls = new Map<string, string>();
  for (const item of typeof input === "string" ? [] : input) {
    if (item.type !== "function_call_result") continue;

    const { output } = item;
    if (typeof output === "string") rolls.set(item.name, output);
    else if (!Array.isArray(output) && output.type === "text") rolls.set(item.name, output.text);
    else throw new Error(`Expected a text roll from ${item.name}`);
  }

  if (rolls.size === 0) {
    const calls = tools.map((tool) => {
      if (tool.type !== "function") throw new Error(`Unexpected dice tool: ${tool.type}`);

      return functionCallItem(`call_${randomUUID()}`, tool.name, "{}");
    });
    return [{ type: "response_started" }, responseDone(calls)];
  }

  const text =
    rolls.get("roll_die") ??
    `Red rolled ${rolls.get("roll_red")}. Blue rolled ${rolls.get("roll_blue")}.`;
  return [{ type: "response_started" }, textDelta(text), responseDone([messageItem(text)])];
}

lineageTests(import.meta.url, (live) =>
  new OpenAIAgentsPlugin(live ? {} : { modelProvider: scriptedProvider({ dice }) }),
);
