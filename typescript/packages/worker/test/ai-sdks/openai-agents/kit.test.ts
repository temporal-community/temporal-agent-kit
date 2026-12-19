// OpenAI event translation in isolation (port of tests/ai_sdks/openai_agents/test_stream_observer.py):
// scripted agents-core stream events through the publisher, publishing to an in-memory sink, and
// the exact harness events it publishes, in order.

import assert from "node:assert/strict";
import { describe, it } from "node:test";
import type { StreamEvent } from "@openai/agents-core";
import type { TurnStreamContext } from "@temporalio/agent-kit/agent-protocol";
import { publishOpenAIStream } from "../../../src/ai-sdks/openai-agents/kit.ts";
import { sink } from "../../stream-sink.ts";
import {
  annotationAdded,
  argsDelta,
  argsDone,
  fnCallAdded,
  functionCallItem,
  reasoningDelta,
  responseDone,
  textDelta,
} from "./scripted-model.ts";

const context = (turn_id: string): TurnStreamContext => ({
  turn_id,
  turn_number: 1,
  message_id: null,
  agent_id: "agent-abc",
  stream_model_deltas: true,
  scope: { parent: null, current: { model_interaction_id: "mi-1" } },
});

async function* streamOf(events: StreamEvent[], failure?: Error): AsyncIterable<StreamEvent> {
  yield* events;
  if (failure) throw failure;
}

const usage = {
  input_tokens: 11,
  output_tokens: 22,
  total_tokens: 33,
  cached_tokens: 5,
  thought_tokens: 7,
  tool_use_tokens: null,
};

