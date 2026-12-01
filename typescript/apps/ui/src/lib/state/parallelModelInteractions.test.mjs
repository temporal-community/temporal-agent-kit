import assert from "node:assert/strict";
import { describe, it } from "vitest";

import { buildAgentGraph, buildAgentTreeGraph } from "./flowProjection.ts";
import { latestLogRowForNode } from "./nodeLogRows.ts";
import { buildReplayLog } from "./replayLog.ts";
import { buildStepTimeline } from "./stepTimeline.ts";
import { foldTurnThought } from "./thoughtSummary.ts";
import { buildTranscript } from "./transcript.ts";

let ts = 1_700_000_000;
function frame(event, data = {}) {
  ts += 0.25;
  return {
    event,
    data: {
      type: event,
      agent_id: "parallel-agent",
      turn_id: "turn-1",
      turn_number: 1,
      message_id: "msg-1",
      timestamp: ts,
      ...data
    }
  };
}

const byId = (graph, id) => graph.nodes.find((node) => node.id === id);
const edgeBetween = (graph, source, target) =>
  graph.edges.find((edge) => edge.source === source && edge.target === target);

describe("parallel model interactions", () => {
  it("renders concurrent model_interaction_id calls as separate cards with routed thoughts and no inter-model edge", () => {
    const frames = [
      frame("message_accepted", { handler: "ask", payload: { text: "Compare options" }, disposition: "opened" }),
      frame("turn_started", { user_message: "Compare options" }),
      frame("model_interaction_started", { model: "gpt-5.4-mini", model_interaction_id: "mi-a" }),
      frame("model_interaction_started", { model: "gpt-5.4-mini", model_interaction_id: "mi-b" }),
      frame("model_interaction_started", { model: "claude-sonnet-4-6", model_interaction_id: "mi-c" }),
      frame("thought_summary", { model_interaction_id: "mi-a", delta: { delta: "Checking flight prices. " } }),
      frame("thought_summary", { model_interaction_id: "mi-b", delta: { delta: "Checking hotel rates. " } }),
      frame("thought_summary", { model_interaction_id: "mi-a", delta: { delta: "Found 3 flights." } }),
      frame("model_interaction_ended", {
        model: "gpt-5.4-mini",
        model_interaction_id: "mi-a",
        usage: { input_tokens: 120, output_tokens: 40 }
      }),
      frame("model_interaction_ended", {
        model: "gpt-5.4-mini",
        model_interaction_id: "mi-b",
        usage: { input_tokens: 130, output_tokens: 55 }
      }),
      frame("model_interaction_ended", {
        model: "claude-sonnet-4-6",
        model_interaction_id: "mi-c",
        usage: { input_tokens: 150, output_tokens: 60 }
      }),
      frame("message_handler_end", { output: { text: "Done comparing." } }),
      frame("turn_end")
    ];

    const graph = buildAgentGraph(frames);

    assert.ok(byId(graph, "mi:mi-a"), "first model interaction card exists");
    assert.ok(byId(graph, "mi:mi-b"), "second same-model interaction card exists");
    assert.ok(byId(graph, "mi:mi-c"), "third model interaction card exists");
    assert.equal(byId(graph, "mi:mi-a").data.subtitle, "gpt-5.4-mini · mi-a");
    assert.equal(byId(graph, "mi:mi-b").data.subtitle, "gpt-5.4-mini · mi-b");
    assert.equal(byId(graph, "mi:mi-c").data.subtitle, "claude-sonnet-4-6");

    assert.equal(
      byId(graph, "mi-reasoning:mi-a")?.data.detail,
      "Checking flight prices. Found 3 flights."
    );
    assert.equal(
      byId(graph, "mi-reasoning:mi-b")?.data.detail,
      "Checking hotel rates. "
    );
    assert.equal(byId(graph, "mi-reasoning:mi-c"), undefined);

    assert.ok(edgeBetween(graph, "input", "agent-runtime"), "input connects to agent runtime");
    assert.equal(edgeBetween(graph, "input", "mi:mi-a"), undefined, "input does not connect directly to model card");
    assert.ok(edgeBetween(graph, "agent-runtime", "output"), "multi-source terminal fan-in connects via agent-runtime");
    assert.equal(edgeBetween(graph, "mi:mi-a", "output"), undefined);
    assert.equal(edgeBetween(graph, "mi:mi-a", "mi:mi-b"), undefined, "no sequential edge between concurrent model cards");
    assert.equal(edgeBetween(graph, "mi:mi-b", "mi:mi-c"), undefined, "no sequential edge between concurrent model cards");
    assert.ok(edgeBetween(graph, "mi:mi-a", "mi-reasoning:mi-a"));
    assert.ok(edgeBetween(graph, "mi:mi-b", "mi-reasoning:mi-b"));
  });

  it("links requested tools to their requesting model card and leaves direct runner.run_tool calls unlinked from model cards", () => {
    const frames = [
      frame("message_accepted", { handler: "ask", payload: { text: "Fetch & analyze" }, disposition: "opened" }),
      frame("turn_started", { user_message: "Fetch & analyze" }),
      frame("model_interaction_started", { model: "gpt-5.4-mini", model_interaction_id: "mi-1" }),
      frame("model_interaction_started", { model: "claude-sonnet-4-6", model_interaction_id: "mi-2" }),
      frame("tool_requested", {
        tool_id: "t-from-1",
        tool_name: "search_flights",
        tool_input: { to: "SFO" },
        model_interaction_id: "mi-1"
      }),
      frame("tool_start", { tool_id: "t-from-1", tool_name: "search_flights", tool_input: { to: "SFO" } }),
      frame("tool_start", { tool_id: "t-direct", tool_name: "load_user_profile", tool_input: { id: "u1" } }),
      frame("tool_end", { tool_id: "t-from-1", tool_name: "search_flights", tool_output: { ok: true } }),
      frame("tool_end", { tool_id: "t-direct", tool_name: "load_user_profile", tool_output: { tier: "gold" } }),
      frame("model_interaction_ended", { model: "gpt-5.4-mini", model_interaction_id: "mi-1" }),
      frame("model_interaction_ended", { model: "claude-sonnet-4-6", model_interaction_id: "mi-2" }),
      frame("message_handler_end", { output: { text: "Complete." } }),
      frame("turn_end")
    ];

    const graph = buildAgentGraph(frames);

    assert.ok(edgeBetween(graph, "mi:mi-1", "tool:t-from-1"), "requested tool links from its requesting model");
    assert.equal(edgeBetween(graph, "mi:mi-2", "tool:t-from-1"), undefined, "other concurrent model does not link to tool");
    assert.equal(edgeBetween(graph, "mi:mi-1", "tool:t-direct"), undefined, "direct runner.run_tool has no edge from mi-1");
    assert.equal(edgeBetween(graph, "mi:mi-2", "tool:t-direct"), undefined, "direct runner.run_tool has no edge from mi-2");
  });

  it("routes edges around intervening cards horizontally and vertically instead of crossing behind them", () => {
    const frames = [
      frame("message_accepted", { handler: "ask", payload: { text: "Route cleanly" }, disposition: "opened" }),
      frame("turn_started", { user_message: "Route cleanly" }),
      frame("tool_start", { tool_id: "t-pre", tool_name: "prefetch", tool_input: {} }),
      frame("tool_end", { tool_id: "t-pre", tool_name: "prefetch", tool_output: {} }),
      frame("model_interaction_started", { model: "gpt-5.4-mini", model_interaction_id: "mi-1" }),
      frame("model_interaction_started", { model: "gpt-5.4-mini", model_interaction_id: "mi-2" }),
      frame("thought_summary", { model_interaction_id: "mi-1", delta: { delta: "Thinking 1" } }),
      frame("thought_summary", { model_interaction_id: "mi-2", delta: { delta: "Thinking 2" } }),
      frame("tool_requested", { tool_id: "t-1", tool_name: "search_a", tool_input: {}, model_interaction_id: "mi-1" }),
      frame("tool_start", { tool_id: "t-1", tool_name: "search_a", tool_input: {} }),
      frame("tool_end", { tool_id: "t-1", tool_name: "search_a", tool_output: {} }),
      frame("model_interaction_ended", { model: "gpt-5.4-mini", model_interaction_id: "mi-1" }),
      frame("model_interaction_ended", { model: "gpt-5.4-mini", model_interaction_id: "mi-2" }),
      frame("turn_end")
    ];

    const graph = buildAgentGraph(frames);
    const overEdge = edgeBetween(graph, "tool:t-pre", "mi:mi-2");
    assert.equal(overEdge?.sourceHandle, "source-top", "same-row edge across an intervening card routes over the top");
    assert.equal(overEdge?.targetHandle, "target-top");

    const aroundThoughtEdge = edgeBetween(graph, "mi:mi-1", "tool:t-1");
    assert.equal(aroundThoughtEdge?.sourceHandle, "source-right", "edge from a model with a thought card below routes around the side");
    assert.equal(aroundThoughtEdge?.targetHandle, "target-top");
  });

  it("tolerates reply_delta for a model_interaction_id without a prior model_interaction_started", () => {
    const frames = [
      frame("message_accepted", { handler: "ask", payload: { text: "Stream" }, disposition: "opened" }),
      frame("turn_started", { user_message: "Stream" }),
      frame("reply_delta", { text: "Hello ", model_interaction_id: "mi-orphan" }),
      frame("reply_delta", { text: "world", model_interaction_id: "mi-orphan" }),
      frame("message_handler_end", { output: { text: "Hello world" } }),
      frame("turn_end")
    ];

    const graph = buildAgentGraph(frames);
    assert.ok(byId(graph, "mi:mi-orphan"));
  });

  it("keeps concurrent model spans open in stepTimeline without closing the first as an error", () => {
    const frames = [
      frame("turn_started", { user_message: "Parallel" }),
      frame("model_interaction_started", { model: "gpt-5.4-mini", model_interaction_id: "mi-1" }),
      frame("model_interaction_started", { model: "claude-sonnet-4-6", model_interaction_id: "mi-2" }),
      frame("model_interaction_ended", { model: "gpt-5.4-mini", model_interaction_id: "mi-1" }),
      frame("model_interaction_ended", { model: "claude-sonnet-4-6", model_interaction_id: "mi-2" }),
      frame("turn_end")
    ];

    const entries = frames.map((item) => ({
      frame: item,
      role: "parent",
      workflowId: "wf-1",
      label: "run"
    }));
    const timeline = buildStepTimeline(entries);
    const modelSpans = timeline.turns[0].spans.filter((span) => span.kind === "model");

    assert.equal(modelSpans.length, 2);
    assert.ok(modelSpans.every((span) => span.tone === "done"), "neither overlapping model span closes as error");
  });

  it("keeps interleaved reply_delta tokens separated by model_interaction_id in transcript and resolves log rows per card", () => {
    const frames = [
      frame("message_accepted", { handler: "ask", payload: { text: "Go" }, disposition: "opened" }),
      frame("turn_started", { user_message: "Go" }),
      frame("model_interaction_started", { model: "gpt-5.4-mini", model_interaction_id: "mi-1" }),
      frame("model_interaction_started", { model: "claude-sonnet-4-6", model_interaction_id: "mi-2" }),
      frame("thought_summary", { model_interaction_id: "mi-1", delta: { delta: "First " } }),
      frame("thought_summary", { model_interaction_id: "mi-2", delta: { delta: "Second " } }),
      frame("thought_summary", { model_interaction_id: "mi-1", delta: { delta: "thought." } }),
      frame("reply_delta", { text: "Alpha ", model_interaction_id: "mi-1" }),
      frame("reply_delta", { text: "Beta ", model_interaction_id: "mi-2" }),
      frame("reply_delta", { text: "one.", model_interaction_id: "mi-1" }),
      frame("reply_delta", { text: "two.", model_interaction_id: "mi-2" })
    ];

    const streaming = buildTranscript(frames).find((item) => item.kind === "agent");
    assert.equal(streaming?.text, "Alpha one.\n\nBeta two.");

    const entries = frames.map((item) => ({
      frame: item,
      role: "parent",
      workflowId: "wf-1",
      label: "run"
    }));
    const { rows } = buildReplayLog(entries);
    const thought = foldTurnThought(rows);
    assert.equal(thought?.text, "First thought.\n\nSecond ");
    assert.equal(latestLogRowForNode("mi:mi-1", rows)?.modelInteractionId, "mi-1");
    assert.equal(latestLogRowForNode("mi-reasoning:mi-2", rows)?.modelInteractionId, "mi-2");
  });

  it("folds finished parallel model calls into a summary card in focus mode while keeping running calls expanded", () => {
    const frames = [
      frame("message_accepted", { handler: "ask", payload: { text: "Fan out" }, disposition: "opened" }),
      frame("turn_started", { user_message: "Fan out" }),
      frame("model_interaction_started", { model: "gpt-5.4-mini", model_interaction_id: "mi-1" }),
      frame("model_interaction_started", { model: "gpt-5.4-mini", model_interaction_id: "mi-2" }),
      frame("model_interaction_started", { model: "claude-sonnet-4-6", model_interaction_id: "mi-3" }),
      frame("model_interaction_ended", {
        model: "gpt-5.4-mini",
        model_interaction_id: "mi-1",
        usage: { input_tokens: 100, output_tokens: 20 }
      }),
      frame("model_interaction_ended", {
        model: "gpt-5.4-mini",
        model_interaction_id: "mi-2",
        usage: { input_tokens: 200, output_tokens: 30 }
      })
    ];

    const focused = buildAgentGraph(frames, { focus: true });
    assert.ok(byId(focused, "mi-summary"), "finished model calls collapse into mi-summary");
    assert.equal(byId(focused, "mi-summary").data.title, "2 model calls");
    assert.equal(byId(focused, "mi:mi-1"), undefined);
    assert.equal(byId(focused, "mi:mi-2"), undefined);
    assert.ok(byId(focused, "mi:mi-3"), "running model call stays expanded");

    const full = buildAgentGraph(frames, { focus: false });
    assert.equal(byId(full, "mi-summary"), undefined);
    assert.ok(byId(full, "mi:mi-1"));
    assert.ok(byId(full, "mi:mi-2"));
    assert.ok(byId(full, "mi:mi-3"));
  });

  it("collapses finished nested subagents in focus mode while keeping running subagents expanded", () => {
    const parent = {
      workflowId: "wf-parent",
      role: "parent",
      label: "parent",
      frames: [
        frame("turn_started", { user_message: "delegate" }),
        frame("subagent_started", { subagent_id: "s-done", workflow_id: "wf-done", agent_key: "worker" }),
        frame("subagent_started", { subagent_id: "s-live", workflow_id: "wf-live", agent_key: "worker" })
      ]
    };
    const doneChild = {
      workflowId: "wf-done",
      role: "subagent",
      label: "done child",
      parentWorkflowId: "wf-parent",
      subagentId: "s-done",
      agentKey: "worker",
      stopped: true,
      frames: [
        frame("turn_started", { user_message: "work" }),
        frame("model_interaction_started", { model: "gpt-5.4-mini", model_interaction_id: "mi-sub-done" }),
        frame("model_interaction_ended", { model: "gpt-5.4-mini", model_interaction_id: "mi-sub-done" }),
        frame("message_handler_end", { output: { text: "done" } }),
        frame("turn_end")
      ]
    };
    const liveChild = {
      workflowId: "wf-live",
      role: "subagent",
      label: "live child",
      parentWorkflowId: "wf-parent",
      subagentId: "s-live",
      agentKey: "worker",
      stopped: false,
      frames: [
        frame("turn_started", { user_message: "still working" }),
        frame("model_interaction_started", { model: "claude-sonnet-4-6", model_interaction_id: "mi-sub-live" })
      ]
    };

    const focused = buildAgentTreeGraph([parent, doneChild, liveChild], { focus: true });
    assert.ok(byId(focused, "wf-done::agent-runtime"), "finished subagent keeps compact runtime card");
    assert.equal(byId(focused, "wf-done::mi:mi-sub-done"), undefined, "finished subagent internals collapse in focus mode");
    assert.ok(byId(focused, "wf-live::mi:mi-sub-live"), "running subagent stays expanded in focus mode");

    const full = buildAgentTreeGraph([parent, doneChild, liveChild], { focus: false });
    assert.ok(byId(full, "wf-done::mi:mi-sub-done"), "finished subagent expands when focus mode is off");
  });
});
