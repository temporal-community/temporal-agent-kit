// ABOUTME: Asserts how an experiment's event stream folds into its progress: each trial through its
// agent, eval suite and end, frames a reconnect replays read once, and the figures the console
// draws while it runs: outcomes, time left, cost so far and projected, all failing, and stopping;
// and the same figures from a stopped experiment's result.

import assert from "node:assert/strict";
import { describe, it } from "vitest";

import { ALL_FAILING_AFTER, ProgressFold, endedFigures, partialResult, pendingStep, progressFigures } from "./experimentProgress.ts";

const RUN = { workflow_id: "agent-experiment-1", run_id: "run-1", created_at: 0, closed_at: null, execution_status: "RUNNING", closed: false, summary: null, stop: null };
const MATRIX = { tasks: ["refund", "status"], variants: ["baseline", "concise"], repetitions: 2 };
const VERDICT = { kind: "verdict" };
const T0 = Date.parse("2026-12-17T10:00:00Z");

/* Trials in matrix order, as the workflow numbers them: task, then variant, then repetition. */
const ref = (task, variant, repetition) => ({
  index: MATRIX.tasks.indexOf(task) * 4 + MATRIX.variants.indexOf(variant) * 2 + repetition,
  task_id: task,
  variant_id: variant,
  repetition
});
const exec = (id) => ({ workflow_id: id, run_id: "r" });
const scored = (verdict, cost) => ({
  status: "scored",
  agent: exec("agent"),
  eval: exec("eval"),
  result: { schema_version: 1, source: { workflow_id: "agent", run_id: "r", turn_number: 1 }, checks: {}, observations: {}, verdict },
  usage: { pricing: "genai-prices", models: [{ model: "m", calls: 1, input_tokens: 10, cached_tokens: 0, output_tokens: 5, thought_tokens: 0, unreported_calls: 0, cost_usd: cost, price: null, price_error: null }] },
  usage_error: null
});

/* Frames with consecutive offsets, each a second after the last. */
function stream(...events) {
  return events.map((event, i) => ({ ...event, timestamp: new Date(T0 + i * 1000).toISOString(), resume_offset: i + 1 }));
}
const started = { type: "experiment_started", trials: 8, max_concurrency: 2 };
const agentStarted = (trial) => ({ type: "trial_agent_started", trial, agent_execution: exec(`agent-${trial.index}`) });
const evalStarted = (trial) => ({ type: "trial_eval_started", trial, eval_execution: exec(`eval-${trial.index}`) });
const ended = (trial, outcome) => ({ type: "trial_ended", trial, outcome });

function fold(frames) {
  const f = new ProgressFold();
  for (const frame of frames) f.apply(frame);
  return f;
}

