// ABOUTME: Asserts how the experiments store reads an opened experiment: once, however often the
// panes ask as each read updates it, with a running one followed on its event stream until it
// ends and then read for its result; a failed read is said and read again only on Try again; a
// stop is sent for the experiment; and a stopped experiment reads as Stopped.

import assert from "node:assert/strict";
import { describe, it } from "vitest";

import { experiments, statusOf } from "./experiments.svelte.ts";

const run = (status, runId = `run-${status}`) => ({
  workflow_id: "agent-experiment-1",
  run_id: runId,
  created_at: 0,
  closed_at: null,
  execution_status: status,
  closed: status !== "RUNNING",
  summary: null,
  stop: null
});

/* A stream that has nothing to say until the test ends it, so a running experiment's follow
   neither reads nor reconnects. */
const silent = (signal) => ({
  async *[Symbol.asyncIterator]() {
    await new Promise((resolve) => signal?.addEventListener("abort", resolve, { once: true }));
  }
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
    },
    experimentEvents: (_id, _from, signal) => silent(signal)
  };
}

/* Waits for `done`, failing after a second rather than hanging the suite. */
async function until(done) {
  const deadline = Date.now() + 1000;
  while (!done()) {
    if (Date.now() > deadline) throw new Error("timed out");
    await new Promise((resolve) => setTimeout(resolve, 5));
  }
}

const T0 = Date.parse("2026-12-17T10:00:00Z");
const trial = { index: 1, task_id: "refund", variant_id: "baseline", repetition: 1 };
const frame = (offset, event) => ({ ...event, timestamp: new Date(T0 + offset * 1000).toISOString(), resume_offset: offset });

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
    experiments.selected = null;
  });

  it("follows_a_running_experiments_stream_and_reads_its_result_when_it_ends", async () => {
    const id = "run-followed";
    const outcome = { status: "agent_failed", agent: null, error: "boom" };
    const reads = [];
    let closed = false;
    const api = {
      async listExperiments() {
        return { experiments: [run("RUNNING", id)], next_page_token: null };
      },
      async getExperiment() {
        reads.push(closed);
        const experiment = closed ? run("COMPLETED", id) : run("RUNNING", id);
        const result = closed ? { experiment_id: experiment.workflow_id, experiment_run_id: id, trials: [{ trial, outcome }], stop: null } : null;
        return { experiment, input: null, result, failure: null };
      },
      async *experimentEvents(_id, from) {
        assert.equal(from, 0);
        yield frame(1, { type: "experiment_started", trials: 1, max_concurrency: 1 });
        yield frame(2, { type: "trial_agent_started", trial, agent_execution: { workflow_id: "agent", run_id: "r" } });
        yield frame(3, { type: "trial_ended", trial, outcome });
        closed = true;
        yield frame(4, { type: "experiment_ended", outcome: "completed" });
      }
    };
    await experiments.connect(api);
    experiments.selected = id;
    await experiments.open(id);
    await until(() => experiments.currentOpened?.detail?.result);
    assert.deepEqual(reads, [false, true], "read as it opened, and again when its stream ended");
    assert.equal(experiments.currentProgress?.ended.length, 1);
    assert.equal(experiments.currentProgress?.end, "completed");
    assert.equal(statusOf(experiments.current), "completed");
    experiments.selected = null;
  });

  it("sends_a_stop_for_the_experiments_workflow_with_its_reason", async () => {
    const sent = [];
    const api = {
      ...fakeApi("RUNNING"),
      async stopExperiment(workflowId, reason) {
        sent.push([workflowId, reason]);
        return { already_stopping: false, in_flight: 2, not_started: 5 };
      }
    };
    await experiments.connect(api);
    const ack = await experiments.stop(run("RUNNING"), "every trial failing");
    assert.deepEqual(sent, [["agent-experiment-1", "every trial failing"]]);
    assert.equal(ack.not_started, 5);
  });

  it("reads_a_completed_experiment_with_a_stop_as_stopped", () => {
    assert.equal(statusOf({ ...run("COMPLETED"), stop: { reason: null, requested_at: "2026-12-17T10:00:00Z" } }), "stopped");
    assert.equal(statusOf(run("COMPLETED")), "completed");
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
