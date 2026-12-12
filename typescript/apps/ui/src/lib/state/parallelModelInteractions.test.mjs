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

const live = (frames) => frames.slice(0, frames.findIndex((item) => item.event === "model_interaction_ended"));
const byId = (graph, id) => graph.nodes.find((node) => node.id === id);
const edgeBetween = (graph, source, target) =>
  graph.edges.find((edge) => edge.source === source && edge.target === target);

describe("parallel model interactions", () => {
  /* Kept "Thinking…" until the call ended, the open thought took the card's height and squeezed the
     streaming reply to nothing, leaving a rule above an empty slot. */
  it("ends a call's thought when its reply starts, so the reply has room", () => {
    const thinking = [
      frame("turn_started", { user_message: "go" }),
      frame("model_interaction_started", { model: "claude", model_interaction_id: "c" }),
      frame("thought_summary", { model_interaction_id: "c", delta: { delta: "No verified results." } })
    ];
    assert.equal(byId(buildAgentGraph(thinking), "mi:c").data.thought.streaming, true);
    const replying = [...thinking, frame("reply_delta", { model_interaction_id: "c", text: "Nothing verified." })];
    const card = byId(buildAgentGraph(replying), "mi:c").data;
    assert.equal(card.state, "running");
    assert.equal(card.thought.streaming, false, "the thought is done once the reply starts");
    assert.equal(card.detail, "Nothing verified.");
    const replyOnly = [thinking[0], thinking[1], replying.at(-1)];
    assert.equal(card.nodeHeight, byId(buildAgentGraph(replyOnly), "mi:c").data.nodeHeight, "sized for the reply");
    const again = [...replying, frame("thought_summary", { model_interaction_id: "c", delta: { delta: " More." } })];
    assert.equal(byId(buildAgentGraph(again), "mi:c").data.thought.streaming, true, "thinking again reopens it");
  });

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

    /* Running calls each keep a card; once they finish they fold into one (asserted at the end). */
    const graph = buildAgentGraph(live(frames));
    const done = buildAgentGraph(frames);

    assert.ok(byId(graph, "mi:mi-a"), "first model interaction card exists");
    assert.ok(byId(graph, "mi:mi-b"), "second same-model interaction card exists");
    assert.ok(byId(graph, "mi:mi-c"), "third model interaction card exists");
    assert.equal(byId(graph, "mi:mi-a").data.title, "gpt-5.4-mini");
    assert.equal(byId(graph, "mi:mi-b").data.title, "gpt-5.4-mini");
    assert.equal(byId(graph, "mi:mi-c").data.title, "claude-sonnet-4-6");
    assert.equal(byId(graph, "mi:mi-a").data.subtitle, "mi-a", "same-model calls are tagged by interaction id, as in Logs");
    assert.equal(byId(graph, "mi:mi-b").data.subtitle, "mi-b");
    assert.equal(byId(graph, "mi:mi-b").ariaLabel?.split(",")[0], "gpt-5.4-mini · mi-b", "said aloud too, or both read as one model");
    assert.equal(byId(graph, "mi:mi-c").data.subtitle, undefined);
    assert.equal(
      byId(graph, "mi:mi-a").data.nodeWidth,
      byId(graph, "mi:mi-c").data.nodeWidth,
      "peer model cards in the same swimlane column share a uniform width"
    );

    assert.equal(byId(graph, "mi-reasoning:mi-a"), undefined, "thought summary attaches to model card instead of a separate node");
    assert.equal(byId(graph, "mi-reasoning:mi-b"), undefined);
    assert.equal(byId(graph, "mi-reasoning:mi-c"), undefined);
    assert.equal(
      byId(graph, "mi:mi-a")?.data.thought?.text,
      "Checking flight prices. Found 3 flights."
    );
    assert.equal(
      byId(graph, "mi:mi-b")?.data.thought?.text,
      "Checking hotel rates. "
    );
    assert.equal(byId(graph, "mi:mi-c")?.data.thought, undefined);

    assert.ok(edgeBetween(graph, "input", "agent-runtime"), "input connects to agent runtime");
    assert.equal(edgeBetween(graph, "input", "mi:mi-a"), undefined, "input does not connect directly to model card");
    assert.ok(edgeBetween(done, "mi-summary", "output"), "the folded calls lead to the output");
    assert.equal(edgeBetween(done, "mi:mi-a", "output"), undefined);
    assert.equal(byId(done, "mi:mi-a"), undefined, "finished calls fold, filter or not");
    assert.equal(byId(done, "mi-summary").data.title, "Model calls");
    assert.equal(edgeBetween(graph, "mi:mi-a", "mi:mi-b"), undefined, "no sequential edge between concurrent model cards");
    assert.equal(edgeBetween(graph, "mi:mi-b", "mi:mi-c"), undefined, "no sequential edge between concurrent model cards");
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

    const graph = buildAgentGraph(live(frames));

    assert.ok(edgeBetween(graph, "mi:mi-1", "tool:t-from-1"), "requested tool links from its requesting model");
    assert.equal(edgeBetween(graph, "mi:mi-2", "tool:t-from-1"), undefined, "other concurrent model does not link to tool");
    assert.equal(edgeBetween(graph, "mi:mi-1", "tool:t-direct"), undefined, "direct runner.run_tool has no edge from mi-1");
    assert.equal(edgeBetween(graph, "mi:mi-2", "tool:t-direct"), undefined, "direct runner.run_tool has no edge from mi-2");
  });

  it("lays out parallel model interactions as horizontal swimlanes with inline thoughts and direct model-to-tool edges", () => {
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

    const graph = buildAgentGraph(live(frames));
    const pre = byId(graph, "tool:t-pre");
    const mi1 = byId(graph, "mi:mi-1");
    const t1 = byId(graph, "tool:t-1");
    const mi2 = byId(graph, "mi:mi-2");

    assert.equal(byId(graph, "mi-reasoning:mi-1"), undefined, "no separate thought card breaks the swimlane");
    assert.equal(mi1.data.thought?.text, "Thinking 1");
    assert.equal(mi2.data.thought?.text, "Thinking 2");

    /* Down is time: the code ran it before either model call, so its row comes first, and it is
       never beside a model as if one had asked for it. */
    assert.ok(pre.position.y < mi1.position.y, "a tool the code ran first sits in its own row above the model rows");
    assert.equal(mi1.position.x, byId(graph, "mi:mi-2").position.x, "the model cards share column one");
    assert.equal(mi1.position.y, t1.position.y, "swimlane 1 places requested tool directly beside its model");
    assert.ok(mi1.position.x < t1.position.x, "swimlane 1 flows left-to-right");
    assert.ok(mi2.position.y > mi1.position.y, "second parallel model gets its own swimlane below the first");

    const directToolEdge = edgeBetween(graph, "mi:mi-1", "tool:t-1");
    assert.equal(directToolEdge?.sourceHandle, "source-right", "model connects straight right-to-left into its tool");
    assert.equal(directToolEdge?.targetHandle, "target-left");
  });

  /* Down is time, across is cause: every model card starts a row and what it asked for follows
     to its right, so the first column only ever holds models. */
  it("starts a row at every model card, its requested tools to its right, wrapping under itself across the width", () => {
    const frames = [
      frame("message_accepted", { handler: "ask", payload: { text: "go" }, disposition: "opened" }),
      frame("turn_started", { user_message: "go" }),
      frame("model_interaction_started", { model: "jev", model_interaction_id: "a" })
    ];
    for (let i = 0; i < 5; i += 1) {
      frames.push(
        frame("tool_requested", { tool_id: `ta-${i}`, tool_name: "lookup", tool_input: { i }, model_interaction_id: "a" }),
        frame("tool_start", { tool_id: `ta-${i}`, tool_name: "lookup", tool_input: { i } })
      );
    }
    frames.push(
      frame("model_interaction_started", { model: "claude", model_interaction_id: "b" }),
      frame("tool_requested", { tool_id: "tb", tool_name: "fetch", tool_input: {}, model_interaction_id: "b" }),
      frame("tool_start", { tool_id: "tb", tool_name: "fetch", tool_input: {} })
    );
    const graph = buildAgentGraph(frames, { focus: false });
    const a = byId(graph, "mi:a");
    const b = byId(graph, "mi:b");
    const ownTools = graph.nodes.filter((node) => node.id.startsWith("tool:ta-"));
    assert.equal(a.position.x, b.position.x, "both models lead their rows in column one");
    assert.ok(b.position.y > Math.max(...ownTools.map((node) => node.position.y)), "the next model starts below every tool the first asked for");
    const firstRow = ownTools.filter((node) => node.position.y === a.position.y);
    assert.ok(firstRow.length > 0 && firstRow.every((node) => node.position.x > a.position.x), "the first tools sit to the model's right");
    assert.ok(
      ownTools.some((node) => node.position.y > a.position.y && node.position.x === a.position.x),
      "the rest wrap across the full width, column one included, so a busy model is not twice as tall"
    );
    assert.equal(byId(graph, "tool:tb").position.y, b.position.y, "a tool sits on its model's row");
  });

  /* A row says "this model asked for it", so only the stream may say so: a requested call with no
     model_interaction_id is nobody's guess among several models. */
  it("never puts a tool the stream does not attribute on a model's row", () => {
    const frames = [
      frame("message_accepted", { handler: "ask", payload: { text: "go" }, disposition: "opened" }),
      frame("turn_started", { user_message: "go" }),
      frame("model_interaction_started", { model: "jev", model_interaction_id: "a" }),
      frame("model_interaction_started", { model: "claude", model_interaction_id: "b" }),
      /* Thinking, so each keeps its own card rather than folding as a bare running peer. */
      frame("thought_summary", { model_interaction_id: "a", delta: { delta: "Checking." } }),
      frame("thought_summary", { model_interaction_id: "b", delta: { delta: "Comparing." } }),
      frame("tool_requested", { tool_id: "anon", tool_name: "lookup", tool_input: {} }),
      frame("tool_start", { tool_id: "anon", tool_name: "lookup", tool_input: {} })
    ];
    const graph = buildAgentGraph(frames, { focus: false });
    const anon = byId(graph, "tool:anon");
    for (const model of ["mi:a", "mi:b"]) {
      assert.notEqual(anon.position.y, byId(graph, model).position.y, `not drawn as ${model}'s step`);
    }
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
    /* One model across every call titles the card; a count title and a "×2" pill said it twice. */
    assert.equal(byId(focused, "mi-summary").data.title, "gpt-5.4-mini");
    assert.deepEqual(byId(focused, "mi-summary").data.legend.map((entry) => entry.name), ["gpt-5.4-mini"]);
    assert.deepEqual(
      byId(focused, "mi-summary").data.runs.map((run) => run.ids),
      [["mi-1"], ["mi-2"]],
      "two calls of one run draw a segment each, side by side"
    );
    assert.equal(byId(focused, "mi-summary").data.subtitle, undefined);
    assert.equal(byId(focused, "mi:mi-1"), undefined);
    assert.equal(byId(focused, "mi:mi-2"), undefined);
    assert.ok(byId(focused, "mi:mi-3"), "running model call stays expanded");

    /* The filter hides finished tool calls; finished model calls fold either way. A card each made
       a long pipeline taller than the smallest zoom can show. */
    const full = buildAgentGraph(frames, { focus: false });
    assert.ok(byId(full, "mi-summary"), "finished model calls fold with the filter off too");
    assert.equal(byId(full, "mi:mi-1"), undefined);
    assert.equal(byId(full, "mi:mi-2"), undefined);
    assert.ok(byId(full, "mi:mi-3"), "running model call stays expanded");
  });

  /* A pipeline keeping two calls going, with tools its code runs on its own, used to draw a card
     per call. Running peers fold into one expandable card like Subagent activity. */
  it("keeps a long pipeline to one folded card, folds running peers together, and links no code-run tool to a model", () => {
    const frames = [
      frame("message_accepted", { handler: "generate_topics", payload: {}, disposition: "opened" }),
      frame("turn_started", { user_message: "go" }),
      frame("tool_start", { tool_id: "t-ctx", tool_name: "get_skill_context", tool_input: {} }),
      frame("tool_end", { tool_id: "t-ctx", tool_name: "get_skill_context", tool_output: {} })
    ];
    const calls = 40;
    const start = (n) => frame("model_interaction_started", { model: "jev-latest", model_interaction_id: `p-${n}` });
    const end = (n) => frame("model_interaction_ended", { model: "jev-latest", model_interaction_id: `p-${n}`, usage: { input_tokens: 10, output_tokens: 1 } });
    frames.push(start(1), start(2));
    for (let n = 1; n <= calls - 2; n += 1) frames.push(end(n), start(n + 2));
    frames.push(frame("tool_start", { tool_id: "t-pr", tool_name: "get_pull_request", tool_input: {} }));

    const graph = buildAgentGraph(frames, { focus: false });
    assert.equal(graph.nodes.filter((node) => node.id.startsWith("mi:")).length, 0, "running peers fold; no per-call cards");
    assert.equal(byId(graph, "mi-summary").data.title, "jev-latest");
    assert.equal(byId(graph, "mi-summary").data.runs.flatMap((run) => run.ids).length, 38);
    const parallel = byId(graph, "mi-parallel");
    assert.equal(parallel.data.title, "jev-latest");
    assert.deepEqual(
      parallel.data.runs.map((run) => run.ids),
      [["p-39"], ["p-40"]],
      "the two running together are tagged by id among themselves, not as #39/#40 of one chained group"
    );
    /* Code-run tools must not pretend to be a model step once peers fold. */
    for (const edge of graph.edges) {
      const ends = [edge.source, edge.target];
      const touchesModel = ends.some(
        (id) => id.startsWith("mi:") || id === "mi-summary" || id === "mi-parallel"
      );
      const touchesCodeTool = ends.some((id) => id === "tool:t-ctx" || id === "tool:t-pr");
      assert.ok(!(touchesModel && touchesCodeTool), `no model edge to a tool the code ran: ${edge.source} -> ${edge.target}`);
    }
  });

  /* An approval evaluation hangs under the gated call's card; the model row below used to start
     right under that card, so the evaluation sat on top of the next model. */
  it("leaves room under a row for the approval evaluation hanging from it", () => {
    const graph = buildAgentGraph(
      [
        frame("turn_started", { user_message: "go" }),
        frame("model_interaction_started", { model: "gpt", model_interaction_id: "a" }),
        frame("model_interaction_started", { model: "claude", model_interaction_id: "b" }),
        frame("thought_summary", { model_interaction_id: "a", delta: { delta: "Charging." } }),
        frame("thought_summary", { model_interaction_id: "b", delta: { delta: "Waiting." } }),
        frame("tool_requested", { tool_id: "judge", tool_name: "charge_card", tool_input: {}, model_interaction_id: "a" }),
        frame("tool_approval_requested", { tool_id: "judge", tool_name: "charge_card", tool_input: {}, model_interaction_id: "a" }),
        frame("auto_approval_evaluation_started", { tool_id: "judge", tool_name: "charge_card", evaluation_id: "eval", evaluator: "jev_evaluator" })
      ],
      { focus: true }
    );
    const evaluation = graph.nodes.find((node) => node.id.startsWith("approval:"));
    const below = byId(graph, "mi:b");
    assert.ok(evaluation, "the evaluation draws");
    assert.ok(
      below.position.y >= evaluation.position.y + evaluation.height,
      `the next model row starts under the evaluation (${below.position.y} < ${evaluation.position.y + evaluation.height})`
    );
  });

  /* One busy call used to keep every idle peer beside it on a card of its own. */
  it("folds the idle running calls even while another running call drives tools", () => {
    const start = (id, model) => frame("model_interaction_started", { model, model_interaction_id: id });
    const graph = buildAgentGraph(
      [
        frame("turn_started", { user_message: "go" }),
        start("busy", "claude-sonnet-5-5"),
        frame("tool_requested", { tool_id: "t1", tool_name: "deploy", tool_input: {}, model_interaction_id: "busy" }),
        start("j1", "jev-latest"),
        start("j2", "jev-latest"),
        start("j3", "jev-latest")
      ],
      { focus: true }
    );
    assert.ok(byId(graph, "mi:busy"), "the call driving a tool keeps its card");
    assert.deepEqual(byId(graph, "mi-parallel").data.runs.flatMap((run) => run.ids), ["j1", "j2", "j3"]);
    assert.equal(graph.nodes.filter((node) => /^mi:j\d$/.test(node.id)).length, 0);
  });

  /* Wrapped in arrival order, the folded models sat third beside two tools the code ran first and
     had no edge to, and every step they led to dropped to the row below. */
  it("starts the model fold on its own row below tools the code ran before any model", () => {
    const frames = [
      frame("message_accepted", { handler: "generate_topics", payload: {}, disposition: "opened" }),
      frame("turn_started", { user_message: "go" }),
      frame("tool_start", { tool_id: "t-ctx", tool_name: "get_skill_context", tool_input: {} }),
      frame("tool_end", { tool_id: "t-ctx", tool_name: "get_skill_context", tool_output: {} }),
      frame("tool_start", { tool_id: "t-repos", tool_name: "list_public_repositories", tool_input: {} }),
      frame("tool_end", { tool_id: "t-repos", tool_name: "list_public_repositories", tool_output: {} })
    ];
    for (let n = 1; n <= 3; n += 1) {
      frames.push(
        frame("model_interaction_started", { model: "jev-latest", model_interaction_id: `m-${n}` }),
        frame("model_interaction_ended", { model: "jev-latest", model_interaction_id: `m-${n}`, usage: { input_tokens: 10, output_tokens: 1 } })
      );
    }
    frames.push(frame("tool_start", { tool_id: "t-pr", tool_name: "list_candidate_prs", tool_input: {} }));

    const graph = buildAgentGraph(frames, { focus: false });
    const ctx = byId(graph, "tool:t-ctx");
    const summary = byId(graph, "mi-summary");
    assert.ok(byId(graph, "tool:t-repos").position.y === ctx.position.y, "the pre-model tools share a row");
    assert.ok(summary.position.y > ctx.position.y, "the model fold drops to the next row");
    assert.equal(summary.position.x, ctx.position.x, "and leads it");

    /* The code's next step drops past the model fold's row. Bent midway, it crossed that row
       between its cards and read as a link through the model fold. */
    const repos = byId(graph, "tool:t-repos");
    const pr = byId(graph, "tool:t-pr");
    const link = edgeBetween(graph, "tool:t-repos", "tool:t-pr");
    assert.ok(link, "the code's steps are linked in order");
    /* Where xyflow draws it: between the 20px stubs at each end (AgentStateFlow's test pins that). */
    const from = repos.position.y + repos.data.nodeHeight;
    const bendY = from + 20 + link.data.pathOptions.stepPosition * (pr.position.y - from - 40);
    assert.ok(bendY > summary.position.y + summary.data.nodeHeight, "the bend clears the model fold's row");
    assert.ok(Math.abs(bendY - (pr.position.y - 45 / 2)) < 1, "and turns in the middle of the gap above its target");
  });

  /* Drilling into the folded calls, like drilling into a subagent: each level draws its runs,
     batches or calls in order, with a trail back. */
  it("draws a drilled-in fold level by level, with a crumb for each step", () => {
    const frames = [
      frame("message_accepted", { handler: "route", payload: {}, disposition: "opened" }),
      frame("turn_started", { user_message: "go" })
    ];
    let n = 0;
    const batch = (model, size) => {
      const ids = Array.from({ length: size }, () => `m-${(n += 1)}`);
      for (const id of ids) frames.push(frame("model_interaction_started", { model, model_interaction_id: id }));
      for (const id of ids)
        frames.push(frame("model_interaction_ended", { model, model_interaction_id: id, usage: { input_tokens: 10, output_tokens: 1 } }));
    };
    batch("jev", 3);
    batch("claude", 1);
    batch("jev", 2);
    batch("jev", 2);

    const whole = buildAgentGraph(frames, { focus: false });
    assert.deepEqual(byId(whole, "mi-summary").data.drillPath, ["mi-summary"]);
    assert.equal(whole.foldTrail, undefined);

    const fold = buildAgentGraph(frames, { focus: false, foldPath: ["mi-summary"] });
    const cards = fold.nodes.filter((node) => node.id.startsWith("group:") || node.id.startsWith("mi:"));
    assert.deepEqual(
      cards.map((node) => node.data.title + (node.data.subtitle ? ` (${node.data.subtitle})` : "")),
      ["jev", "claude", "jev (2 batches)"],
      "one card per run, in the order they ran"
    );
    assert.equal(cards[0].data.runs.length, 3, "a parallel run shows its calls side by side instead of a tag");
    assert.equal(byId(fold, "input"), undefined, "a drilled-in level draws only what it holds");
    assert.equal(byId(fold, "mi-summary"), undefined);
    assert.deepEqual(fold.foldTrail.map((crumb) => crumb.label), ["Model calls"]);
    assert.ok(edgeBetween(fold, cards[0].id, cards[1].id), "the runs are linked in order");

    const run = buildAgentGraph(frames, { focus: false, foldPath: cards[2].data.drillPath });
    assert.deepEqual(run.foldTrail.map((crumb) => crumb.label), ["Model calls", "jev ×4 · 2 batches"]);
    const batches = run.nodes.filter((node) => node.id.startsWith("group:"));
    assert.deepEqual(batches.map((node) => node.data.title), ["Batch 1", "Batch 2"]);
    /* A batch's strip is its calls side by side, which says "parallel" without a tag. */
    assert.deepEqual(batches[1].data.runs.map((row) => row.ids), [["m-7"], ["m-8"]]);
    assert.equal(batches[1].data.subtitle, undefined);

    const calls = buildAgentGraph(frames, { focus: false, foldPath: batches[1].data.drillPath });
    assert.deepEqual(
      calls.nodes.filter((node) => node.id.startsWith("mi:")).map((node) => node.id),
      ["mi:m-7", "mi:m-8"],
      "a batch draws its calls as their own cards"
    );

    const stale = buildAgentGraph(frames, { focus: false, foldPath: ["mi-summary", "run:gone"] });
    assert.ok(byId(stale, "mi-summary"), "a path that no longer resolves draws the agent whole");
    assert.equal(stale.foldTrail, undefined);
  });

  /* Open parallel tools fold like bare running models: one expandable card, tagged by tool_id
     when names collide. The live thinking model sits beside that card instead of under a tool pile. */
  it("folds open parallel tools into one card beside the live model", () => {
    const frames = [
      frame("message_accepted", { handler: "generate_topics", payload: {}, disposition: "opened" }),
      frame("turn_started", { user_message: "go" })
    ];
    for (let n = 1; n <= 3; n += 1) {
      frames.push(
        frame("model_interaction_started", { model: "jev-latest", model_interaction_id: `done-${n}` }),
        frame("model_interaction_ended", {
          model: "jev-latest",
          model_interaction_id: `done-${n}`,
          usage: { input_tokens: 10, output_tokens: 1 }
        })
      );
    }
    frames.push(
      frame("model_interaction_started", { model: "claude-sonnet-5-5", model_interaction_id: "live" }),
      frame("thought_summary", { model_interaction_id: "live", delta: { delta: "Checking sources." } })
    );
    for (let i = 0; i < 6; i += 1) {
      frames.push(
        frame("tool_requested", {
          tool_id: `t-${i}`,
          tool_name: i % 2 === 0 ? "get_file_contents" : "search_code",
          tool_input: { i },
          model_interaction_id: "live"
        })
      );
    }
    const graph = buildAgentGraph(frames, { focus: false });
    assert.ok(byId(graph, "mi-summary"), "finished models fold");
    assert.ok(byId(graph, "mi:live"), "thinking model stays expanded");
    assert.equal(graph.nodes.filter((node) => node.id.startsWith("tool:")).length, 0, "open tools fold");
    const tools = byId(graph, "tool-parallel");
    assert.equal(tools.data.title, "Tool calls");
    assert.deepEqual(
      tools.data.legend.map((entry) => [entry.name, entry.count]),
      [["get_file_contents", 3], ["search_code", 3]],
      "every tool name is listed with its count, never a +N"
    );
    assert.equal(tools.data.runs.flatMap((run) => run.ids).length, 6);
    assert.ok(edgeBetween(graph, "mi:live", "tool-parallel"), "model links to the folded tools");
    assert.ok(
      byId(graph, "mi:live").position.y <= tools.position.y + 1,
      "thinking model is not parked under the tool fan-out"
    );
    assert.ok(
      Math.abs(byId(graph, "mi:live").position.y - tools.position.y) < 40,
      "live model and folded tools share a swimlane row"
    );

    /* The reader's name filter: a hidden model's own card leaves with its edges, and folded cards
       keep its calls as marked rows so the order around them still reads. */
    const filtered = buildAgentGraph(frames, { focus: false, hiddenNames: new Set(["claude-sonnet-5-5", "jev-latest"]) });
    assert.equal(byId(filtered, "mi:live"), undefined, "the hidden model's own card leaves");
    assert.ok(
      filtered.edges.every((edge) => edge.source !== "mi:live" && edge.target !== "mi:live"),
      "and no edge points at it"
    );
    assert.deepEqual(byId(filtered, "mi-summary").data.runs.map((run) => run.hidden), [true, true, true], "each hidden call keeps its place");
    assert.deepEqual(
      filtered.callNames.filter((entry) => entry.kind === "model").map((entry) => [entry.name, entry.count]),
      [["claude-sonnet-5-5", 1], ["jev-latest", 3]],
      "the filter menu still offers every name, hidden or not, alphabetically to find one"
    );
  });

  /* Filter-off used to put every settled tool on one swimlane row once models folded to
     mi-summary, so a long capture fitView'd into an unreadable hairline; then a card per call made
     it 22,000px tall. Twelve calls of one tool are one run card now, each a drill away. */
  it("draws twelve settled calls of one tool as one run card once every model call has folded", () => {
    const frames = [
      frame("message_accepted", { handler: "generate_topics", payload: {}, disposition: "opened" }),
      frame("turn_started", { user_message: "go" })
    ];
    for (let n = 1; n <= 4; n += 1) {
      frames.push(
        frame("model_interaction_started", { model: "jev-latest", model_interaction_id: `m-${n}` }),
        frame("model_interaction_ended", {
          model: "jev-latest",
          model_interaction_id: `m-${n}`,
          usage: { input_tokens: 10, output_tokens: 1 }
        })
      );
    }
    for (let i = 0; i < 12; i += 1) {
      frames.push(
        frame("tool_start", { tool_id: `t-${i}`, tool_name: "get_pull_request", tool_input: { i } }),
        frame("tool_end", { tool_id: `t-${i}`, tool_name: "get_pull_request", tool_output: { i } })
      );
    }
    const graph = buildAgentGraph(frames, { focus: false });
    assert.ok(byId(graph, "mi-summary"), "finished calls fold");
    assert.equal(graph.nodes.filter((node) => node.id.startsWith("mi:")).length, 0, "no expanded model cards");
    assert.equal(graph.nodes.filter((node) => node.id.startsWith("tool:")).length, 0, "no card per call");
    const runs = graph.nodes.filter((node) => node.id.startsWith("group:"));
    assert.equal(runs.length, 1);
    assert.equal(runs[0].data.title, "get_pull_request");
    assert.equal(runs[0].data.runs.flatMap((row) => row.ids).length, 12);
    assert.equal(byId(graph, "mi-summary").position.x, runs[0].position.x, "the agent's own calls keep a row of their own, not the model's");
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

    const compactDefault = buildAgentTreeGraph([parent, doneChild, liveChild], {
      focus: true,
      compactSubagents: true
    });
    assert.equal(byId(compactDefault, "wf-done::mi:mi-sub-done"), undefined, "compactSubagents keeps settled child as a compact card");
    assert.ok(byId(compactDefault, "wf-live::mi:mi-sub-live"), "compactSubagents auto-expands active direct child inline");

    /* Compact mode ignored the filter: off, finished subagents still stayed shut. */
    const compactUnfiltered = buildAgentTreeGraph([parent, doneChild, liveChild], {
      focus: false,
      compactSubagents: true
    });
    assert.ok(byId(compactUnfiltered, "wf-done::mi:mi-sub-done"), "filter off opens a settled child in compact mode too");
    assert.ok(byId(compactUnfiltered, "wf-live::mi:mi-sub-live"));

    const toggled = buildAgentTreeGraph([parent, doneChild, liveChild], {
      focus: false,
      compactSubagents: true,
      expandedSubagents: new Map([
        ["wf-done", true],
        ["wf-live", false]
      ])
    });
    assert.ok(byId(toggled, "wf-done::mi:mi-sub-done"), "expandedSubagents override expands a settled child inline");
    assert.equal(byId(toggled, "wf-live::mi:mi-sub-live"), undefined, "expandedSubagents override collapses a live child");

    const scoped = buildAgentTreeGraph([parent, doneChild, liveChild], {
      focus: false,
      compactSubagents: true,
      scopeWorkflowId: "wf-done"
    });
    assert.equal(byId(scoped, "agent-runtime"), undefined, "drilled-in scope omits parent runtime");
    const scopedRuntime = byId(scoped, "wf-done::agent-runtime");
    const scopedInput = byId(scoped, "wf-done::input");
    const scopedOutput = byId(scoped, "wf-done::output");
    assert.ok(scopedRuntime, "drilled-in subagent renders as top-level stage");
    assert.ok(byId(scoped, "wf-done::mi:mi-sub-done"), "drilled-in subagent expands its own model calls");
    assert.ok(
      scopedInput && scopedInput.position.x < scopedRuntime.position.x,
      "drilled-in subagent places Input externally to the left of its runtime boundary"
    );
    assert.ok(
      scopedOutput && scopedOutput.position.x > scopedRuntime.position.x + scopedRuntime.data.boundaryWidth,
      "drilled-in subagent places Output externally to the right of its runtime boundary"
    );
  });
});
