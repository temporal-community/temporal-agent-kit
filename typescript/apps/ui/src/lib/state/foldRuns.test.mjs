// ABOUTME: A folded card's calls read in the order they ran: one row per name per batch, back-to-back
// rows of one name merged with their batch count, tokens kept per row and per name.

import assert from "node:assert/strict";
import { describe, it } from "vitest";

import {
  foldLegend,
  foldLevelItems,
  foldRuns,
  foldStatusCounts,
  resolveFoldSteps,
  runRows,
  runShape
} from "./foldRuns.ts";

let next = 0;
const batchOf = (batch, name, count, tokens = 10) =>
  Array.from({ length: count }, () => ({
    id: `c-${(next += 1)}`,
    name,
    batch,
    state: "finished",
    inputTokens: tokens,
    outputTokens: 1
  }));

/* jev ×5, claude, jev ×5, gpt, jev ×5 ×3 batches, claude, gemini. */
const calls = [
  ...batchOf(1, "jev", 5),
  ...batchOf(2, "claude", 1, 100),
  ...batchOf(3, "jev", 5),
  ...batchOf(4, "gpt-5.5", 1),
  ...batchOf(5, "jev", 5),
  ...batchOf(6, "jev", 5),
  ...batchOf(7, "jev", 5),
  ...batchOf(8, "claude", 1, 100),
  ...batchOf(9, "gemini", 1)
];

describe("foldRuns", () => {
  it("keeps the order, a row per batch, and merges back-to-back batches of one name", () => {
    const runs = foldRuns(calls);
    assert.deepEqual(
      runs.map((run) => [run.name, run.ids.length, runShape(run)]),
      [
        ["jev", 5, "parallel"],
        ["claude", 1, null],
        ["jev", 5, "parallel"],
        ["gpt-5.5", 1, null],
        ["jev", 15, "3 batches"],
        ["claude", 1, null],
        ["gemini", 1, null]
      ]
    );
  });

  it("splits a mixed batch by name and keeps tokens per row", () => {
    const runs = foldRuns([...batchOf(1, "jev", 2), ...batchOf(1, "claude", 1, 100), ...batchOf(1, "jev", 1)]);
    assert.deepEqual(runs.map((run) => [run.name, run.ids.length]), [["jev", 3], ["claude", 1]]);
    assert.deepEqual(runs[1].tokens, { input: 100, output: 1, unreported: 0 });
  });

  it("says calls with no batch ran one after another", () => {
    const solo = ["a", "b", "c"].map((id) => ({ id, name: "get_pull_request", state: "done" }));
    const [run] = foldRuns(solo);
    assert.equal(runShape(run), "in sequence");
    assert.equal(run.tokens, null, "tools report no tokens, so the row claims none");
  });

  it("marks hidden names without dropping their place in the order", () => {
    const runs = foldRuns(calls, new Set(["jev"]));
    assert.equal(runs.length, 7);
    assert.deepEqual(runs.filter((run) => run.hidden).map((run) => run.ids.length), [5, 5, 15]);
  });

  it("draws back-to-back hidden rows as one marker that says what it holds", () => {
    const rows = runRows(foldRuns(calls, new Set(["jev", "gpt-5.5"])));
    assert.deepEqual(
      rows.map((row) => ("hiddenCalls" in row ? `hidden ${row.hiddenCalls} ${row.names.join("+")}` : row.name)),
      ["hidden 5 jev", "claude", "hidden 21 jev+gpt-5.5", "claude", "gemini"]
    );
  });
});

describe("drilling into a fold", () => {
  const label = (item) => (item.kind === "call" ? item.call.name : `${item.title}${item.subtitle ? ` (${item.subtitle})` : ""}`);

  it("draws one card per run at the fold, a group for several calls and the call itself for one", () => {
    const items = foldLevelItems("fold", calls);
    assert.deepEqual(items.map(label), [
      "jev (parallel)",
      "claude",
      "jev (parallel)",
      "gpt-5.5",
      "jev (3 batches)",
      "claude",
      "gemini"
    ]);
  });

  it("walks a run into its batches and a batch into its calls, with a crumb for each step", () => {
    const run = foldLevelItems("fold", calls)[4];
    const atRun = resolveFoldSteps(calls, run.steps);
    assert.equal(atRun.level, "run");
    assert.deepEqual(atRun.trail.map((crumb) => crumb.label), ["jev ×15 · 3 batches"]);
    const batches = foldLevelItems(atRun.level, atRun.calls);
    assert.deepEqual(batches.map(label), ["Batch 1 (parallel)", "Batch 2 (parallel)", "Batch 3 (parallel)"]);

    const atBatch = resolveFoldSteps(calls, [...run.steps, ...batches[1].steps]);
    assert.deepEqual(atBatch.trail.map((crumb) => crumb.label), ["jev ×15 · 3 batches", "Batch 2"]);
    assert.equal(foldLevelItems(atBatch.level, atBatch.calls).length, 5);
    assert.ok(foldLevelItems(atBatch.level, atBatch.calls).every((item) => item.kind === "call"));
  });

  /* A run of one batch has no batch level worth stopping at: its calls draw at once. */
  it("opens a level that holds a single group, keeping the step it skipped", () => {
    const run = foldLevelItems("fold", calls)[0];
    const atRun = resolveFoldSteps(calls, run.steps);
    const items = foldLevelItems(atRun.level, atRun.calls);
    assert.equal(items.length, 5);
    assert.ok(items.every((item) => item.kind === "call"));

    const onlyJev = calls.filter((call) => call.name === "jev").slice(0, 10);
    const nested = foldLevelItems("fold", onlyJev);
    assert.deepEqual(nested.map((item) => item.steps.length), [2, 2], "each batch's path names the run it opened");
  });

  it("leaves hidden names out and says when a path no longer resolves", () => {
    assert.deepEqual(foldLevelItems("fold", calls, new Set(["jev"])).map(label), ["claude", "gpt-5.5", "claude", "gemini"]);
    assert.equal(resolveFoldSteps(calls, ["run:missing"]), null);
    assert.equal(resolveFoldSteps(calls, ["batch:99"]), null);
  });

  it("keeps batches apart when asked, as a drilled-in run lists them", () => {
    const run = foldLevelItems("fold", calls)[4];
    const inRun = resolveFoldSteps(calls, run.steps).calls;
    assert.deepEqual(foldRuns(inRun, new Set(), { merge: false }).map((row) => row.batch), [5, 6, 7]);
  });
});

/* The card's mark already says what the calls are; the count says how they stand. */
describe("status counts", () => {
  it("counts calls by status, most urgent first, only the statuses present", () => {
    const states = ["done", "failed", "done", "requested", "running", "error", "awaiting approval", "finished"];
    assert.deepEqual(
      foldStatusCounts(states.map((state, i) => ({ id: `s-${i}`, name: "t", state }))),
      [
        { status: "failed", count: 2 },
        { status: "waiting", count: 2 },
        { status: "running", count: 1 },
        { status: "done", count: 3 }
      ]
    );
  });
});

describe("the legend", () => {
  /* Ties by name, so equal counts never read as arbitrary or trade places mid-run. */
  it("lists every name, most calls first and ties by name, with its own tokens", () => {
    const legend = foldLegend(calls, new Set(["claude"]));
    assert.deepEqual(legend.map((entry) => [entry.name, entry.count, entry.hidden]), [
      ["jev", 25, false],
      ["claude", 2, true],
      ["gemini", 1, false],
      ["gpt-5.5", 1, false]
    ]);
    assert.deepEqual(legend[1].tokens, { input: 200, output: 2, unreported: 0 });
  });
});
