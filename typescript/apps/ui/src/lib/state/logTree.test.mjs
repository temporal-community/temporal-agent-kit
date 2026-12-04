// ABOUTME: Pins the Logs pane's tree and its signal rule: an error is never routine, a
// routine event always is, a fold hides everything under it at every depth, and a subagent's
// events nest under the step that started it, through a grandchild.

import assert from "node:assert/strict";
import { describe, it } from "vitest";

import { frame, meta } from "$lib/mock/scenarios.ts";
import { buildReplayLog } from "$lib/state/replayLog.ts";
import { chatStepTree, logLines, logSignal, stepGlyph } from "$lib/state/logTree.ts";

const tool = (tool_id, tool_name, tool_input = {}) => ({ tool_id, tool_name, tool_input });
const call = (t, dt, end = "tool_end") => [
  frame("tool_requested", { type: "tool_requested", ...meta(1, dt), ...t }),
  frame("tool_start", { type: "tool_start", ...meta(1, dt + 0.1), ...t }),
  end === "tool_end"
    ? frame("tool_end", { type: "tool_end", ...meta(1, dt + 0.2), ...t, tool_output: "ok" })
    : frame("tool_error", { type: "tool_error", ...meta(1, dt + 0.2), ...t, message: "Upstream 503" })
];

describe("logSignal", () => {
  const rows = buildReplayLog([
    frame("turn_started", { type: "turn_started", ...meta(1, 0) }),
    ...call(tool("ok", "read_file"), 1),
    ...call(tool("bad", "read_file"), 2, "tool_error"),
    frame("tool_approval_requested", { type: "tool_approval_requested", ...meta(1, 3), ...tool("gate", "write_note") })
  ]).rows;
  const by = (label) => rows.find((row) => row.label === label);

  it("never calls an error routine, and always calls routine events routine", () => {
    assert.equal(logSignal(by("Tool failed")), "error");
    assert.equal(logSignal(by("Approval requested")), "approval");
    for (const label of ["Turn started", "Tool requested", "Tool started", "Tool completed"]) {
      assert.equal(logSignal(by(label)), null, `${label} is routine`);
    }
  });

  it("folds a routine step by default and keeps a step with an error open", () => {
    const heads = logLines(rows).filter((line) => line.kind === "step");
    const ok = heads.find((line) => line.step.id === by("Tool requested").id);
    const bad = heads.find((line) => line.signal === "error");
    assert.equal(ok?.collapsed, true);
    assert.equal(bad?.collapsed, false);
    assert.equal(logLines(rows, {}, true).filter((line) => line.kind === "step" && line.collapsed).length, 0, "a search opens everything");
  });
});

