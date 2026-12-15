// Turning model text deltas off, by the agent's streamModelDeltasDefault or the caller's
// AgentConfig.stream_model_deltas: with them off, an activity publishing through
// publisherFromActivity (the path every AI SDK integration uses) sends no reply_delta,
// thought_summary or text_annotation events, so no signal in workflow history carries one, while
// its other events and the handler's reply still arrive. By default they all stream, and the
// caller's value overrides the agent's default either way.

import assert from "node:assert/strict";
import { after, before, describe, it } from "node:test";
import type { WorkflowHandle } from "@temporalio/client";
import type { AgentEvent } from "@temporalio/agent-kit/agent-protocol";
import { collect, one, send, startEnv, type TestEnv } from "../support.ts";

let env: TestEnv;
before(async () => {
  env = await startEnv("stream-model-deltas");
});
after(async () => {
  await env.stop();
});

const BOUNDED = { timeout: 10_000 };
const MODEL_DELTA_TYPES = ["reply_delta", "thought_summary", "text_annotation"];

async function runOneTurn(
  workflowType: string,
  config: Record<string, unknown> = {},
): Promise<[WorkflowHandle, AgentEvent[]]> {
  const h = await env.start(workflowType, [config]);
  await send(h, "ask", { text: "hi" });
  return [h, await collect(env.client, h.workflowId)];
}

/**
 * The type of every event the workflow received by signal, read from its history. A stream publish
 * signal carries a batch of entries, each a base64-encoded Payload proto; a proto keeps a bytes
 * field verbatim, so the event's JSON is readable inside the decoded entry.
 */
async function signaledEventTypes(h: WorkflowHandle): Promise<string[]> {
  const types: string[] = [];
  for (const e of (await h.fetchHistory()).events ?? []) {
    for (const payload of e.workflowExecutionSignaledEventAttributes?.input?.payloads ?? []) {
      const input = JSON.parse(Buffer.from(payload.data!).toString()) as {
        items?: { data: string }[];
      };
      for (const entry of input.items ?? []) {
        const entryText = Buffer.from(entry.data, "base64").toString("latin1");
        const match = /"event":\{"type":"([a-z_]+)"/.exec(entryText);
        if (match) types.push(match[1]!);
      }
    }
  }
  return types;
}

describe("stream model deltas", () => {
  for (const [name, workflowType, config] of [
    ["the agent's default is off", "QuietDeltaProbeAgent", {}],
    ["the caller turns them off", "DeltaProbeAgent", { stream_model_deltas: false }],
  ] as const) {
    it(`drops model deltas from the stream and history when ${name}`, BOUNDED, async () => {
      const [h, events] = await runOneTurn(workflowType, config);

      const types = events.map((e) => e.event.type as string);
      for (const t of MODEL_DELTA_TYPES) assert.ok(!types.includes(t), t);
      for (const t of [
        "model_interaction_started",
        "tool_progress_delta",
        "model_interaction_ended",
      ])
        assert.ok(types.includes(t), t);
      assert.deepStrictEqual(one(events, "message_handler_end").output, { text: "Hello" });

      const signaled = await signaledEventTypes(h);
      assert.ok(signaled.includes("tool_progress_delta"), signaled.join());
      for (const t of MODEL_DELTA_TYPES) assert.ok(!signaled.includes(t), t);
    });
  }

  for (const [name, workflowType, config] of [
    ["by default", "DeltaProbeAgent", {}],
    ["when the caller turns them on", "QuietDeltaProbeAgent", { stream_model_deltas: true }],
  ] as const) {
    it(`streams model deltas ${name}`, BOUNDED, async () => {
      const [h, events] = await runOneTurn(workflowType, config);

      const types = events.map((e) => e.event.type as string);
      for (const t of MODEL_DELTA_TYPES) assert.ok(types.includes(t), t);
      const signaled = await signaledEventTypes(h);
      for (const t of MODEL_DELTA_TYPES) assert.ok(signaled.includes(t), signaled.join());
    });
  }
});
