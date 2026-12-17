// ABOUTME: Asserts how an experiment's trials read as statistics: the pass@k and pass^k
// estimators, which trials count under each eval-error policy, the recount that ranks which check
// to fix first, how checks fail together, each check's health, and each agent variant's cost and
// place on the cost-for-reliability frontier.

import assert from "node:assert/strict";
import { describe, it } from "vitest";

import {
  cellsByCriterion,
  cellsOf,
  checkHealth,
  checksOf,
  choose,
  criteriaOf,
  criterionKey,
  diagnosticsOf,
  dominatedBy,
  matrixOf,
  modelTotals,
  outcomeOf,
  passAtK,
  passHatK,
  variantCosts,
  variantDifferences,
  variantScores
} from "./experimentStats";

const check = (outcome, value = null, threshold = null) => ({
  outcome,
  result:
    outcome === "error"
      ? { status: "error", value: null, reasoning: "boom", error_kind: "execution" }
      : outcome === "skipped"
        ? { status: "skipped", value: null, reasoning: "No reply", error_kind: null }
        : { status: "completed", value, reasoning: null, error_kind: null },
  criterion: threshold ?? { operator: "custom", name: "test", description: null },
  error: null
});

/** A trial: `checks` maps names to outcomes ("pass" | "fail" | "error"); "agent" or "eval" make it
    an agent or eval error. */
function trial(task, variant, repetition, spec, usage = null) {
  const ref = { index: repetition, task_id: task, variant_id: variant, repetition };
  const agent = { workflow_id: `${task}-${variant}-${repetition}`, run_id: "r" };
  const evaluation = { workflow_id: `${task}-${variant}-${repetition}/eval`, run_id: "r" };
  if (spec === "agent") return { trial: ref, outcome: { status: "agent_failed", agent, error: "AgentFailed" } };
  if (spec === "eval") return { trial: ref, outcome: { status: "eval_failed", agent, eval: evaluation, error: "Timed out" } };
  if (spec === "stopped") return { trial: ref, outcome: { status: "stopped", agent, eval: null } };
  if (spec === "not_run") return { trial: ref, outcome: { status: "not_run" } };
  const turn = { ...agent, turn_number: 1 };
  const checks = Object.fromEntries(Object.entries(spec).map(([name, o]) => [name, typeof o === "string" ? check(o) : o]));
  const outcomes = Object.values(checks).map((c) => c.outcome);
  const verdict = outcomes.includes("fail") ? "fail" : outcomes.includes("error") ? "incomplete" : "pass";
  const result = { schema_version: 2, source: turn, checks, observations: {}, params: {}, verdict };
  return { trial: ref, outcome: { status: "scored", agent, eval: evaluation, result, usage, usage_error: usage ? null : "The eval suite reported no usage" } };
}

const experiment = (trials) => ({ experiment_id: "x", experiment_run_id: "r", trials, stop: null });
const VERDICT = { criterion: { kind: "verdict" }, policy: "exclude" };

describe("estimators", () => {
  it("pass_at_k_and_pass_hat_k_match_the_combinatorial_definitions", () => {
    assert.equal(choose(5, 2), 10);
    // 10 trials, 7 passing, k = 3.
    assert.ok(Math.abs(passAtK(10, 7, 3) - (1 - choose(3, 3) / choose(10, 3))) < 1e-12);
    assert.ok(Math.abs(passHatK(10, 7, 3) - choose(7, 3) / choose(10, 3)) < 1e-12);
    assert.equal(passAtK(10, 0, 3), 0);
    assert.equal(passHatK(10, 10, 3), 1);
  });

  it("an_estimate_needs_at_least_k_counted_trials", () => {
    assert.equal(passAtK(2, 2, 3), null);
    assert.equal(passHatK(2, 2, 3), null);
  });
});

