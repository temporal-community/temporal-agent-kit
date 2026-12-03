// ABOUTME: A model call Temporal retries arrives as one interaction per attempt, linked by retry_key.
// Pins how each view draws one: a failed or timed-out attempt looks failed and shows its error,
// one Temporal will retry says "retrying", a later attempt carries its number, an attempt a later
// one superseded says "retried", and a cancelled call is neutral rather than failed. Events from
// before these fields existed draw exactly as they always have.

import assert from "node:assert/strict";
import { describe, it } from "vitest";

import { buildAgentGraph } from "./flowProjection.ts";
import { failureDetail, outcomeWords } from "./modelAttempt.ts";
import { buildReplayLog } from "./replayLog.ts";
import { traceSteps } from "./replyStatus.ts";
import { buildStepTimeline, stepTimelineBuilder } from "./stepTimeline.ts";

const frame = (event, timestamp, data = {}) => ({
  event,
  data: { type: event, agent_id: "root", turn_number: 1, turn_id: "turn-1", timestamp, ...data }
});
const KEY = "run-1:activity-5";
const started = (timestamp, id, attempt, retry_key = KEY) =>
  frame("model_interaction_started", timestamp, { model_interaction_id: id, model: "gpt", retry_key, attempt });
const ended = (timestamp, id, end = {}) =>
  frame("model_interaction_ended", timestamp, {
    model_interaction_id: id,
    model: "gpt",
    usage: null,
    outcome: "ok",
    error: null,
    will_retry: null,
    response_started: true,
    ...end
  });
const failed = (timestamp, id, end = {}) =>
  ended(timestamp, id, { outcome: "error", error: "ServerError: 503 UNAVAILABLE", will_retry: true, ...end });
const spent = { input_tokens: 100, output_tokens: 20, thought_tokens: 0, cached_tokens: 0, tool_use_tokens: 0, total_tokens: 120 };

/* One call, retried once: attempt 1 fails mid-reply, attempt 2 completes. */
const RETRIED = [
  frame("turn_started", 100),
  started(101, "a1", 1),
  frame("reply_delta", 102, { model_interaction_id: "a1", text: "Partial" }),
  failed(103, "a1"),
  started(105, "a2", 2),
  ended(107, "a2", { usage: spent })
];

describe("the words", () => {
  it("say how an attempt ended, and whether it is being retried", () => {
    const end = (outcome, willRetry = null) => ({ outcome, error: null, willRetry });
    assert.equal(outcomeWords(end("ok")), "");
    assert.equal(outcomeWords(end(null)), "");
    assert.equal(outcomeWords(end("error")), "failed");
    assert.equal(outcomeWords(end("error", true)), "failed, retrying");
    assert.equal(outcomeWords(end("timeout", true)), "timed out, retrying");
    assert.equal(outcomeWords(end("error", true), true), "failed, retried");
    assert.equal(outcomeWords(end("cancelled")), "cancelled");
    assert.equal(failureDetail({ outcome: "error", error: "boom", willRetry: false }), "Failed: boom");
  });
});

describe("the step timeline", () => {
  const modelSpans = (frames) => buildStepTimeline(frames).turns[0].spans.filter((span) => span.kind === "model");

  it("closes a failed attempt in the error tone, with its error and the retry", () => {
    const [first] = modelSpans(RETRIED.slice(0, 4));
    assert.equal(first.tone, "error");
    assert.equal(first.detail, "Failed, retrying: ServerError: 503 UNAVAILABLE");
    assert.equal(first.label, "gpt", "a first attempt needs no number");
  });

  it("numbers the retry and marks the attempt it superseded as retried", () => {
    const [first, second] = modelSpans(RETRIED);
    assert.equal(first.tone, "error");
    assert.equal(first.detail, "Failed, retried: ServerError: 503 UNAVAILABLE");
    assert.equal(second.tone, "done");
    assert.equal(second.label, "gpt · attempt 2");
    assert.equal(second.detail, undefined);
  });

  it("marks a superseded attempt the same folded a frame at a time as all at once", () => {
    const build = stepTimelineBuilder();
    let folded;
    for (let length = 1; length <= RETRIED.length; length += 1) folded = build(RETRIED.slice(0, length));
    assert.deepEqual(folded.turns, buildStepTimeline(RETRIED).turns);
  });

  it("closes an attempt that never ended as retried when the next one starts", () => {
    const [first] = modelSpans([frame("turn_started", 100), started(101, "a1", 1), started(104, "a2", 2)]);
    assert.equal(first.tone, "error");
    assert.equal(first.detail, "Retried before this attempt ended.");
  });

  it("times out in the error tone, and draws a cancelled call neutral", () => {
    const [timedOut] = modelSpans([started(101, "a1", 1), failed(102, "a1", { outcome: "timeout", error: null, will_retry: false })]);
    assert.equal(timedOut.tone, "error");
    assert.equal(timedOut.detail, "Timed out");
    const [cancelled] = modelSpans([started(101, "a1", 1), ended(102, "a1", { outcome: "cancelled" })]);
    assert.notEqual(cancelled.tone, "error");
    assert.equal(cancelled.detail, "Cancelled");
  });

  it("draws an event without the new fields as it always has", () => {
    const [span] = modelSpans([
      frame("model_interaction_started", 101, { model: "gpt" }),
      frame("model_interaction_ended", 102, { model: "gpt", usage: null })
    ]);
    assert.equal(span.tone, "done");
    assert.equal(span.detail, undefined);
    assert.equal(span.label, "gpt");
  });
});

