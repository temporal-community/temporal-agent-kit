// ABOUTME: Asserts how the experiments store reads an opened experiment: once, however often the
// panes ask as each read updates it, with a running one left to the poll; and a failed read is
// said and read again only on Try again.

import assert from "node:assert/strict";
import { describe, it } from "vitest";

import { experiments } from "./experiments.svelte.ts";

const run = (status) => ({
  workflow_id: "agent-experiment-1",
  run_id: `run-${status}`,
  created_at: 0,
  closed_at: null,
  execution_status: status,
  closed: status !== "RUNNING",
  summary: null
});

function fakeApi(status, fail = false) {
  const calls = { get: 0 };
  return {
    calls,
    async listExperiments() {
      return { experiments: [run(status)], next_page_token: null };
    },
    async getExperiment() {
      calls.get += 1;
      if (fail) throw new Error("server down");
      return { experiment: run(status), input: null, result: null, failure: null };
    }
  };
}

describe("experiments store", () => {
  it("reads_an_opened_running_experiment_once_however_often_it_is_asked", async () => {
    const api = fakeApi("RUNNING");
    await experiments.connect(api);
    experiments.selected = "run-RUNNING";
    await experiments.open("run-RUNNING");
    await experiments.open("run-RUNNING");
    await experiments.open("run-RUNNING");
    assert.equal(api.calls.get, 1);
    assert.ok(experiments.currentOpened?.detail);
  });

  it("reads_a_finished_experiment_once", async () => {
    const api = fakeApi("COMPLETED");
    await experiments.connect(api);
    experiments.selected = "run-COMPLETED";
    await experiments.open("run-COMPLETED");
    await experiments.open("run-COMPLETED");
    assert.equal(api.calls.get, 1);
  });

  it("says_why_a_read_failed_and_reads_again_only_on_retry", async () => {
    const api = fakeApi("FAILED", true);
    await experiments.connect(api);
    experiments.selected = "run-FAILED";
    await experiments.open("run-FAILED");
    await experiments.open("run-FAILED");
    assert.equal(api.calls.get, 1);
    assert.equal(experiments.currentOpened?.readError, "server down");
    await experiments.retry("run-FAILED");
    assert.equal(api.calls.get, 2);
  });

  it("opening_another_experiment_closes_its_open_task_rows", () => {
    experiments.selected = "run-a";
    experiments.toggleTask("refund");
    experiments.toggleTask("status");
    experiments.toggleTask("status");
    assert.deepEqual([...experiments.openTasks], ["refund"], "a second toggle closes a row");
    experiments.selected = "run-a";
    assert.deepEqual([...experiments.openTasks], ["refund"], "the same experiment keeps them");
    experiments.selected = "run-b";
    assert.deepEqual([...experiments.openTasks], []);
  });
});