describe("outcomes", () => {
  it("an_agent_error_is_a_fail_and_an_eval_error_is_left_out_or_failed_by_policy", () => {
    const result = experiment([trial("t", "v", 1, { a: "pass" }), trial("t", "v", 2, "agent"), trial("t", "v", 3, "eval"), trial("t", "v", 4, { a: "error" })]);
    const matrix = matrixOf(result, null);
    const [[excluded]] = cellsOf(result, matrix, VERDICT);
    assert.deepEqual(excluded.outcomes, ["pass", "agentError", "evalError", "evalError"]);
    assert.equal(excluded.n, 2);
    assert.equal(excluded.c, 1);
    const [[failed]] = cellsOf(result, matrix, { ...VERDICT, policy: "fail" });
    assert.equal(failed.n, 4);
    assert.equal(failed.c, 1);
  });

  it("a_stopped_or_unrun_trial_is_never_counted_whatever_the_policy", () => {
    const result = experiment([trial("t", "v", 1, { a: "pass" }), trial("t", "v", 2, "stopped"), trial("t", "v", 3, "not_run")]);
    const matrix = matrixOf(result, null);
    for (const policy of ["exclude", "fail"]) {
      const [[cell]] = cellsOf(result, matrix, { ...VERDICT, policy });
      assert.deepEqual(cell.outcomes, ["pass", "stopped", "notRun"]);
      assert.equal(cell.n, 1);
      assert.equal(cell.c, 1);
    }
  });

  it("a_check_criterion_reads_only_that_checks_outcome", () => {
    const t = trial("t", "v", 1, { a: "pass", b: "fail" });
    assert.equal(outcomeOf(t, { kind: "verdict" }), "fail");
    assert.equal(outcomeOf(t, { kind: "check", name: "a" }), "pass");
    assert.equal(outcomeOf(t, { kind: "check", name: "missing" }), "evalError");
  });
});

describe("every criterion", () => {
  it("lists_the_verdict_then_each_check_and_counts_each_by_the_same_policy", () => {
    const criteria = criteriaOf(["a", "b"]);
    assert.deepEqual(criteria.map(criterionKey), ["verdict", "check:a", "check:b"]);
    assert.equal(criterionKey({ kind: "check", name: "a" }), criterionKey(criteria[1]));
    const result = experiment([trial("t", "v", 1, { a: "pass", b: "fail" }), trial("t", "v", 2, { a: "pass", b: "error" }), trial("t", "v", 3, "agent")]);
    const matrix = matrixOf(result, null);
    const read = (policy) => cellsByCriterion(result, matrix, criteria, policy).map(({ cells: [[cell]] }) => `${cell.c}/${cell.n}`);
    assert.deepEqual(read("exclude"), ["0/2", "2/3", "0/2"], "the verdict's and b's eval errors are left out of n");
    assert.deepEqual(read("fail"), ["0/3", "2/3", "0/3"]);
  });
});

describe("variant scores", () => {
  it("a_variant_scores_the_mean_of_its_task_estimates_skipping_tasks_short_of_k", () => {
    const result = experiment([
      trial("t1", "v", 1, { a: "pass" }),
      trial("t1", "v", 2, { a: "pass" }),
      trial("t2", "v", 1, { a: "pass" }),
      trial("t2", "v", 2, { a: "fail" }),
      trial("t3", "v", 1, { a: "pass" }),
      trial("t3", "v", 2, "eval")
    ]);
    const matrix = matrixOf(result, null);
    const [score] = variantScores(cellsOf(result, matrix, VERDICT), matrix, 2);
    // k = 1: t1 1, t2 0.5, t3 1 → 2.5 / 3.
    assert.ok(Math.abs(score.atK[0] - 2.5 / 3) < 1e-12);
    // k = 2: t3 counts one trial and is skipped; t1 pass^2 = 1, t2 pass^2 = 0.
    assert.equal(score.hatK[1], 0.5);
    assert.equal(score.atK[1], 1);
    assert.equal(score.evalErrors, 1);
  });

  it("the_matrix_keeps_the_inputs_order", () => {
    const result = experiment([trial("b", "y", 1, { a: "pass" }), trial("a", "x", 1, { a: "pass" })]);
    const input = { agent: "A", agent_task_queue: "q", eval_suite: "S", tasks: [{ id: "a" }, { id: "b" }], variants: [{ id: "x" }, { id: "y" }], repetitions: 1, max_concurrency: 1, trial_timeout_seconds: 1 };
    assert.deepEqual(matrixOf(result, input), { tasks: ["a", "b"], variants: ["x", "y"], repetitions: 1 });
    assert.deepEqual(matrixOf(result, null).tasks, ["b", "a"]);
  });
});

