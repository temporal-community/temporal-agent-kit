// The streamed Interactions activity's translation of Gemini's SSE events into turn events, as
// Python's _interactions_activity.py publishes them: the model-interaction bracket around the
// call, reply/thought/annotation deltas, one tool_requested per function call when its step stops
// (its streamed arguments merged), file_search and the events returned verbatim.

import assert from "node:assert/strict";
import { describe, it } from "node:test";
import type { Interactions } from "@google/genai";
import type { TurnStreamContext } from "@temporalio/agent-kit/agent-protocol";
import { makeGeminiInteractionsCreateStreamed } from "../../../src/ai-sdks/google-genai-plugin/index.ts";
import { sink } from "../../stream-sink.ts";
import { ScriptedGemini, call, completed, created, text, type Event } from "./script.ts";

const USAGE = {
  total_input_tokens: 12,
  total_output_tokens: 7,
  total_thought_tokens: 3,
  total_cached_tokens: 2,
  total_tool_use_tokens: 1,
  total_tokens: 25,
  input_tokens_by_modality: [{ modality: "text", tokens: 12 }],
};

const CONTEXT: TurnStreamContext = {
  turn_id: "t-1",
  turn_number: 1,
  message_id: null,
  agent_id: "agent-abc",
  stream_model_deltas: true,
  scope: { parent: null, current: { model_interaction_id: "mi-1" } },
};

async function* failing(events: readonly Event[], error: Error): AsyncGenerator<Event> {
  yield* events;
  throw error;
}

describe("the interactions activity's stream translation", () => {
  it("publishes Python's harness events, in order, for a scripted stream", async (t) => {
    const annotationDelta: Interactions.StepDelta.TextAnnotationDelta = {
      type: "text_annotation_delta",
      annotations: [{ type: "file_citation", document_uri: "doc-1", start_index: 0, end_index: 5 }],
    };
    const events: Event[] = [
      created(),
      { event_type: "step.start", index: 0, step: { type: "thought" } },
      {
        event_type: "step.delta",
        index: 0,
        delta: { type: "thought_summary", content: { type: "text", text: "Considering." } },
      },
      { event_type: "step.delta", index: 0, delta: { type: "thought_signature", signature: "s" } },
      { event_type: "step.stop", index: 0 },
      { event_type: "step.start", index: 1, step: { type: "model_output" } },
      { event_type: "step.delta", index: 1, delta: { type: "text", text: "Hel" } },
      { event_type: "step.delta", index: 1, delta: { type: "text", text: "" } },
      { event_type: "step.delta", index: 1, delta: { type: "text", text: "lo" } },
      { event_type: "step.delta", index: 1, delta: annotationDelta },
      { event_type: "step.stop", index: 1 },
      ...call(2, "call_1", "get_weather", '{"city": "Paris"}'),
      { event_type: "step.start", index: 3, step: { type: "file_search_call", id: "fs_1" } },
      { event_type: "step.delta", index: 3, delta: { type: "file_search_call" } },
      { event_type: "step.stop", index: 3 },
      { event_type: "step.start", index: 4, step: { type: "file_search_result", call_id: "fs_1" } },
      { event_type: "step.stop", index: 4 },
      {
        event_type: "step.start",
        index: 5,
        step: { type: "function_call", id: "call_2", name: "lookup", arguments: { id: 7 } },
      },
      { event_type: "step.stop", index: 5 },
      ...call(6, "call_3", "lookup", '{"id": '),
      { event_type: "error", error: { code: "unavailable", message: "ignored by the activity" } },
      completed("int-1", USAGE),
    ];
    const { events: published, disposed } = sink(t);
    const activity = makeGeminiInteractionsCreateStreamed(new ScriptedGemini([events]));
    await activity({ model: "gemini-test", input: "Hi", stream: true }, CONTEXT);

    const mi = (published[0] as { model_interaction_id: string }).model_interaction_id;
    assert.deepStrictEqual(published, [
      {
        type: "model_interaction_started",
        model_interaction_id: mi,
        model: "gemini-test",
        parent: null,
      },
      {
        type: "thought_summary",
        model_interaction_id: mi,
        delta: { type: "thought_summary", content: { type: "text", text: "Considering." } },
      },
      { type: "reply_delta", model_interaction_id: mi, text: "Hel" },
      { type: "reply_delta", model_interaction_id: mi, text: "lo" },
      { type: "text_annotation", model_interaction_id: mi, delta: annotationDelta },
      {
        type: "tool_requested",
        tool_id: "call_1",
        tool_name: "get_weather",
        tool_input: { city: "Paris" },
        parent: { model_interaction_id: mi },
      },
      {
        type: "tool_requested",
        tool_id: "fs_1",
        tool_name: "file_search",
        tool_input: {},
        parent: { model_interaction_id: mi },
      },
      {
        type: "tool_start",
        tool_id: "fs_1",
        tool_name: "file_search",
        tool_input: {},
        parent: { model_interaction_id: mi },
      },
      { type: "tool_end", tool_id: "fs_1", tool_name: "file_search", tool_output: null },
      {
        type: "tool_requested",
        tool_id: "call_2",
        tool_name: "lookup",
        tool_input: { id: 7 },
        parent: { model_interaction_id: mi },
      },
      // Malformed streamed arguments are shown as {} rather than failing the activity.
      {
        type: "tool_requested",
        tool_id: "call_3",
        tool_name: "lookup",
        tool_input: {},
        parent: { model_interaction_id: mi },
      },
      {
        type: "model_interaction_ended",
        model_interaction_id: mi,
        model: "gemini-test",
        usage: {
          input_tokens: 12,
          output_tokens: 7,
          thought_tokens: 3,
          cached_tokens: 2,
          tool_use_tokens: 1,
          total_tokens: 25,
        },
      },
    ]);
    assert.equal(disposed(), 1);
  });

  it("leaves the model interaction open when the stream fails mid-way", async (t) => {
    const { events: published, disposed } = sink(t);
    const broken = new Error("connection reset");
    const activity = makeGeminiInteractionsCreateStreamed({
      interactions: { create: async () => failing([created(), ...text(0, "Hi")], broken) },
    });
    await assert.rejects(
      activity({ model: "gemini-test", input: "Hi", stream: true }, CONTEXT),
      broken,
    );

    const mi = (published[0] as { model_interaction_id: string }).model_interaction_id;
    assert.deepStrictEqual(published, [
      {
        type: "model_interaction_started",
        model_interaction_id: mi,
        model: "gemini-test",
        parent: null,
      },
      { type: "reply_delta", model_interaction_id: mi, text: "Hi" },
    ]);
    assert.equal(disposed(), 1);
  });

  it("returns every event verbatim and calls the SDK with its retries off", async () => {
    const events = [created(), ...text(0, "Hi"), completed()];
    const gemini = new ScriptedGemini([events]);
    const activity = makeGeminiInteractionsCreateStreamed(gemini);
    const result = await activity({ model: "gemini-test", input: "Hi", stream: true }, null);
    assert.deepStrictEqual(result, { events });
    assert.deepStrictEqual(gemini.requests, [
      {
        params: { model: "gemini-test", input: "Hi", stream: true },
        options: { retries: { strategy: "none" } },
      },
    ]);
  });
});