describe("OpenAI event translation", () => {
  it("translates a full call into the bracket, reply, thought, annotation and one tool_requested", async (t) => {
    const out = sink(t);
    await publishOpenAIStream(
      context("t-1"),
      { model: "gpt-5.1" },
      streamOf([
        { type: "response_started" },
        textDelta("Hel"),
        textDelta("lo"),
        reasoningDelta("thinking..."),
        annotationAdded(),
        fnCallAdded("fc_item_1", "call_XYZ", "lookup"),
        argsDelta("fc_item_1", '{"q":'),
        argsDelta("fc_item_1", ' "cats"}'),
        argsDone("fc_item_1", "lookup", '{"q": "cats"}'),
        responseDone([functionCallItem("call_XYZ", "lookup", '{"q": "cats"}')]),
      ]),
    );
    const mi = (out.events[0] as { model_interaction_id: string }).model_interaction_id;
    assert.deepStrictEqual(out.events, [
      {
        type: "model_interaction_started",
        model_interaction_id: mi,
        model: "gpt-5.1",
        parent: null,
      },
      { type: "reply_delta", model_interaction_id: mi, text: "Hel" },
      { type: "reply_delta", model_interaction_id: mi, text: "lo" },
      {
        type: "thought_summary",
        model_interaction_id: mi,
        delta: {
          type: "response.reasoning_summary_text.delta",
          delta: "thinking...",
          item_id: "rs_1",
        },
      },
      {
        type: "text_annotation",
        model_interaction_id: mi,
        delta: {
          type: "response.output_text.annotation.added",
          annotation: { type: "url_citation", url: "https://example.com" },
          item_id: "msg_1",
        },
      },
      {
        type: "tool_requested",
        tool_id: "call_XYZ",
        tool_name: "lookup",
        tool_input: { q: "cats" },
        parent: { model_interaction_id: mi },
      },
      { type: "model_interaction_ended", model_interaction_id: mi, model: "gpt-5.1", usage },
    ]);
    assert.equal(out.disposed(), 1);
  });

  it("assembles tool_requested from the streamed fragments when the done event carries no arguments", async (t) => {
    const out = sink(t);
    await publishOpenAIStream(
      context("t-2"),
      { model: null },
      streamOf([
        fnCallAdded("fc_item_9", "call_BUF", "search"),
        argsDelta("fc_item_9", '{"n": '),
        argsDelta("fc_item_9", "42}"),
        argsDone("fc_item_9", "search", ""),
        responseDone([functionCallItem("call_BUF", "search", '{"n": 42}')]),
      ]),
    );
    const mi = (out.events[0] as { model_interaction_id: string }).model_interaction_id;
    const requested = out.events.filter((e) => e.type === "tool_requested");
    assert.deepStrictEqual(requested, [
      {
        type: "tool_requested",
        tool_id: "call_BUF",
        tool_name: "search",
        tool_input: { n: 42 },
        parent: { model_interaction_id: mi },
      },
    ]);
  });

  it("publishes model_interaction_started at dispatch, before any event arrives", async (t) => {
    const out = sink(t);

    async function* stream() {
      assert.deepStrictEqual(out.events, [
        {
          type: "model_interaction_started",
          model_interaction_id: "mi-1",
          model: "gpt-5.1",
          parent: null,
        },
      ]);
      yield textDelta("hi");
    }

    await publishOpenAIStream(context("t-4"), { model: "gpt-5.1" }, stream());
    assert.equal(out.events.at(-1)?.type, "model_interaction_ended");
  });

  it("closes the bracket with no usage when the call streamed nothing", async (t) => {
    const out = sink(t);
    await publishOpenAIStream(context("t-3"), { model: null }, streamOf([]));
    const mi = (out.events[0] as { model_interaction_id: string }).model_interaction_id;
    assert.deepStrictEqual(out.events, [
      {
        type: "model_interaction_started",
        model_interaction_id: mi,
        model: null,
        parent: null,
      },
      { type: "model_interaction_ended", model_interaction_id: mi, model: null, usage: null },
    ]);
  });

  it("leaves the bracket open and rethrows when the stream fails mid-call", async (t) => {
    const out = sink(t);
    const failure = new Error("connection reset");
    await assert.rejects(
      publishOpenAIStream(
        context("t-7"),
        { model: "gpt-5.1" },
        streamOf([textDelta("partial")], failure),
      ),
      failure,
    );
    const mi = (out.events[0] as { model_interaction_id: string }).model_interaction_id;
    assert.deepStrictEqual(out.events, [
      {
        type: "model_interaction_started",
        model_interaction_id: mi,
        model: "gpt-5.1",
        parent: null,
      },
      { type: "reply_delta", model_interaction_id: mi, text: "partial" },
    ]);
    assert.equal(out.disposed(), 1);
  });

  it("requests a function call that streamed no Responses events from the completed response", async (t) => {
    // A Chat Completions model streams no function_call_arguments events; its calls arrive only
    // on response_done.
    const out = sink(t);
    await publishOpenAIStream(
      context("t-8"),
      { model: null },
      streamOf([responseDone([functionCallItem("call_CC", "lookup", '{"q": "dogs"}')])]),
    );
    const mi = (out.events[0] as { model_interaction_id: string }).model_interaction_id;
    assert.deepStrictEqual(
      out.events.filter((e) => e.type === "tool_requested"),
      [
        {
          type: "tool_requested",
          tool_id: "call_CC",
          tool_name: "lookup",
          tool_input: { q: "dogs" },
          parent: { model_interaction_id: mi },
        },
      ],
    );
  });

  it("treats malformed function-call arguments as an empty input", async (t) => {
    const out = sink(t);
    await publishOpenAIStream(
      context("t-9"),
      { model: null },
      streamOf([fnCallAdded("fc", "call_BAD", "lookup"), argsDone("fc", "lookup", "[1, 2")]),
    );
    const mi = (out.events[0] as { model_interaction_id: string }).model_interaction_id;
    assert.deepStrictEqual(
      out.events.filter((e) => e.type === "tool_requested"),
      [
        {
          type: "tool_requested",
          tool_id: "call_BAD",
          tool_name: "lookup",
          tool_input: {},
          parent: { model_interaction_id: mi },
        },
      ],
    );
  });
});

describe("flush cadence", () => {
  it("opens the client with the publisher's batch interval", async (t) => {
    const out = sink(t);
    await publishOpenAIStream(
      context("t-5"),
      { model: null, batchInterval: "750 milliseconds" },
      streamOf([]),
    );
    assert.deepStrictEqual(out.opened, [{ batchInterval: "750 milliseconds" }]);
  });

  it("defers to the harness default publish interval when given none", async (t) => {
    const out = sink(t);
    await publishOpenAIStream(context("t-6"), { model: null }, streamOf([]));
    assert.deepStrictEqual(out.opened, [{ batchInterval: "50 milliseconds" }]);
  });

  it("routes the model stream to the supplied context", async (t) => {
    const out = sink(t);
    const route = context("t-10");
    await publishOpenAIStream(route, { model: "gpt-5.1", batchInterval: "750 milliseconds" }, streamOf([]));

    const [start] = out.envelopes;
    assert.ok(start && start.event.type === "model_interaction_started");
    assert.equal(start.turn_id, route.turn_id);
    assert.equal(start.agent_id, route.agent_id);
    assert.equal(start.event.model, "gpt-5.1");
  });
});
