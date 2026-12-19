// ABOUTME: Renders the experiment panes on a finished experiment: Results names each agent variant
// with its pass@k and pass^k and links each trial to its session, Diagnostics ranks the checks to
// fix, Cost prices the agent's usage, and each says what it is waiting for while an experiment
// runs or when none is open. While one runs, the experiment pane shows its progress and a stop,
// and Results its trials so far with the running ones; a stopped one says who stopped it. The new experiment form renders its tasks from the handler schema, and
// evals' landing explains eval suites and offers eval runs and experiments with their counts.

import assert from "node:assert/strict";
import { render } from "svelte/server";
import { beforeEach, describe, it } from "vitest";

import { evals } from "$lib/state/evalRuns.svelte.ts";
import { experiments } from "$lib/state/experiments.svelte.ts";
import { ProgressFold } from "$lib/state/experimentProgress.ts";
import EvalsOverview from "./EvalsOverview.svelte";
import ExperimentOverviewPane from "./ExperimentOverviewPane.svelte";
import ExperimentCostPane from "./ExperimentCostPane.svelte";
import ExperimentDiagnosticsPane from "./ExperimentDiagnosticsPane.svelte";
import ExperimentResultsPane from "./ExperimentResultsPane.svelte";
import ExperimentsPane from "./ExperimentsPane.svelte";
import NewExperimentDialog from "./NewExperimentDialog.svelte";

const LIMIT = { value: 150, operator: "lte" };
const usage = (cost) => ({
  pricing: "genai-prices 0.1.13",
  models: [{ model: "gpt-5.1", calls: 3, input_tokens: 9000, cached_tokens: 3000, output_tokens: 600, thought_tokens: 0, unreported_calls: 0, cost_usd: cost, price: { provider: "openai", model: "gpt-5.1", rates: "$1.25/input MTok" }, price_error: null }]
});

function trial(task, variant, repetition, words, relevant) {
  const turn = { workflow_id: `agent-experiment/run/${task}-${variant}-${repetition}/agent`, run_id: "r", turn_number: 1 };
  const checks = {
    reply_word_count: { outcome: words <= 150 ? "pass" : "fail", result: { status: "completed", value: words, reasoning: null, error_kind: null }, criterion: LIMIT, error: null },
    reply_relevance: { outcome: relevant ? "pass" : "fail", result: { status: "completed", value: relevant, reasoning: null, error_kind: null }, criterion: { operator: "custom", name: "is_relevant", description: null }, error: null }
  };
  const verdict = Object.values(checks).some((c) => c.outcome === "fail") ? "fail" : "pass";
  return {
    trial: { index: repetition, task_id: task, variant_id: variant, repetition },
    outcome: {
      status: "scored",
      agent: { workflow_id: turn.workflow_id, run_id: "r" },
      eval: { workflow_id: `${turn.workflow_id}/eval`, run_id: "r" },
      result: { schema_version: 2, source: turn, checks, observations: {}, params: {}, verdict },
      usage: usage(variant === "baseline" ? 0.02 : 0.012),
      usage_error: null
    }
  };
}