describe("experiment progress", () => {
  it("follows_each_trial_from_its_agent_through_its_eval_suite_to_its_end", () => {
    const a = ref("refund", "baseline", 1);
    const b = ref("refund", "concise", 1);
    const f = fold(stream(started, agentStarted(a), agentStarted(b), evalStarted(a)));
    let p = f.snapshot();
    assert.equal(p.total, 8);
    assert.equal(pendingStep(p, "refund", "baseline", 1), "eval");
    assert.equal(pendingStep(p, "refund", "concise", 1), "agent");
    assert.equal(pendingStep(p, "status", "baseline", 1), "waiting");
    f.apply({ ...ended(a, scored("pass", 0.02)), timestamp: new Date(T0 + 5000).toISOString(), resume_offset: 5 });
    p = f.snapshot();
    assert.equal(p.running.size, 1);
    assert.deepEqual(p.ended.map((t) => t.trial.index), [a.index]);
    assert.equal(p.offset, 5);
  });

  it("reads_a_frame_a_reconnect_replays_only_once", () => {
    const a = ref("refund", "baseline", 1);
    const frames = stream(started, agentStarted(a), ended(a, scored("pass", 0.02)));
    const f = fold([...frames, ...frames]);
    assert.equal(f.snapshot().ended.length, 1);
  });

  it("lists_the_ended_trials_in_matrix_order_with_the_stop_once_stopping", () => {
    const a = ref("status", "baseline", 1);
    const b = ref("refund", "baseline", 1);
    const stop = { reason: "failing", requested_at: new Date(T0).toISOString() };
    const p = fold(stream(started, ended(a, scored("fail", 0.01)), ended(b, scored("fail", 0.01)), { type: "experiment_stopping", stop, in_flight: 0, not_started: 6 })).snapshot();
    const result = partialResult(RUN, p);
    assert.deepEqual(result.trials.map((t) => t.trial.index), [b.index, a.index]);
    assert.deepEqual(result.stop, stop);
  });

  it("estimates_time_left_and_projects_each_variants_mean_cost_onto_the_trials_it_has_left", () => {
    const trials = [ref("refund", "baseline", 1), ref("refund", "concise", 1), ref("status", "baseline", 1), ref("status", "concise", 1)];
    const costs = [0.04, 0.01, 0.02, 0.03];
    const frames = stream(started, ...trials.map((t, i) => ended(t, scored(i === 0 ? "pass" : "fail", costs[i]))));
    const figures = progressFigures(RUN, fold(frames).snapshot(), MATRIX, VERDICT, "exclude");
    assert.equal(figures.ended, 4);
    assert.equal(figures.notStarted, 4);
    assert.deepEqual([figures.passed, figures.counted], [1, 4]);
    /* Four trials in the four seconds since it started: one a second, so four left take four. */
    assert.equal(figures.leftMs, 4000);
    assert.equal(figures.costUsd?.toFixed(2), "0.10");
    /* baseline averaged $0.03 and concise $0.02, each with two trials left: 0.10 + 0.06 + 0.04. */
    assert.equal(figures.projectedUsd?.toFixed(2), "0.20");
    assert.deepEqual(figures.variants.map((v) => [v.variant, v.ended, v.trials]), [["baseline", 2, 4], ["concise", 2, 4]]);
  });

  it("projects_no_cost_until_every_variant_with_trials_left_has_one_priced", () => {
    const frames = stream(started, ended(ref("refund", "baseline", 1), scored("pass", 0.04)));
    const figures = progressFigures(RUN, fold(frames).snapshot(), MATRIX, VERDICT, "exclude");
    assert.equal(figures.costUsd, 0.04);
    assert.equal(figures.projectedUsd, null);
    assert.equal(figures.leftMs, null, "one ended trial is too few to estimate from");
  });

  it("calls_out_every_counted_trial_failing_once_enough_have", () => {
    const failing = (n) => {
      const all = [1, 2].flatMap((r) => MATRIX.tasks.flatMap((t) => MATRIX.variants.map((v) => ref(t, v, r))));
      return progressFigures(RUN, fold(stream(started, ...all.slice(0, n).map((t) => ended(t, scored("fail", 0.01))))).snapshot(), MATRIX, VERDICT, "exclude");
    };
    assert.equal(failing(ALL_FAILING_AFTER - 1).allFailing, false);
    assert.equal(failing(ALL_FAILING_AFTER).allFailing, true);
  });

  it("stops_estimating_and_projects_only_what_has_run_once_stopping", () => {
    const a = ref("refund", "baseline", 1);
    const b = ref("refund", "concise", 1);
    const stop = { reason: null, requested_at: new Date(T0).toISOString() };
    const frames = stream(started, agentStarted(b), ended(a, scored("pass", 0.04)), ended(ref("status", "baseline", 1), scored("pass", 0.02)), ended(ref("status", "concise", 1), scored("pass", 0.01)), { type: "experiment_stopping", stop, in_flight: 1, not_started: 4 });
    const figures = progressFigures(RUN, fold(frames).snapshot(), MATRIX, VERDICT, "exclude");
    assert.equal(figures.leftMs, null);
    assert.equal(figures.agentRunning, 1);
    assert.equal(figures.notStarted, 4);
    assert.equal(figures.projectedUsd?.toFixed(2), "0.07");
  });

  it("reads_how_far_a_stopped_experiment_got_from_its_result", () => {
    const outcomes = [scored("pass", 0.04), scored("fail", 0.02), { status: "stopped", agent: exec("agent"), eval: null }, { status: "not_run" }];
    const trials = [1, 2].flatMap((r) => MATRIX.tasks.flatMap((t) => MATRIX.variants.map((v) => ref(t, v, r))));
    const result = { experiment_id: RUN.workflow_id, experiment_run_id: RUN.run_id, trials: trials.map((trial, i) => ({ trial, outcome: outcomes[Math.min(i, 3)] })), stop: null };
    const closed = { ...RUN, execution_status: "COMPLETED", closed: true, created_at: T0 / 1000, closed_at: T0 / 1000 + 90 };
    const figures = endedFigures(closed, result, MATRIX, VERDICT, "exclude");
    assert.equal(figures.total, 8);
    assert.equal(figures.ended, 3, "a pass, a fail and one cut short ran; five never started");
    assert.equal(figures.notStarted, 5);
    assert.equal(figures.outcomes.stopped, 1);
    assert.deepEqual([figures.passed, figures.counted], [1, 2]);
    assert.equal(figures.elapsedMs, 90_000);
    assert.equal(figures.leftMs, null);
    assert.equal(figures.projectedUsd, figures.costUsd, "nothing more will run");
  });
});
