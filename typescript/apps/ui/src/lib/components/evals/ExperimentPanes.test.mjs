// ABOUTME: Renders the experiment panes on a finished experiment: Results names each agent variant
// with its pass@k and pass^k and links each trial to its session, Diagnostics ranks the checks to
// fix, Cost prices the agent's usage, and each says what it is waiting for while an experiment
// runs or when none is open. The new experiment form renders its tasks from the handler schema, and
// evals' landing explains eval suites and offers eval runs and experiments with their counts.

import assert from "node:assert/strict";
import { render } from "svelte/server";
import { beforeEach, describe, it } from "vitest";

import { evals } from "$lib/state/evalRuns.svelte.ts";
import { experiments } from "$lib/state/experiments.svelte.ts";
import EvalsOverview from "./EvalsOverview.svelte";
import ExperimentOverviewPane from "./ExperimentOverviewPane.svelte";
import ExperimentCostPane from "./ExperimentCostPane.svelte";
import ExperimentDiagnosticsPane from "./ExperimentDiagnosticsPane.svelte";
import ExperimentResultsPane from "./ExperimentResultsPane.svelte";
import NewExperimentDialog from "./NewExperimentDialog.svelte";

const LIMIT = { value: 150, operator: "lte" };
const usage = (cost) => ({
  pricing: "genai-prices 0.1.13",
  models: [{ model: "gpt-5.1", calls: 3, input_tokens: 9000, cached_tokens: 3000, output_tokens: 600, thought_tokens: 0, unreported_calls: 0, cost_usd: cost, price: { provider: "openai", model: "gpt-5.1", rates: "$1.25/input MTok" }, price_error: null }]
});

function trial(task, variant, repetition, words, relevant) {
  const turn = { workflow_id: `agent-experiment/run/${task}-${variant}-${repetition}/agent`, run_id: "r", turn_number: 1 };
  const checks = {
    reply_word_count: { outcome: words <= 150 ? "pass" : "fail", result: { status: "completed", value: words, reasoning: null, error_kind: null }, threshold: LIMIT, error: null },
    reply_relevance: { outcome: relevant ? "pass" : "fail", result: { status: "completed", value: relevant, reasoning: null, error_kind: null }, threshold: null, error: null }
  };
  const verdict = Object.values(checks).some((c) => c.outcome === "fail") ? "fail" : "pass";
  return {
    task_id: task,
    variant_id: variant,
    repetition,
    agent_execution: { workflow_id: turn.workflow_id, run_id: "r" },
    agent_turn: turn,
    agent_error: null,
    eval_execution: null,
    eval_result: { schema_version: 1, source: turn, checks, observations: {}, verdict },
    eval_error: null,
    usage: usage(variant === "baseline" ? 0.02 : 0.012),
    usage_error: null
  };
}

const RUN = {
  workflow_id: "agent-experiment-support",
  run_id: "run-1",
  created_at: Date.now() / 1000 - 60,
  closed_at: Date.now() / 1000,
  execution_status: "COMPLETED",
  closed: true,
  summary: { agent: "SupportAgent", eval_suite: "ReplyQualityEvals", tasks: 2, variants: 2, repetitions: 3 }
};
const trials = [];
for (const task of ["refund-request", "order-status"]) {
  for (const variant of ["baseline", "concise"]) {
    for (const r of [1, 2, 3]) trials.push(trial(task, variant, r, variant === "baseline" && r === 3 ? 180 : 120, !(task === "refund-request" && r === 1)));
  }
}
const DETAIL = { experiment: RUN, input: null, result: { experiment_id: RUN.workflow_id, experiment_run_id: RUN.run_id, trials }, failure: null };

function open(run = RUN, detail = DETAIL) {
  experiments.runs = [run];
  experiments.selected = run.run_id;
  experiments.opened = { [run.run_id]: { detail, readError: null } };
  experiments.k = 2;
}