describe("the Logs rows", () => {
  const rows = (frames) => buildReplayLog(frames).rows.filter((row) => row.actor === "model");

  it("label a failed attempt failed, with its error as the body and a marker", () => {
    const row = rows(RETRIED).find((item) => item.event === "model_interaction_ended" && item.tone === "error");
    assert.equal(row.label, "Model failed, retrying");
    assert.equal(row.body, "ServerError: 503 UNAVAILABLE");
    assert.equal(row.detail, "Usage not reported", "a failure mid-reply spent something unknown");
    assert.equal(row.status, "failed");
    assert.equal(row.marker, "error");
  });

  it("number a later attempt", () => {
    const retry = rows(RETRIED).filter((row) => row.event === "model_interaction_started")[1];
    assert.equal(retry.body, "gpt · attempt 2");
    assert.equal(retry.attempt, 2);
    assert.equal(retry.retryKey, KEY);
  });

  it("say a timeout and a cancel in their own words", () => {
    const [timeout] = rows([failed(102, "a1", { outcome: "timeout", will_retry: false })]);
    assert.equal(timeout.label, "Model timed out");
    assert.equal(timeout.tone, "error");
    const [cancelled] = rows([ended(102, "a1", { outcome: "cancelled" })]);
    assert.equal(cancelled.label, "Model cancelled");
    assert.equal(cancelled.tone, "neutral");
    assert.equal(cancelled.marker, undefined);
  });

  it("say a call that never reached the model cost nothing", () => {
    const [row] = rows([failed(102, "a1", { error: null, response_started: false })]);
    assert.equal(row.body, "Failed before the model responded — no cost");
    assert.equal(row.usage?.total, 0, "a known zero, summed into the turn as one");
    assert.equal(row.estimatedCostUsd, 0);
  });
});

describe("the activity trace", () => {
  const modelSteps = (frames) => traceSteps(buildReplayLog(frames).rows).filter((step) => step.kind === "model");

  it("fails an attempt with its error, retrying until the next attempt starts", () => {
    const [first] = modelSteps(RETRIED.slice(0, 4));
    assert.equal(first.state, "failed");
    assert.equal(first.status, "failed, retrying");
    assert.equal(first.note, "ServerError: 503 UNAVAILABLE");
  });

  it("marks the superseded attempt retried, and numbers the one that replaced it", () => {
    const [first, second] = modelSteps(RETRIED);
    assert.equal(first.status, "failed, retried");
    assert.equal(second.state, "done");
    assert.equal(second.status, "attempt 2");
    assert.equal(second.note, "120 tok");
  });

  it("pairs each end with its own start by model_interaction_id", () => {
    const steps = modelSteps([started(101, "a1", 1, "k1"), started(101.5, "b1", 1, "k2"), ended(102, "a1", { usage: spent })]);
    assert.deepEqual(steps.map((step) => step.state), ["done", "running"]);
  });

  it("does not fail an attempt that never ended until a later one supersedes it", () => {
    const [running] = modelSteps([started(101, "a1", 1)]);
    assert.equal(running.state, "running");
    const [superseded] = modelSteps([started(101, "a1", 1), started(104, "a2", 2)]);
    assert.equal(superseded.state, "failed");
    assert.equal(superseded.status, "failed, retried");
  });

  it("settles a cancelled call without failing it", () => {
    const [step] = modelSteps([started(101, "a1", 1), ended(102, "a1", { outcome: "cancelled" })]);
    assert.equal(step.state, "done");
    assert.equal(step.status, "cancelled");
  });

  it("reads an old stream's call as it always has", () => {
    const [step] = modelSteps([
      frame("model_interaction_started", 101, { model: "gpt" }),
      frame("model_interaction_ended", 102, { model: "gpt", usage: spent })
    ]);
    assert.equal(step.state, "done");
    assert.equal(step.status, "");
    assert.equal(step.note, "120 tok");
  });
});

describe("the State flow's model card", () => {
  const model = (frames) => buildAgentGraph(frames).nodes.find((node) => node.id === "model").data;

  it("turns the error tone with the error in its context after a failed attempt", () => {
    const card = model(RETRIED.slice(0, 4));
    assert.equal(card.tone, "error");
    assert.equal(card.state, "failed, retrying");
    const error = card.context.find((section) => section.label === "Error");
    assert.equal(error.text, "ServerError: 503 UNAVAILABLE");
  });

  it("names the attempt while the retry runs, and clears the failure when it completes", () => {
    const running = model(RETRIED.slice(0, 5));
    assert.equal(running.tone, "model");
    assert.equal(running.subtitle, "gpt · attempt 2");
    const settled = model(RETRIED);
    assert.equal(settled.state, "finished");
    assert.notEqual(settled.tone, "error");
    assert.equal(settled.context.find((section) => section.label === "Error"), undefined);
  });

  it("is neutral for a cancelled call", () => {
    const card = model([started(101, "a1", 1), ended(102, "a1", { outcome: "cancelled" })]);
    assert.equal(card.state, "cancelled");
    assert.equal(card.tone, "neutral");
  });
});