describe("logLines", () => {
  /* A Code Mode host whose script makes two calls: host head, call heads, call events. */
  const host = tool("host", "run_temporal_code", { script: "search()" });
  const rows = buildReplayLog([
    frame("tool_requested", { type: "tool_requested", ...meta(1, 0), ...host }),
    frame("tool_start", { type: "tool_start", ...meta(1, 0.1), ...host }),
    ...call(tool("c1", "search_flights"), 1),
    ...call(tool("c2", "search_hotels"), 2),
    frame("tool_end", { type: "tool_end", ...meta(1, 3), ...host, tool_output: "done" })
  ]).rows;
  const hostId = rows[0].id;
  const open = Object.fromEntries(rows.map((row) => [row.id, false]));

  it("nests a script's calls under its host, three levels deep", () => {
    const lines = logLines(rows, open);
    const depthOf = (label, name) =>
      lines.find((line) => line.kind === "row" && line.row.label === label && line.row.toolName === name)?.depth;
    assert.equal(lines[0].kind, "step");
    assert.equal(lines[0].depth, 0);
    assert.equal(depthOf("Tool started", "run_temporal_code"), 1);
    assert.equal(lines.find((line) => line.kind === "step" && line.step.name === "search_flights")?.depth, 1);
    assert.equal(depthOf("Tool completed", "search_flights"), 2);
    /* In event order under the host: its start, then the calls, then its end. */
    assert.equal(lines.at(-1).kind === "row" && lines.at(-1).row.label, "Tool completed");
    assert.equal(lines.at(-1).row.toolName, "run_temporal_code");
  });

  it("hides every descendant of a folded head and still knows which rows it holds", () => {
    const lines = logLines(rows, { ...open, [hostId]: true });
    assert.equal(lines.length, 1, "the host's events and its calls' heads and events are all hidden");
    assert.equal(lines[0].collapsed, true);
    assert.deepEqual([...lines[0].rowIds].sort(), rows.map((row) => row.id).sort());
  });

  /* A subagent's workflow, and one it starts, as the controller feeds them in. */
  it("nests a subagent's events under the step that started it, through a grandchild", () => {
    const child = (data, workflowId) => ({ frame: data, workflowId, role: "subagent", parentTurnNumber: 1, label: workflowId });
    const rows = buildReplayLog([
      { frame: frame("subagent_started", { type: "subagent_started", ...meta(1, 0), subagent_id: "s1", agent_key: "research", workflow_id: "wf-child" }), workflowId: "wf-root", role: "parent" },
      child(frame("tool_start", { type: "tool_start", ...meta(1, 1), ...tool("k1", "search") }), "wf-child"),
      child(frame("tool_end", { type: "tool_end", ...meta(1, 2), ...tool("k1", "search"), tool_output: "ok" }), "wf-child"),
      child(frame("subagent_started", { type: "subagent_started", ...meta(1, 3), subagent_id: "s2", agent_key: "fares", workflow_id: "wf-grand" }), "wf-child"),
      child(frame("turn_started", { type: "turn_started", ...meta(1, 4) }), "wf-grand"),
      { frame: frame("subagent_stopped", { type: "subagent_stopped", ...meta(1, 5), subagent_id: "s1", agent_key: "research", workflow_id: "wf-child" }), workflowId: "wf-root", role: "parent" }
    ]).rows;
    const lines = logLines(rows, Object.fromEntries(rows.map((row) => [row.id, false])));
    const depth = (predicate) => lines.find(predicate)?.depth;
    assert.equal(depth((line) => line.kind === "step" && line.step.kind === "subagent"), 0);
    assert.equal(depth((line) => line.kind === "step" && line.step.name === "search"), 1);
    assert.equal(depth((line) => line.kind === "row" && line.row.label === "Tool completed"), 2);
    assert.equal(depth((line) => line.kind === "row" && line.row.label === "Turn started"), 2);
  });

  it("groups overlapping parallel model interactions and nests each model's thoughts and requested tools", () => {
    const withMi = (f, model_interaction_id) => ({ ...f, data: { ...f.data, model_interaction_id } });
    const rows = buildReplayLog([
      frame("tool_start", { type: "tool_start", ...meta(1, 0), ...tool("direct", "load_prefs") }),
      frame("tool_end", { type: "tool_end", ...meta(1, 1), ...tool("direct", "load_prefs"), tool_output: "ok" }),
      withMi(frame("model_interaction_started", { type: "model_interaction_started", ...meta(1, 2), model: "gpt-5.4-mini" }), "mi-flights"),
      withMi(frame("model_interaction_started", { type: "model_interaction_started", ...meta(1, 3), model: "gpt-5.4-mini" }), "mi-hotels"),
      withMi(frame("thought_summary", { type: "thought_summary", ...meta(1, 4), delta: { delta: "checking fares" } }), "mi-flights"),
      withMi(frame("tool_requested", { type: "tool_requested", ...meta(1, 5), ...tool("tf", "search_flights") }), "mi-flights"),
      frame("tool_start", { type: "tool_start", ...meta(1, 6), ...tool("tf", "search_flights") }),
      frame("tool_end", { type: "tool_end", ...meta(1, 7), ...tool("tf", "search_flights"), tool_output: "ok" }),
      withMi(frame("model_interaction_ended", { type: "model_interaction_ended", ...meta(1, 8), model: "gpt-5.4-mini", usage: { input_tokens: 100, output_tokens: 50, thought_tokens: 0, cached_tokens: 0, tool_use_tokens: 0, total_tokens: 150 } }), "mi-flights"),
      withMi(frame("model_interaction_ended", { type: "model_interaction_ended", ...meta(1, 9), model: "gpt-5.4-mini", usage: { input_tokens: 200, output_tokens: 50, thought_tokens: 0, cached_tokens: 0, tool_use_tokens: 0, total_tokens: 250 } }), "mi-hotels")
    ]).rows;

    const defaultLines = logLines(rows);
    const group = defaultLines.find((line) => line.kind === "step" && line.step.name === "2 parallel model calls");
    assert.ok(group, "overlapping model interactions group under a parallel parent");
    assert.equal(group.depth, 0);
    assert.equal(group.collapsed, false, "parallel group opens by default so members are visible");
    assert.equal(group.step.note, "400 tok");
    assert.equal(defaultLines.find((line) => line.kind === "step" && line.step.name === "load_prefs")?.depth, 0);
    const flights = defaultLines.find((line) => line.kind === "step" && line.step.name === "gpt-5.4-mini · mi-flights");
    const hotels = defaultLines.find((line) => line.kind === "step" && line.step.name === "gpt-5.4-mini · mi-hotels");
    assert.equal(flights?.depth, 1);
    assert.equal(hotels?.depth, 1);

    /* Expanding a parallel model step reveals its nested thought and requested tool. */
    const open = Object.fromEntries(rows.map((row) => [row.id, false]));
    const expandedLines = logLines(rows, open);
    assert.equal(expandedLines.find((line) => line.kind === "row" && line.row.event === "thought_summary")?.depth, 2);
    assert.equal(expandedLines.find((line) => line.kind === "step" && line.step.name === "search_flights")?.depth, 2);

    /* Folding the parallel group hides every member and retains all descendant row IDs. */
    const folded = logLines(rows, { [group.step.id]: true });
    assert.equal(folded.some((line) => line.kind === "step" && line.step.name === "gpt-5.4-mini · mi-flights"), false);
    const foldedGroup = folded.find((line) => line.kind === "step" && line.step.id === group.step.id);
    assert.equal(foldedGroup?.rowIds.size, rows.length - 2);
  });

  it("does not group sequential non-overlapping model interactions", () => {
    const withMi = (f, model_interaction_id) => ({ ...f, data: { ...f.data, model_interaction_id } });
    const rows = buildReplayLog([
      withMi(frame("model_interaction_started", { type: "model_interaction_started", ...meta(1, 0), model: "gpt-5.4-mini" }), "mi-1"),
      withMi(frame("model_interaction_ended", { type: "model_interaction_ended", ...meta(1, 1), model: "gpt-5.4-mini" }), "mi-1"),
      withMi(frame("tool_requested", { type: "tool_requested", ...meta(1, 2), ...tool("t1", "search_docs") }), "mi-1"),
      frame("tool_start", { type: "tool_start", ...meta(1, 3), ...tool("t1", "search_docs") }),
      frame("tool_end", { type: "tool_end", ...meta(1, 4), ...tool("t1", "search_docs"), tool_output: "ok" }),
      withMi(frame("model_interaction_started", { type: "model_interaction_started", ...meta(1, 5), model: "gpt-5.4-mini" }), "mi-2"),
      withMi(frame("model_interaction_ended", { type: "model_interaction_ended", ...meta(1, 6), model: "gpt-5.4-mini" }), "mi-2")
    ]).rows;
    const lines = logLines(rows);
    assert.equal(lines.some((line) => line.kind === "step" && line.step.name.includes("parallel")), false);
    assert.equal(lines.find((line) => line.kind === "step" && line.step.name === "search_docs")?.depth, 0);
  });

  it("groups parallel tool calls and parallel model interactions inside a subagent", () => {
    const withMi = (f, model_interaction_id) => ({ ...f, data: { ...f.data, model_interaction_id } });
    const child = (data, workflowId) => ({ frame: data, workflowId, role: "subagent", parentTurnNumber: 1, label: workflowId });
    const rows = buildReplayLog([
      { frame: frame("subagent_started", { type: "subagent_started", ...meta(1, 0), subagent_id: "7f3c1a-b00001", agent_key: "scout", workflow_id: "wf-child" }), workflowId: "wf-root", role: "parent" },
      /* Two overlapping model calls inside the subagent */
      child(withMi(frame("model_interaction_started", { type: "model_interaction_started", ...meta(1, 1), model: "gpt-5.4-mini" }), "sub-m1"), "wf-child"),
      child(withMi(frame("model_interaction_started", { type: "model_interaction_started", ...meta(1, 2), model: "claude-sonnet-4-6" }), "sub-m2"), "wf-child"),
      /* Two overlapping tool calls owned by sub-m1 */
      child(withMi(frame("tool_requested", { type: "tool_requested", ...meta(1, 3), ...tool("st1", "check_baggage") }), "sub-m1"), "wf-child"),
      child(withMi(frame("tool_requested", { type: "tool_requested", ...meta(1, 4), ...tool("st2", "check_change_fee") }), "sub-m1"), "wf-child"),
      child(frame("tool_start", { type: "tool_start", ...meta(1, 5), ...tool("st1", "check_baggage") }), "wf-child"),
      child(frame("tool_start", { type: "tool_start", ...meta(1, 6), ...tool("st2", "check_change_fee") }), "wf-child"),
      child(frame("tool_end", { type: "tool_end", ...meta(1, 7), ...tool("st1", "check_baggage"), tool_output: "ok" }), "wf-child"),
      child(frame("tool_end", { type: "tool_end", ...meta(1, 8), ...tool("st2", "check_change_fee"), tool_output: "ok" }), "wf-child"),
      child(withMi(frame("model_interaction_ended", { type: "model_interaction_ended", ...meta(1, 9), model: "gpt-5.4-mini" }), "sub-m1"), "wf-child"),
      child(withMi(frame("model_interaction_ended", { type: "model_interaction_ended", ...meta(1, 10), model: "claude-sonnet-4-6" }), "sub-m2"), "wf-child"),
      { frame: frame("subagent_stopped", { type: "subagent_stopped", ...meta(1, 11), subagent_id: "7f3c1a-b00001", agent_key: "scout", workflow_id: "wf-child" }), workflowId: "wf-root", role: "parent" }
    ]).rows;

    const open = Object.fromEntries(rows.map((row) => [row.id, false]));
    const lines = logLines(rows, open);
    const depthOf = (name) => lines.find((line) => line.kind === "step" && line.step.name === name)?.depth;
    assert.equal(depthOf("Subagent"), 0);
    assert.equal(depthOf("2 parallel model calls"), 1);
    assert.equal(depthOf("gpt-5.4-mini"), 2);
    assert.equal(depthOf("claude-sonnet-4-6"), 2);
    assert.equal(depthOf("2 parallel tool calls"), 3);
    assert.equal(depthOf("check_baggage"), 4);
    assert.equal(depthOf("check_change_fee"), 4);
  });

  it("groups overlapping parallel subagents under a parallel subagents step", () => {
    const rows = buildReplayLog([
      { frame: frame("subagent_started", { type: "subagent_started", ...meta(1, 0), subagent_id: "7f3c1a-b00001", agent_key: "scout", workflow_id: "wf-a" }), workflowId: "wf-root", role: "parent" },
      { frame: frame("subagent_started", { type: "subagent_started", ...meta(1, 1), subagent_id: "7f3c1a-b00002", agent_key: "auditor", workflow_id: "wf-b" }), workflowId: "wf-root", role: "parent" },
      { frame: frame("subagent_stopped", { type: "subagent_stopped", ...meta(1, 2), subagent_id: "7f3c1a-b00001", agent_key: "scout", workflow_id: "wf-a" }), workflowId: "wf-root", role: "parent" },
      { frame: frame("subagent_stopped", { type: "subagent_stopped", ...meta(1, 3), subagent_id: "7f3c1a-b00002", agent_key: "auditor", workflow_id: "wf-b" }), workflowId: "wf-root", role: "parent" }
    ]).rows;
    const lines = logLines(rows);
    const group = lines.find((line) => line.kind === "step" && line.step.name === "2 parallel subagents");
    assert.ok(group);
    assert.equal(group.depth, 0);
    assert.equal(group.collapsed, false);
    assert.equal(lines.filter((line) => line.kind === "step" && line.step.kind === "subagent" && line.depth === 1).length, 2);
  });

  /* Settled subagents folded with the filter off and opened with it on, so the same run read
     differently depending on a filter; their routine calls are what folds. */
  it("opens a subagent the same with or without a filter, folds its routine calls, and keeps the reader's fold", () => {
    const child = (data) => ({ frame: data, workflowId: "wf-a", role: "subagent", parentTurnNumber: 1, label: "wf-a" });
    const parent = (data) => ({ frame: data, workflowId: "wf-root", role: "parent" });
    const rows = buildReplayLog([
      parent(frame("subagent_started", { type: "subagent_started", ...meta(1, 0), subagent_id: "s1", agent_key: "scout", workflow_id: "wf-a" })),
      ...call(tool("t1", "fetch_fare_rules"), 1).map(child),
      parent(frame("subagent_stopped", { type: "subagent_stopped", ...meta(1, 5), subagent_id: "s1", agent_key: "scout", workflow_id: "wf-a" }))
    ]).rows;
    const head = (lines) => lines.find((line) => line.kind === "step" && line.step.kind === "subagent");
    const inner = (lines) => lines.find((line) => line.kind === "step" && line.step.kind === "tool");
    for (const filtering of [false, true]) {
      const lines = logLines(rows, {}, filtering);
      assert.equal(head(lines).collapsed, false, `subagent open, filtering=${filtering}`);
    }
    assert.equal(inner(logLines(rows)).collapsed, true, "its routine call still folds");
    const folded = head(logLines(rows)).step.id;
    for (const filtering of [false, true]) {
      assert.equal(head(logLines(rows, { [folded]: true }, filtering)).collapsed, true, `the reader's fold wins, filtering=${filtering}`);
    }
  });

  it("chatStepTree groups parallel model interactions and subagents recursively", () => {
    const withMi = (f, model_interaction_id) => ({ ...f, data: { ...f.data, model_interaction_id } });
    const rows = buildReplayLog([
      withMi(frame("model_interaction_started", { type: "model_interaction_started", ...meta(1, 0), model: "gpt-5.4-mini" }), "mi-flights"),
      withMi(frame("model_interaction_started", { type: "model_interaction_started", ...meta(1, 1), model: "gpt-5.4-mini" }), "mi-hotels"),
      withMi(frame("tool_requested", { type: "tool_requested", ...meta(1, 2), ...tool("tf", "search_flights") }), "mi-flights"),
      frame("tool_start", { type: "tool_start", ...meta(1, 3), ...tool("tf", "search_flights") }),
      frame("tool_end", { type: "tool_end", ...meta(1, 4), ...tool("tf", "search_flights"), tool_output: "ok" }),
      withMi(frame("model_interaction_ended", { type: "model_interaction_ended", ...meta(1, 5), model: "gpt-5.4-mini" }), "mi-flights"),
      withMi(frame("model_interaction_ended", { type: "model_interaction_ended", ...meta(1, 6), model: "gpt-5.4-mini" }), "mi-hotels"),
      { frame: frame("subagent_started", { type: "subagent_started", ...meta(1, 7), subagent_id: "s1", agent_key: "scout", workflow_id: "wf-a" }), workflowId: "wf-root", role: "parent" },
      { frame: frame("subagent_started", { type: "subagent_started", ...meta(1, 8), subagent_id: "s2", agent_key: "auditor", workflow_id: "wf-b" }), workflowId: "wf-root", role: "parent" },
      { frame: frame("model_interaction_started", { type: "model_interaction_started", ...meta(1, 9), model: "gpt-5.4-mini" }), workflowId: "wf-a", role: "subagent", parentTurnNumber: 1, label: "wf-a" },
      { frame: frame("subagent_stopped", { type: "subagent_stopped", ...meta(1, 10), subagent_id: "s1", agent_key: "scout", workflow_id: "wf-a" }), workflowId: "wf-root", role: "parent" },
      { frame: frame("subagent_stopped", { type: "subagent_stopped", ...meta(1, 11), subagent_id: "s2", agent_key: "auditor", workflow_id: "wf-b" }), workflowId: "wf-root", role: "parent" }
    ]).rows;

    const tree = chatStepTree(rows);
    assert.equal(tree.length, 2, "parallel models group + parallel subagents group at root");
    assert.equal(tree[0].name, "2 parallel model calls");
    assert.equal(tree[0].synthetic, true);
    assert.deepEqual(tree[0].children.map((c) => c.name), ["gpt-5.4-mini · mi-flights", "gpt-5.4-mini · mi-hotels"]);
    assert.equal(tree[0].children[0].children[0].name, "search_flights");

    assert.equal(tree[1].name, "2 parallel subagents");
    assert.equal(tree[1].synthetic, true);
    assert.equal(tree[1].children.length, 2);
    assert.equal(tree[1].children[0].children.length, 1, "subagent internal model call nests inside scout");
  });

  it("stepGlyph maps running steps to their Ring v2 kind and settled steps to STEP_GLYPHS", () => {
    assert.equal(stepGlyph({ kind: "model", state: "running" }), "model");
    assert.equal(stepGlyph({ kind: "subagent", state: "running" }), "delegating");
    assert.equal(stepGlyph({ kind: "thought", state: "running" }), "reasoning");
    assert.equal(stepGlyph({ kind: "tool", state: "running" }), "tool");
    assert.equal(stepGlyph({ kind: "model", state: "done" }), "complete");
    assert.equal(stepGlyph({ kind: "tool", state: "awaiting" }), "approval");
    assert.equal(stepGlyph({ kind: "tool", state: "failed" }), "error");
    assert.equal(stepGlyph({ kind: "tool", state: "rejected" }), "rejected", "a refused call is not a crash");
  });

  it("reads live heads from their steps: group progress, a subagent's newest live step, a model blocked on its tool", () => {
    const withMi = (f, model_interaction_id) => ({ ...f, data: { ...f.data, model_interaction_id } });
    const sub = (wf, f) => ({ frame: f, workflowId: wf, role: "subagent", parentTurnNumber: 1, label: wf });
    const parent = (f) => ({ frame: f, workflowId: "wf-root", role: "parent" });
    const rows = buildReplayLog([
      withMi(frame("model_interaction_started", { type: "model_interaction_started", ...meta(1, 0), model: "m" }), "mi-a"),
      withMi(frame("model_interaction_started", { type: "model_interaction_started", ...meta(1, 1), model: "m" }), "mi-b"),
      withMi(frame("model_interaction_started", { type: "model_interaction_started", ...meta(1, 2), model: "m" }), "mi-c"),
      withMi(frame("tool_requested", { type: "tool_requested", ...meta(1, 3), ...tool("ta", "search") }), "mi-a"),
      frame("tool_start", { type: "tool_start", ...meta(1, 4), ...tool("ta", "search") }),
      withMi(frame("model_interaction_ended", { type: "model_interaction_ended", ...meta(1, 5), model: "m" }), "mi-c"),
      parent(frame("subagent_started", { type: "subagent_started", ...meta(1, 6), subagent_id: "s1", agent_key: "scout", workflow_id: "wf-a" })),
      parent(frame("subagent_started", { type: "subagent_started", ...meta(1, 7), subagent_id: "s2", agent_key: "auditor", workflow_id: "wf-b" })),
      sub("wf-a", frame("tool_requested", { type: "tool_requested", ...meta(1, 8), ...tool("sa", "lookup") })),
      sub("wf-a", frame("tool_start", { type: "tool_start", ...meta(1, 9), ...tool("sa", "lookup") })),
      sub("wf-b", frame("tool_approval_requested", { type: "tool_approval_requested", ...meta(1, 10), ...tool("sb", "book") })),
      sub("wf-b", frame("model_interaction_started", { type: "model_interaction_started", ...meta(1, 11), model: "m" }))
    ]).rows;

    const [models, subagents] = chatStepTree(rows);
    assert.equal(models.progress, 33, "one of three calls finished");
    assert.equal(stepGlyph(models.children[0]), "toolwait", "mi-a waits on its own search");
    assert.equal(stepGlyph(models.children[1]), "model", "mi-b is still streaming");
    assert.equal(subagents.progress, 0);
    assert.equal(stepGlyph(subagents.children[0]), "tool", "scout is running a tool");
    assert.equal(stepGlyph(subagents.children[1]), "approval", "auditor waits on a person, ahead of its newer model call");
  });

  it("gives a subagent its own lifecycle: busy with a message, idle, a named unreadable stream, a mixed rollup", () => {
    const parent = (f) => ({ frame: f, workflowId: "wf-root", role: "parent" });
    const ids = (key, n) => ({ agent_key: key, subagent_id: `s${n}`, workflow_id: `wf-${key}` });
    const started = (key, n, t) => parent(frame("subagent_started", { type: "subagent_started", ...meta(1, t), ...ids(key, n) }));
    const sent = (key, n, t) => parent(frame("subagent_message_sent", { type: "subagent_message_sent", ...meta(1, t), ...ids(key, n), handler: "ask", subagent_turn: 1 }));
    const replied = (key, n, t, outcome = "ok") =>
      parent(frame("subagent_reply_received", { type: "subagent_reply_received", ...meta(1, t), ...ids(key, n), handler: "ask", subagent_turn: 1, outcome }));
    const stopped = (key, n, t) => parent(frame("subagent_stopped", { type: "subagent_stopped", ...meta(1, t), ...ids(key, n) }));
    const glyphOf = (rows, note) => stepGlyph(chatStepTree(buildReplayLog(rows).rows).flatMap((s) => [s, ...(s.children ?? [])]).find((s) => s.kind === "subagent" && s.note === note));

    assert.equal(glyphOf([started("scout", 1, 0), sent("scout", 1, 1)], "scout"), "thinking", "busy with the parent's message, not waiting");
    assert.equal(glyphOf([started("scout", 1, 0), sent("scout", 1, 1), replied("scout", 1, 2)], "scout"), "idle", "replied, open, nothing live");

    const unavailable = (reason_code) =>
      glyphOf(
        [
          started("scout", 1, 0),
          parent(frame("subagent_stream_unavailable", { type: "subagent_stream_unavailable", ...meta(1, 1), subagent_id: "s1", workflow_id: "wf-scout", reason: "r", ...(reason_code ? { reason_code } : {}) }))
        ],
        "scout"
      );
    assert.equal(unavailable("stalled"), "stuck");
    assert.equal(unavailable("ended_mid_turn"), "interrupted");
    assert.equal(unavailable("read_failed"), "unknown");
    assert.equal(unavailable("closed_not_replayable"), "closed");
    assert.equal(unavailable(undefined), "unknown", "no cause named, none claimed");

    const [group] = chatStepTree(
      buildReplayLog([started("a", 1, 0), started("b", 2, 1), replied("a", 1, 2), replied("b", 2, 3, "error"), stopped("a", 1, 4), stopped("b", 2, 5)]).rows
    );
    assert.equal(group.name, "2 parallel subagents");
    assert.deepEqual(group.rollup, { done: 1, failed: 1 });
    assert.equal(group.status, "failed", "a finished group with a failure says so");

    /* A running group said "failed" in its live hue as soon as one member failed. */
    const [live] = chatStepTree(buildReplayLog([started("a", 1, 0), started("b", 2, 1), replied("b", 2, 2, "error"), stopped("b", 2, 3)]).rows);
    assert.equal(live.status, "", "a running group's ring says how far along it is; its members say what failed");
  });

  /* A pipeline keeping two calls going chained into one "40 parallel model calls" group. */
  it("groups only calls that started before any of them ended, so a rolling pipeline is not one group", () => {
    const withMi = (f, model_interaction_id) => ({ ...f, data: { ...f.data, model_interaction_id } });
    const start = (n, t) => withMi(frame("model_interaction_started", { type: "model_interaction_started", ...meta(1, t), model: "jev-latest" }), `p-${n}`);
    const end = (n, t) => withMi(frame("model_interaction_ended", { type: "model_interaction_ended", ...meta(1, t), model: "jev-latest" }), `p-${n}`);
    const frames = [start(1, 0), start(2, 1)];
    for (let n = 1; n <= 8; n += 1) frames.push(end(n, 2 * n), start(n + 2, 2 * n + 0.5));
    const groups = chatStepTree(buildReplayLog(frames).rows).filter((step) => step.synthetic);
    assert.ok(groups.length > 1, "the pipeline splits into the pairs that ran together");
    assert.ok(groups.every((group) => group.children.length === 2), groups.map((group) => group.name).join(", "));
  });

  it("stepGlyph tells what an awaiting call waits on: an evaluator, the client, or a person", () => {
    const awaiting = (...events) => stepGlyph({ kind: "tool", state: "awaiting", rows: events.map((event) => ({ event })) });
    assert.equal(awaiting("tool_requested", "tool_approval_requested"), "approval");
    assert.equal(awaiting("tool_requested", "callback_requested"), "callback");
    assert.equal(awaiting("tool_approval_requested", "auto_approval_evaluation_started"), "autoreview");
    assert.equal(
      awaiting("tool_approval_requested", "auto_approval_evaluation_started", "auto_approval_evaluation_ended"),
      "approval",
      "an escalation lands on a person"
    );
  });
});