describe("experiment panes", () => {
  beforeEach(() => {
    experiments.runs = [];
    experiments.selected = null;
    experiments.opened = {};
  });

  it("results_name_each_variant_with_its_estimates_and_link_each_trial_to_its_session", () => {
    open();
    const { body } = render(ExperimentResultsPane);
    assert.match(body, /pass@2/);
    assert.match(body, /pass\^2/);
    assert.match(body, /baseline/);
    assert.match(body, /concise/);
    assert.match(body, /refund-request/);
    assert.match(body, /href="\?v=agents&amp;s=agent-experiment%2Frun%2Frefund-request-baseline-1%2Fagent"/);
  });

  it("each_pane_reads_as_numbered_sections_each_on_its_own_panel", () => {
    open();
    const kickers = (body) => [...body.matchAll(/<span class="number[^"]*">(\d+)<\/span>([^<]+)<\/span>/g)].map((m) => `${m[1]} ${m[2]}`);
    assert.deepEqual(kickers(render(ExperimentResultsPane).body), ["01 Agent variants", "02 As k grows", "03 Tasks × agent variants"]);
    assert.deepEqual(kickers(render(ExperimentDiagnosticsPane).body), ["01 What to fix first", "02 Checks by gain", "03 Failing together", "04 Can you trust the signal", "05 Values against the limit"]);
    assert.deepEqual(kickers(render(ExperimentCostPane).body), ["01 Cost for reliability", "02 Compared with baseline", "03 Cost by agent variant", "04 Models and prices"]);
    assert.match(render(ExperimentResultsPane).body, /<section class="exp-section[^"]*" aria-labelledby="[^"]+-title">[\s\S]*?<div class="panel flush[^"]*">/);
  });

  it("diagnostics_rank_the_checks_to_fix_and_show_values_against_a_limit", () => {
    open();
    const { body } = render(ExperimentDiagnosticsPane);
    assert.match(body, /What to fix first/);
    assert.match(body, /reply_relevance/);
    assert.match(body, /reply_word_count values, baseline/);
    assert.match(body, /limit 150/);
    assert.match(body, /Eval errors[\s\S]*?Skipped[\s\S]*?Pass rate/, "the signal table counts errors and skips apart");
  });

  it("cost_prices_the_agents_usage_and_says_evaluator_cost_is_not_recorded", () => {
    open();
    const { body } = render(ExperimentCostPane);
    assert.match(body, /Agent cost/);
    assert.match(body, /gpt-5\.1/);
    assert.match(body, /openai\/gpt-5\.1/);
    assert.match(body, /Evaluator cost isn't recorded yet/);
    assert.match(body, /genai-prices 0\.1\.13/);
  });

  it("cost_says_why_when_no_trial_recorded_usage", () => {
    const bare = trials.map((t) => ({ ...t, usage: null, usage_error: "The eval suite reported no usage" }));
    open(RUN, { ...DETAIL, result: { ...DETAIL.result, trials: bare } });
    const { body } = render(ExperimentCostPane);
    assert.match(body, /No trial recorded its model usage/);
    assert.match(body, /The eval suite reported no usage/);
  });

  it("a_running_experiment_says_its_trials_arrive_when_every_one_has_finished", () => {
    const running = { ...RUN, execution_status: "RUNNING", closed: false, closed_at: null };
    open(running, { experiment: running, input: null, result: null, failure: null });
    const { body } = render(ExperimentResultsPane);
    assert.match(body, /Running 12 trials\./);
  });

  it("the_experiment_pane_shows_the_run_what_differs_between_variants_and_each_task_while_it_runs", () => {
    const running = { ...RUN, execution_status: "RUNNING", closed: false, closed_at: null };
    const input = {
      agent: "SupportAgent",
      agent_task_queue: "support",
      eval_suite: "ReplyQualityEvals",
      tasks: [{ id: "refund-request", handler: "ask", payload: { text: "Where is my refund?" } }],
      variants: [
        { id: "baseline", start_data: null },
        { id: "terse", start_data: { model: "gpt-5-mini", instructions: "Be brief." } }
      ],
      repetitions: 3,
      max_concurrency: 4,
      trial_timeout_seconds: 300
    };
    open(running, { experiment: running, input, result: null, failure: null });
    const { body } = render(ExperimentOverviewPane);
    assert.doesNotMatch(body, /Running \d+ trials/, "the setup is shown while the experiment runs");
    assert.match(body, /SupportAgent[\s\S]*?support[\s\S]*?ReplyQualityEvals/);
    assert.match(body, /6 trials[\s\S]*?1 task × 2 agent variants × 3 repetitions/);
    assert.match(body, /4 trials[\s\S]*?at a time/);
    assert.match(body, /5 min/);
    assert.match(body, /Model text deltas[\s\S]*?Not streamed/, "off unless the experiment asks");
    assert.match(body, /What differs[\s\S]*?baseline[\s\S]*?terse[\s\S]*?model[\s\S]*?not set[\s\S]*?gpt-5-mini/);
    assert.match(body, /No init data: the agent starts with its defaults/);
    assert.match(body, /refund-request[\s\S]*?sent to[\s\S]*?ask[\s\S]*?Where is my refund\?/);
  });

  it("the_experiment_pane_names_the_experiment_and_switches_the_one_report_beside_it", () => {
    const input = { agent: "SupportAgent", agent_task_queue: "support", eval_suite: "ReplyQualityEvals", tasks: [], variants: [{ id: "baseline", start_data: null }], repetitions: 3, max_concurrency: 4, trial_timeout_seconds: 300 };
    open(RUN, { ...DETAIL, input });
    const picked = [];
    const { body } = render(ExperimentOverviewPane, { props: { report: "experimentDiagnostics", onReport: (report) => picked.push(report) } });
    assert.match(body, /<h2[^>]*>agent-experiment-support<\/h2>/, "the experiment's own header is here, not on a report");
    const reports = [...body.matchAll(/<button type="button" class="report([^"]*)" aria-pressed="(true|false)"[^>]*><span class="report-name[^"]*">([^<]+)<\/span>/g)].map((m) => `${m[3]} ${m[2]}`);
    assert.deepEqual(reports, ["Experiment results false", "Evaluator diagnostics true", "Cost and performance false"]);
    assert.doesNotMatch(render(ExperimentResultsPane).body, /<h2[^>]*>agent-experiment-support/);
  });

  it("the_experiment_pane_says_so_when_the_server_cannot_read_the_input", () => {
    open();
    const { body } = render(ExperimentOverviewPane);
    assert.match(body, /can't read the experiment's input/);
  });

  it("with_none_open_the_pane_offers_a_new_experiment", () => {
    const { body } = render(ExperimentResultsPane, { props: { onNewExperiment: () => {} } });
    assert.match(body, /No experiment open/);
    assert.match(body, /New experiment/);
  });
});

describe("new experiment form", () => {
  it("draws a task's payload from its handler's schema", () => {
    const agent = {
      key: "support",
      workflow_type: "SupportAgent",
      task_queue: "agents",
      label: "Support",
      description: "",
      init_data: null,
      handlers: [{ name: "ask", description: "", input: { title: "TextMessage", type: "object", properties: { text: { title: "Text", type: "string" } }, required: ["text"] } }]
    };
    const suite = { key: "replies", name: "Reply quality", evaluators: [], taskQueue: "evals" };
    const { body } = render(NewExperimentDialog, { props: { agents: [agent], suites: [suite], onClose: () => {} } });
    assert.match(body, /New experiment/);
    assert.match(body, /task-1/);
    assert.match(body, /Text/);
    assert.match(body, /Start experiment/);
  });
});

describe("evals landing", () => {
  it("explains eval suites and offers eval runs and experiments, each with its count", () => {
    evals.suites = [{ key: "replies", retired: false }, { key: "old", retired: true }];
    evals.suitesLoaded = true;
    evals.runs = [];
    evals.loaded = true;
    experiments.runs = [RUN, { ...RUN, run_id: "running", execution_status: "RUNNING", closed: false, closed_at: null }];
    experiments.loaded = true;
    const none = () => {};
    const { body } = render(EvalsOverview, { props: { onSection: none, onNewRun: none, onNewExperiment: none } });
    assert.match(body, /An eval suite scores one finished turn/);
    assert.match(body, /1 suite registered/, "a retired suite is not counted");
    assert.match(body, /Eval runs[\s\S]*?0 runs[\s\S]*?Open eval runs[\s\S]*?New eval run/);
    assert.match(body, /Experiments[\s\S]*?2 experiments, 1 running[\s\S]*?Open experiments[\s\S]*?New experiment/);
  });
});