describe("diagnostics", () => {
  const result = experiment([
    trial("t1", "v", 1, { a: "fail", b: "pass" }),
    trial("t1", "v", 2, { a: "fail", b: "fail" }),
    trial("t1", "v", 3, { a: "pass", b: "pass" }),
    trial("t2", "v", 1, { a: "pass", b: "fail" }),
    trial("t2", "v", 2, { a: "pass", b: "pass" }),
    trial("t2", "v", 3, "agent")
  ]);
  const matrix = matrixOf(result, null);
  const diag = diagnosticsOf(result, matrix, "v", checksOf(result), 1, "exclude", 50);

  it("fixing_a_check_recounts_its_failures_as_passes", () => {
    // Observed pass^1: t1 1/3, t2 1/3.
    assert.ok(Math.abs(diag.observed - 1 / 3) < 1e-12);
    const a = diag.fixes.find((f) => f.check === "a");
    // a fixed: t1 trial 1 passes (b passed) → t1 2/3; t2 unchanged → gain 1/6.
    assert.ok(Math.abs(a.gain - 1 / 6) < 1e-12);
    // Every check fixed still leaves the agent error lost: t1 1, t2 2/3.
    assert.ok(Math.abs(diag.steps.at(-1).to - 5 / 6) < 1e-12);
  });

  it("credit_splits_a_failed_trial_among_its_failing_checks_and_agent_errors_are_lost", () => {
    const a = diag.fixes.find((f) => f.check === "a");
    const b = diag.fixes.find((f) => f.check === "b");
    assert.equal(a.sole, 1);
    assert.equal(b.sole, 1);
    assert.equal(a.credit, 1.5);
    assert.equal(b.credit, 1.5);
    assert.equal(diag.lost, 1);
    assert.equal(diag.failedTrials, 4);
    assert.equal(a.credit + b.credit + diag.lost, diag.failedTrials);
  });

  it("combinations_count_each_set_of_checks_that_failed_together", () => {
    assert.deepEqual(
      diag.combos.map((c) => [c.checks.join("+"), c.trials]),
      [["a", 1], ["b", 1], ["a+b", 1]]
    );
  });

  it("the_bootstrap_is_seeded_so_a_page_draws_the_same_intervals", () => {
    const again = diagnosticsOf(result, matrix, "v", checksOf(result), 1, "exclude", 50);
    assert.deepEqual(again.observedInterval, diag.observedInterval);
    assert.ok(diag.observedInterval.low <= diag.observed && diag.observed <= diag.observedInterval.high);
  });
});

describe("check health", () => {
  it("reports_errors_and_skips_apart_pass_rate_spread_and_values_near_the_limit", () => {
    const limit = { value: 100, operator: "lte" };
    const result = experiment([
      trial("t", "x", 1, { words: check("pass", 95, limit) }),
      trial("t", "x", 2, { words: check("pass", 40, limit) }),
      trial("t", "y", 1, { words: check("fail", 120, limit) }),
      trial("t", "y", 2, { words: check("error") }),
      trial("t", "y", 3, { words: check("skipped") })
    ]);
    const [health] = checkHealth(result, matrixOf(result, null), ["words"]);
    assert.equal(health.errors, 1, "a skip is not an error");
    assert.equal(health.skips, 1);
    assert.equal(health.ran, 5);
    assert.equal(health.passRate, 2 / 3);
    assert.equal(health.spread, 1);
    assert.equal(health.limit, 100);
    // Within ±10 of 100: only 95.
    assert.equal(health.nearShare, 1 / 3);
  });
  it("omits threshold diagnostics when tasks use different limits", () => {
    const result = experiment([
      trial("short", "v", 1, { words: check("pass", 40, { value: 40, operator: "lte" }) }),
      trial("long", "v", 1, { words: check("pass", 70, { value: 100, operator: "lte" }) })
    ]);
    const [health] = checkHealth(result, matrixOf(result, null), ["words"]);
    assert.equal(health.limit, null);
    assert.equal(health.nearShare, null);
  });
});