const RUN = {
  workflow_id: "agent-experiment-support",
  run_id: "run-1",
  created_at: Date.now() / 1000 - 60,
  closed_at: Date.now() / 1000,
  execution_status: "COMPLETED",
  closed: true,
  summary: { agent: "SupportAgent", eval_suite: "ReplyQualityEvals", tasks: 2, variants: 2, repetitions: 3 },
  stop: null
};
const trials = [];
for (const task of ["refund-request", "order-status"]) {
  for (const variant of ["baseline", "concise"]) {
    for (const r of [1, 2, 3]) trials.push(trial(task, variant, r, variant === "baseline" && r === 3 ? 180 : 120, !(task === "refund-request" && r === 1)));
  }
}
const DETAIL = { experiment: RUN, input: null, result: { experiment_id: RUN.workflow_id, experiment_run_id: RUN.run_id, trials, stop: null }, failure: null };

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

  /* A task's rows in the Tasks × agent variants grid: its <tbody>. */
  const taskBody = (body, task) => {
    const bodies = [...body.matchAll(/<tbody[^>]*>([\s\S]*?)<\/tbody>/g)].map((m) => m[0]);
    return bodies.find((b) => b.includes(`>${task}</span>`));
  };
  /* Each row, without the hydration comments SSR leaves between blocks. */
  const withoutComments = (html) => {
    let stripped = html;
    for (let previous; previous !== stripped; ) {
      previous = stripped;
      stripped = stripped.replace(/<!--[\s\S]*?-->/g, "");
    }
    return stripped;
  };
  const rowsOf = (tbody) => [...withoutComments(tbody).matchAll(/<tr[^>]*>[\s\S]*?<\/tr>/g)].map((m) => m[0]);

  it("results_a_collapsed_task_row_shows_the_criterion_pass_picks_with_a_closed_toggle", () => {
    open();
    experiments.criterion = { kind: "verdict" };
    const tbody = taskBody(render(ExperimentResultsPane).body, "refund-request");
    const rows = rowsOf(tbody);
    assert.equal(rows.length, 1, "one row per task, as before");
    assert.match(rows[0], /<button type="button" class="toggle[^"]*" aria-expanded="false"[^>]*>[\s\S]*?<svg[\s\S]*?<span class="mono task-name[^"]*">refund-request<\/span><\/button>/);
    assert.equal(rows[0].match(/<div class="cell/g)?.length, 2, "a cell per agent variant");
    /* refund-request fails reply_relevance on repetition 1 and baseline runs long on 3... */
    assert.deepEqual([...rows[0].matchAll(/<span class="count[^"]*">([^<]+)<\/span>/g)].map((m) => m[1]), ["1/3", "2/3"]);
    assert.doesNotMatch(tbody, /class="sub/);
    experiments.criterion = { kind: "check", name: "reply_word_count" };
    const words = rowsOf(taskBody(render(ExperimentResultsPane).body, "refund-request"))[0];
    assert.deepEqual([...words.matchAll(/<span class="count[^"]*">([^<]+)<\/span>/g)].map((m) => m[1]), ["2/3", "3/3"], "...and the Pass select picks what it counts");
    experiments.criterion = { kind: "verdict" };
  });

  it("results_an_open_task_shows_a_row_per_criterion_with_the_picked_one_tinted_and_not_repeated", () => {
    open();
    experiments.criterion = { kind: "check", name: "reply_relevance" };
    experiments.openTasks.add("refund-request");
    const body = render(ExperimentResultsPane).body;
    const rows = rowsOf(taskBody(body, "refund-request"));
    assert.match(rows[0], /<tr class="task-head[^"]*"><th scope="rowgroup" colspan="3"[^>]*><button type="button" class="toggle[^"]*" aria-expanded="true"/, "the task's own row heads its sub-rows");
    assert.doesNotMatch(rows[0], /<td/, "with no cells of its own");
    const subs = rows.filter((r) => /<tr class="sub(?! obs)/.test(r));
    const label = (r) => r.match(/<button type="button" class="pick[^"]*"[^>]*>(?:<span class="mono[^"]*">)?([^<]+)/)[1];
    assert.deepEqual(subs.map(label), ["Suite verdict", "reply_word_count", "reply_relevance"]);
    assert.deepEqual(subs.map((r) => /<tr class="sub selected/.test(r)), [false, false, true], "only the picked criterion is tinted");
    assert.deepEqual(subs.map((r) => r.match(/aria-pressed="(true|false)"/)[1]), ["false", "false", "true"]);
    assert.ok(subs.every((r) => r.match(/<div class="cell/g)?.length === 2), "each sub-row has a cell per agent variant");
    assert.deepEqual(subs.map((r) => [...r.matchAll(/<span class="count[^"]*">([^<]+)<\/span>/g)].map((m) => m[1]).join(" ")), ["1/3 2/3", "2/3 3/3", "2/3 2/3"]);
    assert.equal(rows.filter((r) => /<div class="cell/.test(r)).length, 3, "no row repeats the picked criterion's cells");
    assert.match(subs[2], /href="\?v=agents&amp;s=agent-experiment%2Frun%2Frefund-request-baseline-1%2Fagent"/, "the sub-rows' dots still open their sessions");
    assert.equal(rowsOf(taskBody(body, "order-status")).length, 1, "another task stays closed");
    assert.match(body, /A task's row opens to show every evaluator/);
    experiments.criterion = { kind: "verdict" };
  });

  it("each_pane_reads_as_numbered_sections_each_on_its_own_panel", () => {
    open();
    const kickers = (body) => [...body.matchAll(/<span class="number[^"]*">(\d+)<\/span>([^<]+)<\/span>/g)].map((m) => `${m[1]} ${m[2]}`);
    assert.deepEqual(kickers(render(ExperimentResultsPane).body), ["01 Agent variants", "02 As k grows", "03 Tasks × agent variants"]);
    assert.deepEqual(kickers(render(ExperimentDiagnosticsPane).body), ["01 What to fix first: fixed in order", "02 Checks by gain: each fixed alone", "03 Failing together", "04 Can you trust the signal", "05 Values against the limit"]);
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
    assert.match(body, /Pass rate[\s\S]*?Near limit[\s\S]*?Eval errors[\s\S]*?Skipped/, "the signal table counts errors and skips apart, last");
  });

  it("diagnostics_label_each_waterfall_bar_in_its_own_column_and_name_every_check_in_a_key", () => {
    open();
    const { body } = render(ExperimentDiagnosticsPane);
    const axis = body.match(/<ol class="axis(?: [^"]*)?" style="grid-template-columns: repeat\((\d+), minmax\(0, 1fr\)\);[^"]*"[^>]*>([\s\S]*?)<\/ol>/);
    assert.ok(axis, "the bar labels render as an HTML grid under the chart, not as SVG text");
    const marks = [...axis[2].matchAll(/<li class="mark[^"]*" title="([^"]+)">([^<]+)<\/li>/g)].map((m) => [m[1], m[2]]);
    assert.equal(marks.length, Number(axis[1]), "one column per bar");
    assert.deepEqual(marks.at(0), ["Observed", "Observed"]);
    assert.deepEqual(marks.at(-1), ["All fixed", "All fixed"]);
    const checks = marks.slice(1, -1);
    assert.deepEqual(checks.map(([name]) => name).sort(), ["reply_relevance", "reply_word_count"]);
    assert.deepEqual(checks.map(([, mark]) => mark), checks.map((_, i) => String(i + 1)), "a check's bar is labelled by its number in the key");
    const key = body.match(/<ol class="key(?: [^"]*)?"[^>]*>([\s\S]*?)<\/ol>/);
    assert.ok(key, "the checks are named in a key under the chart");
    const named = [...key[1].matchAll(/<span class="key-mark[^"]*">(\d+)<\/span>\s*<span class="key-name[^"]*" title="([^"]+)">([^<]+)<\/span>/g)].map((m) => [m[1], m[2], m[3]]);
    assert.deepEqual(named, checks.map(([name, mark]) => [mark, name, name]));
    assert.doesNotMatch(body, /<text class="label"/);
  });

  it("cost_prices_the_agents_usage_and_says_evaluator_cost_is_not_recorded", () => {
    open();
    const { body } = render(ExperimentCostPane);
    assert.match(body, /Agent cost/);
    assert.match(body, /gpt-5\.1/);
    assert.match(body, /openai\/gpt-5\.1/);
    assert.match(body, /Evaluator cost isn't recorded yet/);
    assert.match(body, /genai-prices 0\.1\.13/);
    /* Cells a narrow column would clip keep their breakdown in a tip, not on a second long line. */
    assert.match(body, /title="[^"]+ in · [^"]+ cached · [^"]+ out"/, "a token breakdown is its total's tip");
    assert.match(body, /title="Mean [^"]+ · p50 [^"]+ · p90 [^"]+"/, "the cost percentiles are its tip");
    assert.doesNotMatch(body, />[^<]* in · [^<]* cached · [^<]* out</, "no long breakdown line in a cell");
  });

  it("cost_marks_a_total_that_estimates_a_trial_with_no_reported_usage", () => {
    open();
    assert.doesNotMatch(render(ExperimentCostPane).body, /class="estimate/, "every trial reported its usage");
    const [first, ...rest] = DETAIL.result.trials;
    open(RUN, { ...DETAIL, result: { ...DETAIL.result, trials: [{ ...first, outcome: { ...first.outcome, usage: null, usage_error: "The eval suite reported no usage" } }, ...rest] } });
    const { body } = render(ExperimentCostPane);
    assert.equal(body.match(/<span class="estimate[^"]*" aria-label="estimated">\*<\/span><\/span>/g)?.length, 1, "only that variant's total");
    assert.match(body, /title="Includes 1 trial with no reported usage, each estimated at this agent variant's average of \$[\d.]+ per trial"/);
    assert.match(body, /A total that includes trials with no reported usage/);
  });

  it("cost_says_why_when_no_trial_recorded_usage", () => {
    const bare = trials.map((t) => ({ ...t, outcome: { ...t.outcome, usage: null, usage_error: "The eval suite reported no usage" } }));
    open(RUN, { ...DETAIL, result: { ...DETAIL.result, trials: bare } });
    const { body } = render(ExperimentCostPane);
    assert.match(body, /No trial recorded its model usage/);
    assert.match(body, /The eval suite reported no usage/);
  });

  it("a_running_experiment_with_no_trial_ended_says_its_results_fill_in_as_trials_end", () => {
    const running = { ...RUN, execution_status: "RUNNING", closed: false, closed_at: null };
    open(running, { experiment: running, input: null, result: null, failure: null });
    const { body } = render(ExperimentResultsPane);
    assert.match(body, /Running 12 trials\.[\s\S]*?Its results fill in here as trials end\./);
  });

  /* A running experiment whose stream has said: six trials ended, every one failing the verdict,
     order-status's second repetition running (one agent, one eval suite), the third repetition
     not started. */
  const LIVE_INPUT = {
    agent: "SupportAgent",
    agent_task_queue: "support",
    eval_suite: "ReplyQualityEvals",
    tasks: [{ id: "refund-request", handler: "ask", payload: {} }, { id: "order-status", handler: "ask", payload: {} }],
    variants: [{ id: "baseline", start_data: null }, { id: "concise", start_data: null }],
    repetitions: 3,
    max_concurrency: 4,
    trial_timeout_seconds: 300
  };
  function openLive(extra = []) {
    const running = { ...RUN, execution_status: "RUNNING", closed: false, closed_at: null };
    open(running, { experiment: running, input: LIVE_INPUT, result: null, failure: null });
    const failing = trials.filter((t) => t.trial.repetition === 1 || (t.trial.repetition === 2 && t.trial.task_id === "refund-request")).map((t, i) => ({ ...t, trial: { ...t.trial, index: i + 1 } }));
    const second = failing.filter((t) => t.trial.task_id === "order-status");
    const at = (n) => new Date(Date.UTC(2026, 11, 17, 10, 0, n)).toISOString();
    const frames = [
      { type: "experiment_started", trials: 12, max_concurrency: 4 },
      ...failing.map((t) => ({ type: "trial_ended", trial: t.trial, outcome: { ...t.outcome, result: { ...t.outcome.result, verdict: "fail" } } })),
      ...second.map((t) => ({ type: "trial_agent_started", trial: { ...t.trial, repetition: 2 }, agent_execution: { workflow_id: `agent-live-${t.trial.variant_id}`, run_id: "r" } })),
      { type: "trial_eval_started", trial: { ...second[0].trial, repetition: 2 }, eval_execution: { workflow_id: "eval", run_id: "r" } },
      ...extra
    ].map((event, i) => ({ ...event, timestamp: at(i * 10), resume_offset: i + 1 }));
    const fold = new ProgressFold();
    for (const frame of frames) fold.apply(frame);
    experiments.progress = { [running.run_id]: fold.snapshot() };
  }

  it("the_experiment_pane_shows_a_running_experiments_progress_and_offers_its_stop", () => {
    openLive();
    const { body } = render(ExperimentOverviewPane);
    assert.match(body, /Stop experiment/);
    assert.match(body, /6 of 12 trials ended, 2 running, 4 not started/);
    assert.match(body, /Passing so far[\s\S]*?Time left[\s\S]*?Cost so far[\s\S]*?Projected cost/);
    assert.match(body, /None of the 6 counted trials so far passed/, "every trial failing is called out");
    assert.match(body, /baseline[\s\S]*?3\/6[\s\S]*?concise[\s\S]*?3\/6/, "each agent variant's trials ended of its six");
    assert.match(body, /03<\/span>Run/, "the setup follows the two progress sections");
    experiments.progress = {};
  });

  it("the_experiment_pane_says_a_stopping_experiment_is_stopping_and_offers_no_second_stop", () => {
    openLive([{ type: "experiment_stopping", stop: { reason: "Every trial *fails*", requested_at: new Date().toISOString() }, in_flight: 2, not_started: 4 }]);
    const { body } = render(ExperimentOverviewPane);
    assert.match(body, /Stopping…/);
    assert.match(body, /Asked to stop[\s\S]*?<q>Every trial fails<\/q>/, "the reason as plain text");
    assert.match(body, /Stopping: 2 trials still settling, 4 trials won't start/);
    assert.doesNotMatch(body, /Stop experiment/);
    experiments.progress = {};
  });

  it("results_show_a_running_experiments_ended_trials_and_its_running_ones", () => {
    openLive();
    const { body } = render(ExperimentResultsPane);
    assert.match(body, /Partial results: 6 of 12 trials have ended/);
    assert.match(body, /Repetition 2: agent running\. Open its session\./);
    assert.match(body, /href="\?v=agents&amp;s=agent-live-concise"/, "a running trial links to its live session");
    assert.match(body, /Repetition 2: eval suite running/);
    assert.match(body, /Repetition 3: not started/);
    experiments.progress = {};
  });

  it("the_experiment_pane_shows_how_far_a_stopped_experiment_got_and_what_it_cost", () => {
    const stopped = { ...RUN, stop: { reason: "budget", requested_at: new Date().toISOString() } };
    const cut = trials.map((t) =>
      t.trial.repetition === 2 && t.trial.task_id === "order-status" ? { ...t, outcome: { status: "stopped", agent: t.outcome.agent, eval: null } } : t.trial.repetition === 3 ? { ...t, outcome: { status: "not_run" } } : t
    );
    open(stopped, { ...DETAIL, experiment: stopped, input: LIVE_INPUT, result: { ...DETAIL.result, trials: cut } });
    const { body } = render(ExperimentOverviewPane);
    assert.match(body, /8 of 12 trials ran before it stopped, 2 of them cut short; 4 never started/);
    assert.match(body, /Passed[\s\S]*?Ran for[\s\S]*?Cost/);
    assert.match(body, /Not run <span class="n[^"]*">4<\/span>/);
    const minis = [...body.matchAll(/<span class="mini[^"]*" role="img" aria-label="([^"]*)"/g)].map((m) => m[1]);
    assert.equal(minis.length, 2, "a bar for each agent variant");
    for (const label of minis) assert.match(label, /1 stopped, 2 not run$/, "each with the overall bar's parts, for that variant alone");
    assert.doesNotMatch(body, /Projected|Time left|None of the/, "nothing is left to estimate or stop");
    assert.match(body, /03<\/span>Run/);
  });

  it("the_experiment_pane_sums_up_a_completed_experiment", () => {
    open(RUN, { ...DETAIL, input: LIVE_INPUT });
    const { body } = render(ExperimentOverviewPane);
    assert.match(body, /All 12 trials ran/);
    assert.match(body, /Ran for[\s\S]*?1m 00s/);
    assert.doesNotMatch(body, /Stop experiment/);
  });

  it("a_stopped_experiment_is_listed_and_named_as_stopped_with_its_reason", () => {
    const stopped = { ...RUN, stop: { reason: "budget", requested_at: new Date().toISOString() } };
    open(stopped, { ...DETAIL, experiment: stopped, input: LIVE_INPUT });
    assert.match(render(ExperimentsPane).body, /Stopped/);
    const { body } = render(ExperimentOverviewPane);
    assert.match(body, /Stopped[\s\S]*?Stopped just now[\s\S]*?<q>budget<\/q>/);
    assert.doesNotMatch(body, /Stop experiment/);
  });

  it("renders dataset run results when the input omits inline tasks", () => {
    const input = {
      agent: "SupportAgent",
      agent_task_queue: "support",
      default_eval_suite: null,
      variants: [{ id: "baseline" }, { id: "concise" }],
      repetitions: 3,
      max_concurrency: 4,
      trial_timeout_seconds: 300
    };
    open(RUN, { ...DETAIL, input });
    assert.match(render(ExperimentOverviewPane).body, /2 tasks/);
    assert.match(render(ExperimentResultsPane).body, /refund-request/);
  });

  it("the_experiment_pane_shows_the_run_what_differs_between_variants_and_each_task_while_it_runs", () => {
    const running = { ...RUN, execution_status: "RUNNING", closed: false, closed_at: null };
    const input = {
      agent: "SupportAgent",
      agent_task_queue: "support",
      default_eval_suite: "ReplyQualityEvals",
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
    const input = { agent: "SupportAgent", agent_task_queue: "support", default_eval_suite: "ReplyQualityEvals", tasks: [], variants: [{ id: "baseline", start_data: null }], repetitions: 3, max_concurrency: 4, trial_timeout_seconds: 300 };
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
