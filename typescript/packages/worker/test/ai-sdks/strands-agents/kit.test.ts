// Unit-tests the Strands live translator (Strands event translation) in isolation: replays Strands
// model stream events through it with an in-memory publisher and checks the harness events it
// emits. Also checks kitStrandsAgent's refusals, which need no worker.

import assert from "node:assert/strict";
import { describe, it } from "node:test";
import { tool as strandsTool, type ModelStreamEvent } from "@strands-agents/sdk";
import { z } from "zod";
import type { TurnStreamContext } from "@temporalio/agent-kit/agent-protocol";
import type { AgentWorkflowRunner } from "@temporalio/agent-kit/agent-workflow";
import { asStrandsTool, kitStrandsAgent } from "@temporalio/agent-kit/ai-sdks/strands-agents";
import { publishStrandsStream } from "../../../src/ai-sdks/strands-agents/kit.ts";
import { sink } from "../../stream-sink.ts";

const CONTEXT: TurnStreamContext = {
  turn_id: "t-1",
  turn_number: 1,
  message_id: null,
  agent_id: "agent-abc",
  stream_model_deltas: true,
  scope: { parent: null, current: { model_interaction_id: "mi-1" } },
};

async function* from(events: ModelStreamEvent[]): AsyncIterable<ModelStreamEvent> {
  yield* events;
}

describe("Strands event translation", () => {
  it("streams a reply and reasoning inside the model-interaction bracket, with its usage", async (t) => {
    const { events, opened } = sink(t);
    await publishStrandsStream(
      { context: CONTEXT, model: "claude" },
      from([
        { type: "modelMessageStartEvent", role: "assistant" },
        {
          type: "modelContentBlockDeltaEvent",
          delta: { type: "reasoningContentDelta", text: "Thinking" },
        },
        {
          type: "modelContentBlockDeltaEvent",
          delta: { type: "reasoningContentDelta", signature: "sig" },
        },
        { type: "modelContentBlockDeltaEvent", delta: { type: "textDelta", text: "Hello" } },
        { type: "modelContentBlockDeltaEvent", delta: { type: "textDelta", text: ", world" } },
        { type: "modelContentBlockStopEvent" },
        { type: "modelMessageStopEvent", stopReason: "endTurn" },
        {
          type: "modelMetadataEvent",
          usage: { inputTokens: 12, outputTokens: 5, totalTokens: 17, cacheReadInputTokens: 4 },
        },
      ]),
      "750 milliseconds",
    );

    const mi = (events[0] as { model_interaction_id: string }).model_interaction_id;
    assert.deepStrictEqual(events, [
      {
        type: "model_interaction_started",
        model_interaction_id: mi,
        model: "claude",
        parent: null,
      },
      { type: "thought_summary", model_interaction_id: mi, delta: { text: "Thinking" } },
      { type: "thought_summary", model_interaction_id: mi, delta: { signature: "sig" } },
      { type: "reply_delta", model_interaction_id: mi, text: "Hello" },
      { type: "reply_delta", model_interaction_id: mi, text: ", world" },
      {
        type: "model_interaction_ended",
        model_interaction_id: mi,
        model: "claude",
        usage: {
          input_tokens: 12,
          output_tokens: 5,
          total_tokens: 17,
          thought_tokens: null,
          cached_tokens: 4,
          tool_use_tokens: null,
        },
      },
    ]);
    assert.deepStrictEqual(opened, [{ batchInterval: "750 milliseconds" }]);
  });

  it("publishes a tool call streamed in fragments as one tool_requested keyed by toolUseId", async (t) => {
    const { events } = sink(t);
    await publishStrandsStream(
      { context: CONTEXT, model: "claude" },
      from([
        {
          type: "modelContentBlockStartEvent",
          start: { type: "toolUseStart", toolUseId: "tu-1", name: "get_weather" },
        },
        {
          type: "modelContentBlockDeltaEvent",
          delta: { type: "toolUseInputDelta", input: '{"ci' },
        },
        {
          type: "modelContentBlockDeltaEvent",
          delta: { type: "toolUseInputDelta", input: 'ty": "Paris"}' },
        },
        { type: "modelContentBlockStopEvent" },
        {
          type: "modelContentBlockStartEvent",
          start: { type: "toolUseStart", toolUseId: "tu-2", name: "roll" },
        },
        { type: "modelContentBlockStopEvent" },
      ]),
    );

    const mi = (events[0] as { model_interaction_id: string }).model_interaction_id;
    assert.deepStrictEqual(
      events.filter((e) => e.type === "tool_requested"),
      [
        {
          type: "tool_requested",
          tool_id: "tu-1",
          tool_name: "get_weather",
          tool_input: { city: "Paris" },
          parent: { model_interaction_id: mi },
        },
        {
          type: "tool_requested",
          tool_id: "tu-2",
          tool_name: "roll",
          tool_input: {},
          parent: { model_interaction_id: mi },
        },
      ],
    );
  });

  it("leaves the bracket open when the stream fails", async (t) => {
    const { events } = sink(t);
    async function* failing(): AsyncIterable<ModelStreamEvent> {
      yield { type: "modelContentBlockDeltaEvent", delta: { type: "textDelta", text: "Hel" } };
      throw new Error("provider down");
    }
    await assert.rejects(
      publishStrandsStream({ context: CONTEXT, model: "claude" }, failing()),
      /provider down/,
    );
    const mi = (events[0] as { model_interaction_id: string }).model_interaction_id;
    assert.deepStrictEqual(events, [
      {
        type: "model_interaction_started",
        model_interaction_id: mi,
        model: "claude",
        parent: null,
      },
      { type: "reply_delta", model_interaction_id: mi, text: "Hel" },
    ]);
  });

  it("refuses a routing token that is not an Agent Kit stream route", async () => {
    await assert.rejects(
      publishStrandsStream("a-raw-topic", from([])),
      (e: unknown) => (e as { type?: string }).type === "KitStreamRouteMissing",
    );
  });
});

// The refusals happen before the runner is used, and a real runner needs a workflow.
const NO_RUNNER = {} as AgentWorkflowRunner;

describe("kitStrandsAgent", () => {
  it("refuses a Strands tool that is not an Agent Kit tool", () => {
    const roll = strandsTool({
      name: "roll",
      description: "Roll a die.",
      inputSchema: z.object({}),
      callback: () => 4,
    });
    assert.throws(
      () => kitStrandsAgent(NO_RUNNER, { model: "m", tools: [roll] }),
      /roll is not an Agent Kit tool/,
    );
  });

  for (const key of ["streamingTopic", "streamRoute"])
    it(`refuses its own streaming setting ${key}`, () => {
      assert.throws(
        () => kitStrandsAgent(NO_RUNNER, { model: "m", [key]: undefined } as never),
        new RegExp(key),
      );
    });

  it("refuses a callable that is not an Agent Kit tool", () => {
    assert.throws(
      () => asStrandsTool(NO_RUNNER, { name: "plain", invoke: async () => 1 } as never),
      /plain is not an Agent Kit tool/,
    );
  });
});
