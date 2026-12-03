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
    assert.equal(byId(graph, "mi:mi-a").data.subtitle, "#1", "same-model calls are numbered by start order, as in Logs");
    assert.equal(byId(graph, "mi:mi-b").data.subtitle, "#2");
    assert.equal(byId(graph, "mi:mi-b").ariaLabel?.split(",")[0], "gpt-5.4-mini #2", "said aloud too, or both read as one model");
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
    assert.equal(byId(done, "mi-summary").data.title, "3 model calls");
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

    assert.ok(pre.position.y > mi2.position.y, "a tool the code ran sits in its own row under the model swimlanes");
    assert.equal(mi1.position.y, t1.position.y, "swimlane 1 places requested tool directly beside its model");
    assert.ok(mi1.position.x < t1.position.x, "swimlane 1 flows left-to-right");
    assert.ok(mi2.position.y > mi1.position.y, "second parallel model gets its own swimlane below the first");

    const directToolEdge = edgeBetween(graph, "mi:mi-1", "tool:t-1");
    assert.equal(directToolEdge?.sourceHandle, "source-right", "model connects straight right-to-left into its tool");
    assert.equal(directToolEdge?.targetHandle, "target-left");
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
    /* One comma-joined pill listed each model once, so two calls read as one model. */
    assert.deepEqual(byId(focused, "mi-summary").data.pills, [{ label: "gpt-5.4-mini ×2", tip: "gpt-5.4-mini ×2" }], "a pill per model, counted to add up to the title");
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
     per call numbered #1 to #N. Running peers fold into one expandable card like Subagent activity. */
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
    assert.equal(byId(graph, "mi-summary").data.title, "38 model calls");
    const parallel = byId(graph, "mi-parallel");
    assert.equal(parallel.data.title, "2 model calls");
    assert.equal(parallel.data.parallelExpanded, false, "collapsed by default");
    assert.deepEqual(
      parallel.data.parallelMembers.map((member) => ({ model: member.model, number: member.number })),
      [
        { model: "jev-latest", number: 1 },
        { model: "jev-latest", number: 2 }
      ],
      "the two running together are numbered among themselves, not #39 and #40 of one chained group"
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

  it("opens the parallel-running model list when expandedParallelModels is set", () => {
    const frames = [
      frame("message_accepted", { handler: "ask", payload: { text: "go" }, disposition: "opened" }),
      frame("turn_started", { user_message: "go" }),
      frame("model_interaction_started", { model: "jev-latest", model_interaction_id: "a" }),
      frame("model_interaction_started", { model: "jev-latest", model_interaction_id: "b" }),
      frame("model_interaction_started", { model: "jev-latest", model_interaction_id: "c" })
    ];
    const closed = buildAgentGraph(frames, { focus: false });
    assert.equal(byId(closed, "mi-parallel").data.parallelExpanded, false);
    assert.ok((byId(closed, "mi-parallel").data.nodeHeight ?? 0) < 100, "collapsed card stays short");

    const open = buildAgentGraph(frames, { focus: false, expandedParallelModels: true });
    assert.equal(byId(open, "mi-parallel").data.parallelExpanded, true);
    assert.equal(byId(open, "mi-parallel").data.parallelMembers.length, 3);
    assert.ok(
      (byId(open, "mi-parallel").data.nodeHeight ?? 0) >
        (byId(closed, "mi-parallel").data.nodeHeight ?? 0),
      "expanded card grows for the member list"
    );
  });

  /* Filter-off used to put every settled tool on one swimlane row once models folded to
     mi-summary, so a long capture fitView'd into an unreadable hairline. */
  it("wraps settled tools into the 3-column grid once every model call has folded", () => {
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
    const tools = graph.nodes.filter((node) => node.id.startsWith("tool:"));
    assert.equal(tools.length, 12);
    const xs = [...new Set(tools.map((node) => node.position.x))].sort((a, b) => a - b);
    const ys = [...new Set(tools.map((node) => node.position.y))].sort((a, b) => a - b);
    assert.equal(xs.length, 3, "settled tools wrap to 3 columns, not one infinite row");
    assert.ok(ys.length >= 4, `12 tools among the folded summary need several rows, got ${ys.length}`);
    const width = Math.max(...tools.map((node) => node.position.x)) - Math.min(...tools.map((node) => node.position.x));
    assert.ok(width < 900, `tool span ${width}px must stay near 3 cards, not a hairline-wide row`);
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