describe("cost", () => {
  const usage = (cost, input = 1000, cached = 400, output = 100) => ({
    pricing: "genai-prices 0.1.13",
    models: [{ model: "m", calls: 2, input_tokens: input, cached_tokens: cached, output_tokens: output, thought_tokens: 0, unreported_calls: 0, cost_usd: cost, price: { provider: "p", model: "m", rates: "$1/input MTok" }, price_error: null }]
  });

  it("a_trial_without_usage_counts_at_its_variants_mean_and_failed_trials_are_split_out", () => {
    const result = experiment([trial("t", "v", 1, { a: "pass" }, usage(0.01)), trial("t", "v", 2, { a: "fail" }, usage(0.03)), trial("t", "v", 3, { a: "pass" }, null)]);
    const [cost] = variantCosts(result, matrixOf(result, null), { kind: "verdict" });
    assert.equal(cost.measured, 2);
    assert.ok(Math.abs(cost.meanUsd - 0.02) < 1e-12);
    assert.ok(Math.abs(cost.totalUsd - 0.06) < 1e-12);
    assert.ok(Math.abs(cost.failedUsd - 0.03) < 1e-12);
    assert.ok(Math.abs(cost.perPassUsd - 0.03) < 1e-12);
    assert.equal(cost.input, 600);
    assert.equal(cost.cached, 400);
  });

  it("a_stopped_trial_costs_its_variants_mean_and_an_unrun_one_costs_nothing", () => {
    const result = experiment([
      trial("t", "v", 1, { a: "pass" }, usage(0.01)),
      trial("t", "v", 2, { a: "fail" }, usage(0.03)),
      trial("t", "v", 3, "stopped"),
      trial("t", "v", 4, "not_run")
    ]);
    const [cost] = variantCosts(result, matrixOf(result, null), { kind: "verdict" });
    assert.equal(cost.measured, 2);
    assert.ok(Math.abs(cost.totalUsd - 0.06) < 1e-12);
  });

  it("an_unpriced_variant_has_no_cost_but_keeps_its_tokens", () => {
    const result = experiment([trial("t", "v", 1, { a: "pass" }, usage(null))]);
    const [cost] = variantCosts(result, matrixOf(result, null), { kind: "verdict" });
    assert.equal(cost.meanUsd, null);
    assert.equal(cost.totalUsd, null);
    assert.equal(cost.output, 100);
    assert.equal(modelTotals(result)[0].costUsd, null);
  });

  it("a_variant_is_dominated_when_another_costs_no_more_and_scores_at_least_as_high", () => {
    assert.deepEqual(
      dominatedBy([
        { cost: 1, score: 0.5 },
        { cost: 2, score: 0.4 },
        { cost: 3, score: 0.9 },
        { cost: null, score: 0.9 }
      ]),
      [-1, 0, -1, -1]
    );
  });
});

describe("variant differences", () => {
  it("lists_only_the_init_data_keys_whose_values_differ_in_the_order_variants_set_them", () => {
    const diffs = variantDifferences([
      { id: "baseline", start_data: null },
      { id: "mini", start_data: { model: "gpt-5-mini", instructions: "Be brief.", tools: ["search"] } },
      { id: "full", start_data: { model: "gpt-5", instructions: "Be brief.", tools: ["search"] } }
    ]);
    assert.deepEqual(diffs.map((d) => d.key), ["model", "instructions", "tools"], "a variant without init data sets none of them");
    assert.deepEqual(diffs[0].values, [undefined, "gpt-5-mini", "gpt-5"]);
    const same = variantDifferences([
      { id: "a", start_data: { model: "m", tools: ["x"] } },
      { id: "b", start_data: { model: "n", tools: ["x"] } }
    ]);
    assert.deepEqual(same.map((d) => d.key), ["model"], "an equal value, an array included, is not a difference");
    assert.deepEqual(variantDifferences([{ id: "only", start_data: { model: "m" } }]), []);
  });
});
