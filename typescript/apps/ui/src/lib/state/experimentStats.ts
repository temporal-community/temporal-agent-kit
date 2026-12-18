// An experiment's trials read as statistics: pass@k and pass^k per task and agent variant, which
// checks to fix first, how checks fail together, how far each evaluator's signal can be trusted,
// and what each agent variant costs. Pure, so it can be tested without a DOM. Nothing here knows
// an evaluator, task or agent variant by name.

import type { AgentExperimentInput, AgentExperimentResult, AgentVariant, ExperimentTrialResult, ModelUsage, TrialScored, TrialUsage } from "$lib/api/types";

/** What counts as a trial's pass: the suite's verdict, or one check's outcome. */
export type PassCriterion = { kind: "verdict" } | { kind: "check"; name: string };

/** What a trial without a usable outcome does to the counts: an eval error is harness noise, left
    out of n, or a fail. An agent error is always a fail: the agent did not finish the task. A trial
    the experiment stopped, or never ran, is never counted. */
export type EvalErrorPolicy = "exclude" | "fail";

export type Outcome = "pass" | "fail" | "agentError" | "evalError" | "stopped" | "notRun";

export interface Options {
  criterion: PassCriterion;
  policy: EvalErrorPolicy;
}

/** A trial's outcome under `criterion`. */
export function outcomeOf(trial: ExperimentTrialResult, criterion: PassCriterion): Outcome {
  const outcome = trial.outcome;
  switch (outcome.status) {
    case "agent_failed":
      return "agentError";
    case "eval_failed":
      return "evalError";
    case "stopped":
      return "stopped";
    case "not_run":
      return "notRun";
  }
  const result = outcome.result;
  if (criterion.kind === "verdict") {
    if (result.verdict === "pass") return "pass";
    if (result.verdict === "fail") return "fail";
    return "evalError";
  }
  const check = result.checks[criterion.name];
  if (!check) return "evalError";
  if (check.outcome === "pass") return "pass";
  if (check.outcome === "fail") return "fail";
  return "evalError";
}

const counted = (outcome: Outcome, policy: EvalErrorPolicy) =>
  outcome !== "stopped" && outcome !== "notRun" && (outcome !== "evalError" || policy === "fail");

/** The trial's outcome when the suite scored it; null otherwise. */
export const scoredOf = (trial: ExperimentTrialResult): TrialScored | null => (trial.outcome.status === "scored" ? trial.outcome : null);

/** The trial's priced model usage; null when it was not scored or could not be priced. */
export const usageOf = (trial: ExperimentTrialResult): TrialUsage | null => scoredOf(trial)?.usage ?? null;

/** n choose r, as a float: exact enough for the repetitions an experiment runs. */
export function choose(n: number, r: number): number {
  if (r < 0 || r > n) return 0;
  let x = 1;
  for (let i = 1; i <= r; i++) x = (x * (n - r + i)) / i;
  return x;
}

/** The unbiased chance that at least one of k trials drawn from n, c of them passing, passes;
    null when fewer than k were counted. */
export function passAtK(n: number, c: number, k: number): number | null {
  return n < k ? null : 1 - choose(n - c, k) / choose(n, k);
}

/** The unbiased chance that all k trials drawn from n, c of them passing, pass; null when fewer
    than k were counted. */
export function passHatK(n: number, c: number, k: number): number | null {
  return n < k ? null : choose(c, k) / choose(n, k);
}

/** The unweighted mean of the values that exist; null when none does. */
export function meanOf(values: (number | null)[]): number | null {
  const xs = values.filter((v): v is number => v !== null);
  return xs.length ? xs.reduce((s, v) => s + v, 0) / xs.length : null;
}

/** The ids an experiment ran, in its own order: from its input when it was read, else in the
    order the trials name them (which is the input's order too). */
export interface Matrix {
  tasks: string[];
  variants: string[];
  repetitions: number;
}

export function experimentTasks(input: AgentExperimentInput) {
  return input.dataset?.tasks ?? input.tasks ?? [];
}

export function matrixOf(result: AgentExperimentResult, input: AgentExperimentInput | null): Matrix {
  if (input) return inputMatrix(input);
  const uniq = (ids: string[]) => [...new Set(ids)];
  return {
    tasks: uniq(result.trials.map((t) => t.trial.task_id)),
    variants: uniq(result.trials.map((t) => t.trial.variant_id)),
    repetitions: Math.max(0, ...result.trials.map((t) => t.trial.repetition))
  };
}

/** The matrix an experiment's input asks for. */
export const inputMatrix = (input: AgentExperimentInput): Matrix => ({
  tasks: experimentTasks(input).map((t) => t.id),
  variants: input.variants.map((v) => v.id),
  repetitions: input.repetitions
});

/** The checks the trials' results report, in the suite's order. */
export function checksOf(result: AgentExperimentResult): string[] {
  const names: string[] = [];
  for (const trial of result.trials) {
    for (const name of Object.keys(scoredOf(trial)?.result.checks ?? {})) if (!names.includes(name)) names.push(name);
  }
  return names;
}

/** One task under one agent variant: its trials' outcomes in repetition order, and the counts. */
export interface Cell {
  task: string;
  variant: string;
  outcomes: Outcome[];
  /** Trials counted under the policy. */
  n: number;
  /** Counted trials that passed. */
  c: number;
}

export function cellsOf(result: AgentExperimentResult, matrix: Matrix, options: Options): Cell[][] {
  const byKey = new Map<string, ExperimentTrialResult[]>();
  for (const trial of result.trials) {
    const key = `${trial.trial.task_id}\u0000${trial.trial.variant_id}`;
    byKey.set(key, [...(byKey.get(key) ?? []), trial]);
  }
  return matrix.tasks.map((task) =>
    matrix.variants.map((variant) => {
      const trials = [...(byKey.get(`${task}\u0000${variant}`) ?? [])].sort((a, b) => a.trial.repetition - b.trial.repetition);
      const outcomes = trials.map((t) => outcomeOf(t, options.criterion));
      const kept = outcomes.filter((o) => counted(o, options.policy));
      return { task, variant, outcomes, n: kept.length, c: kept.filter((o) => o === "pass").length };
    })
  );
}

/** Every pass criterion a task can be read by: the suite verdict, then each check in the order
    of `checks`. */
export function criteriaOf(checks: string[]): PassCriterion[] {
  return [{ kind: "verdict" }, ...checks.map((name): PassCriterion => ({ kind: "check", name }))];
}

/** A criterion as one string, the same for two equal criteria. */
export const criterionKey = (criterion: PassCriterion): string => (criterion.kind === "verdict" ? "verdict" : `check:${criterion.name}`);

/** The cells under each of `criteria`, all counted by the same `policy`. */
export function cellsByCriterion(
  result: AgentExperimentResult,
  matrix: Matrix,
  criteria: PassCriterion[],
  policy: EvalErrorPolicy
): { criterion: PassCriterion; cells: Cell[][] }[] {
  return criteria.map((criterion) => ({ criterion, cells: cellsOf(result, matrix, { criterion, policy }) }));
}

/** An agent variant's scores: the mean over tasks of each task's estimate, skipping tasks where
    fewer than k trials counted, for every k from 1 to `maxK`. */
export interface VariantScore {
  variant: string;
  /** Index k-1. */
  atK: (number | null)[];
  hatK: (number | null)[];
  passed: number;
  counted: number;
  agentErrors: number;
  evalErrors: number;
}

export function variantScores(cells: Cell[][], matrix: Matrix, maxK: number): VariantScore[] {
  return matrix.variants.map((variant, v) => {
    const column = cells.map((row) => row[v]);
    const curve = (fn: typeof passAtK) =>
      Array.from({ length: maxK }, (_, i) => meanOf(column.map((cell) => fn(cell.n, cell.c, i + 1))));
    const all = column.flatMap((cell) => cell.outcomes);
    return {
      variant,
      atK: curve(passAtK),
      hatK: curve(passHatK),
      passed: column.reduce((s, cell) => s + cell.c, 0),
      counted: column.reduce((s, cell) => s + cell.n, 0),
      agentErrors: all.filter((o) => o === "agentError").length,
      evalErrors: all.filter((o) => o === "evalError").length
    };
  });
}

/* ---------------------------------------------------------------------------------------------
   Diagnostics: one agent variant's verdict, recounted as if failing checks passed.
   --------------------------------------------------------------------------------------------- */

/** A counted trial as the diagnostics see it: which checks failed, or why none could. */
interface Recount {
  /** Lost before any check could save it: an agent error, or an eval error counted as a fail. */
  lost: boolean;
  failed: boolean[];
}

function recounts(result: AgentExperimentResult, matrix: Matrix, variant: string, checks: string[], policy: EvalErrorPolicy): Recount[][] {
  return matrix.tasks.map((task) =>
    result.trials
      .filter((t) => t.trial.task_id === task && t.trial.variant_id === variant)
      .map((t): Recount | null => {
        const outcome = outcomeOf(t, { kind: "verdict" });
        if (!counted(outcome, policy)) return null;
        if (outcome === "agentError" || outcome === "evalError") return { lost: true, failed: checks.map(() => false) };
        return { lost: false, failed: checks.map((name) => scoredOf(t)?.result.checks[name]?.outcome === "fail") };
      })
      .filter((r): r is Recount => r !== null)
  );
}

/** The mean over tasks of pass^k with the checks in `fixed` counted as passing. */
function recountedPassHatK(lists: Recount[][], fixed: boolean[], k: number): number {
  const passes = (r: Recount) => !r.lost && r.failed.every((f, j) => !f || fixed[j]);
  return meanOf(lists.map((trials) => passHatK(trials.length, trials.filter(passes).length, k))) ?? 0;
}

/** A small seeded generator, so a page draws the same intervals every time it renders. */
export function seededRandom(seed: number): () => number {
  let s = seed | 0;
  return () => {
    s = (s + 0x6d2b79f5) | 0;
    let t = Math.imul(s ^ (s >>> 15), 1 | s);
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

export function quantile(values: number[], p: number): number {
  if (!values.length) return 0;
  const sorted = [...values].sort((a, b) => a - b);
  return sorted[Math.min(sorted.length - 1, Math.max(0, Math.round(p * (sorted.length - 1))))];
}

export interface Interval {
  low: number;
  high: number;
}

export interface FixStep {
  /** null for the observed bar and for the bar with every check fixed. */
  check: string | null;
  from: number;
  to: number;
  interval: Interval;
}

export interface CheckFix {
  check: string;
  /** Failed trials this check alone failed. */
  sole: number;
  /** Each failed trial split evenly among the checks that failed in it. */
  credit: number;
  /** pass^k gain with only this check's failures counted as passes. */
  gain: number;
  interval: Interval;
  /** How often this check is the single best fix across resampled experiments. */
  topShare: number;
}

export interface FailureCombo {
  checks: string[];
  trials: number;
}

export interface Diagnostics {
  checks: string[];
  observed: number;
  observedInterval: Interval;
  /** Observed, then each check fixed in turn in order of greatest gain, then all fixed. */
  steps: FixStep[];
  /** The checks by gain if fixed alone, greatest first. */
  fixes: CheckFix[];
  /** Counted trials lost before any check: agent errors, and eval errors when they count. */
  lost: number;
  /** Every counted trial that did not pass. */
  failedTrials: number;
  combos: FailureCombo[];
  resamples: number;
}

/** Which checks hold back one agent variant's suite pass^k, with 90% bootstrap intervals over
    tasks and the trials within them. The recount treats one check's failures as passes and leaves
    every other check's outcome as it was: the checks are assumed independent, so a value is an
    upper bound, not a prediction. */
export function diagnosticsOf(
  result: AgentExperimentResult,
  matrix: Matrix,
  variant: string,
  checks: string[],
  k: number,
  policy: EvalErrorPolicy,
  resamples = 400
): Diagnostics {
  const lists = recounts(result, matrix, variant, checks, policy).filter((trials) => trials.length > 0);
  const none = checks.map(() => false);
  const only = (j: number) => checks.map((_, i) => i === j);
  const upTo = (order: number[], count: number) => checks.map((_, i) => order.slice(0, count).includes(i));

  const base = recountedPassHatK(lists, none, k);
  const single = checks.map((_, j) => recountedPassHatK(lists, only(j), k));
  /* Greedy: each next fix is the one that adds the most on top of those before it. */
  const order: number[] = [];
  while (order.length < checks.length) {
    let best = -1;
    let bestValue = -1;
    for (let j = 0; j < checks.length; j++) {
      if (order.includes(j)) continue;
      const value = recountedPassHatK(lists, upTo([...order, j], order.length + 1), k);
      if (value > bestValue) {
        bestValue = value;
        best = j;
      }
    }
    order.push(best);
  }
  const cumulative = Array.from({ length: checks.length + 1 }, (_, i) => recountedPassHatK(lists, upTo(order, i), k));

  const random = seededRandom(9001 + k * 13 + matrix.variants.indexOf(variant) * 97);
  const boot = {
    cumulative: cumulative.map(() => [] as number[]),
    gain: checks.map(() => [] as number[]),
    top: checks.map(() => 0)
  };
  for (let b = 0; b < (lists.length ? resamples : 0); b++) {
    const sample = lists.map(() => {
      const source = lists[Math.floor(random() * lists.length)];
      return source.map(() => source[Math.floor(random() * source.length)]);
    });
    const b0 = recountedPassHatK(sample, none, k);
    const gains = checks.map((_, j) => recountedPassHatK(sample, only(j), k) - b0);
    gains.forEach((g, j) => boot.gain[j].push(g));
    const most = Math.max(...gains);
    const winners = gains.flatMap((g, j) => (g === most ? [j] : []));
    winners.forEach((j) => (boot.top[j] += 1 / winners.length));
    cumulative.forEach((_, i) => boot.cumulative[i].push(i === 0 ? b0 : recountedPassHatK(sample, upTo(order, i), k)));
  }
  const interval = (values: number[]): Interval => ({ low: quantile(values, 0.05), high: quantile(values, 0.95) });
  const ran = lists.length ? resamples : 0;

  const steps: FixStep[] = [
    { check: null, from: 0, to: base, interval: interval(boot.cumulative[0]) },
    ...order.map((j, i) => ({ check: checks[j], from: cumulative[i], to: cumulative[i + 1], interval: interval(boot.cumulative[i + 1]) })),
    ...(checks.length ? [{ check: null, from: 0, to: cumulative[checks.length], interval: interval(boot.cumulative[checks.length]) }] : [])
  ];

  const failedTrials: boolean[][] = [];
  let lost = 0;
  let failedCount = 0;
  for (const trials of lists) {
    for (const r of trials) {
      if (r.lost) {
        lost++;
        failedCount++;
      } else if (r.failed.some(Boolean)) {
        failedTrials.push(r.failed);
        failedCount++;
      }
    }
  }
  const sole = checks.map(() => 0);
  const credit = checks.map(() => 0);
  const comboCounts = new Map<string, number>();
  for (const failed of failedTrials) {
    const set = failed.flatMap((f, j) => (f ? [j] : []));
    set.forEach((j) => (credit[j] += 1 / set.length));
    if (set.length === 1) sole[set[0]]++;
    const key = set.join(",");
    comboCounts.set(key, (comboCounts.get(key) ?? 0) + 1);
  }
  const fixes = checks
    .map((check, j): CheckFix => ({
      check,
      sole: sole[j],
      credit: credit[j],
      gain: single[j] - base,
      interval: interval(boot.gain[j]),
      topShare: ran ? boot.top[j] / ran : 0
    }))
    .sort((a, b) => b.gain - a.gain);
  const combos = [...comboCounts.entries()]
    .map(([key, trials]) => ({ checks: key.split(",").map((j) => checks[Number(j)]), trials }))
    .sort((a, b) => b.trials - a.trials || a.checks.length - b.checks.length);

  return {
    checks,
    observed: base,
    observedInterval: interval(boot.cumulative[0]),
    steps,
    fixes,
    lost,
    failedTrials: failedCount,
    combos,
    resamples: ran
  };
}

/* ---------------------------------------------------------------------------------------------
   Evaluator health: whether each check's signal can be trusted, across every agent variant.
   --------------------------------------------------------------------------------------------- */

export interface CheckHealth {
  check: string;
  /** Results whose evaluator or rule errored, out of every trial the check ran on. */
  errors: number;
  /** Results whose evaluator found nothing to score, such as no reply: not a fault, but no signal. */
  skips: number;
  ran: number;
  /** Passes over completed outcomes, every agent variant. */
  passRate: number | null;
  /** Best agent variant's pass rate less the worst's. Near zero: it scores them alike. */
  spread: number | null;
  /** The check's limit, when its rule is one the SDK can describe. */
  limit: number | null;
  /** The share of numeric values within `nearBand` of the limit. */
  nearShare: number | null;
  nearBand: number | null;
}

/** How close to its limit a value has to be for a small change in a reply to flip the check. */
export const nearBandOf = (limit: number) => Math.max(1, Math.abs(limit) * 0.1);

export function checkHealth(result: AgentExperimentResult, matrix: Matrix, checks: string[]): CheckHealth[] {
  return checks.map((check) => {
    let errors = 0;
    let skips = 0;
    let ran = 0;
    const limits = new Set<number>();
    const values: number[] = [];
    const rates = matrix.variants.map(() => ({ pass: 0, done: 0 }));
    for (const trial of result.trials) {
      const outcome = scoredOf(trial)?.result.checks[check];
      if (!outcome) continue;
      ran++;
      if (outcome.outcome === "error") {
        errors++;
        continue;
      }
      if (outcome.outcome === "skipped") {
        skips++;
        continue;
      }
      const rate = rates[matrix.variants.indexOf(trial.trial.variant_id)];
      if (rate) {
        rate.done++;
        if (outcome.outcome === "pass") rate.pass++;
      }
      if (outcome.criterion.operator === "lte" && typeof outcome.result.value === "number") {
        limits.add(outcome.criterion.value);
        values.push(outcome.result.value);
      }
    }
    const done = rates.reduce((s, r) => s + r.done, 0);
    const perVariant = rates.filter((r) => r.done > 0).map((r) => r.pass / r.done);
    const limit = limits.size === 1 ? [...limits][0] : null;
    const band = limit === null ? null : nearBandOf(limit);
    return {
      check,
      errors,
      skips,
      ran,
      passRate: done ? rates.reduce((s, r) => s + r.pass, 0) / done : null,
      spread: perVariant.length > 1 ? Math.max(...perVariant) - Math.min(...perVariant) : null,
      limit,
      nearShare: limit !== null && band !== null && values.length ? values.filter((v) => Math.abs(v - limit!) <= band).length / values.length : null,
      nearBand: band
    };
  });
}

/** One agent variant's numeric values for a check with a limit, for its distribution. */
export function checkValues(result: AgentExperimentResult, variant: string, check: string): number[] {
  return result.trials.flatMap((t) => {
    const outcome = t.trial.variant_id === variant ? scoredOf(t)?.result.checks[check] : undefined;
    const value = outcome?.criterion.operator === "lte" ? outcome.result.value : undefined;
    return typeof value === "number" ? [value] : [];
  });
}

/* ---------------------------------------------------------------------------------------------
   Cost: the agent's model usage per trial, priced when each trial ran.
   --------------------------------------------------------------------------------------------- */

export interface TrialCost {
  trial: ExperimentTrialResult;
  /** Whether its usage was read; a trial without it is counted at its agent variant's mean. */
  measured: boolean;
  calls: number;
  /** Uncached input. */
  input: number;
  cached: number;
  output: number;
  /** Priced calls only; null when none could be priced. */
  costUsd: number | null;
}

const modelCost = (models: ModelUsage[]) => {
  const priced = models.filter((m) => m.cost_usd !== null);
  return priced.length ? priced.reduce((s, m) => s + (m.cost_usd ?? 0), 0) : null;
};

export function trialCost(trial: ExperimentTrialResult): TrialCost {
  const usage = usageOf(trial);
  const models = usage?.models ?? [];
  return {
    trial,
    measured: usage !== null,
    calls: models.reduce((s, m) => s + m.calls, 0),
    input: models.reduce((s, m) => s + m.input_tokens - m.cached_tokens, 0),
    cached: models.reduce((s, m) => s + m.cached_tokens, 0),
    output: models.reduce((s, m) => s + m.output_tokens, 0),
    costUsd: usage ? modelCost(models) : null
  };
}

export interface VariantCost {
  variant: string;
  trials: number;
  measured: number;
  /** Means over measured trials. */
  calls: number;
  input: number;
  cached: number;
  output: number;
  /** Mean over priced trials; null when none was priced. */
  meanUsd: number | null;
  p50Usd: number | null;
  p90Usd: number | null;
  /** Priced trials, plus unmeasured ones at the mean. */
  totalUsd: number | null;
  /** Of the total, what went to trials that did not pass. */
  failedUsd: number | null;
  /** Total over passing trials; null with none. */
  perPassUsd: number | null;
  passing: number;
}

export function variantCosts(result: AgentExperimentResult, matrix: Matrix, criterion: PassCriterion): VariantCost[] {
  return matrix.variants.map((variant) => {
    // A trial that never ran cost nothing; one the experiment stopped is counted at the mean.
    const all = result.trials.filter((t) => t.trial.variant_id === variant && t.outcome.status !== "not_run").map(trialCost);
    const measured = all.filter((t) => t.measured);
    const priced = measured.filter((t) => t.costUsd !== null);
    const mean = (xs: number[]) => (xs.length ? xs.reduce((s, x) => s + x, 0) / xs.length : 0);
    const costs = priced.map((t) => t.costUsd!);
    const meanUsd = costs.length ? mean(costs) : null;
    const costOf = (t: TrialCost) => (t.measured ? t.costUsd : meanUsd);
    const sum = (ts: TrialCost[]) => (meanUsd === null ? null : ts.reduce((s, t) => s + (costOf(t) ?? 0), 0));
    const passed = all.filter((t) => outcomeOf(t.trial, criterion) === "pass");
    const total = sum(all);
    return {
      variant,
      trials: all.length,
      measured: measured.length,
      calls: mean(measured.map((t) => t.calls)),
      input: mean(measured.map((t) => t.input)),
      cached: mean(measured.map((t) => t.cached)),
      output: mean(measured.map((t) => t.output)),
      meanUsd,
      p50Usd: costs.length ? quantile(costs, 0.5) : null,
      p90Usd: costs.length ? quantile(costs, 0.9) : null,
      totalUsd: total,
      failedUsd: sum(all.filter((t) => outcomeOf(t.trial, criterion) !== "pass")),
      perPassUsd: total !== null && passed.length ? total / passed.length : null,
      passing: passed.length
    };
  });
}

/** For each agent variant, the index of one that costs no more per trial and scores at least as
    high, better on one of the two; -1 when none does, which puts it on the frontier. */
export function dominatedBy(points: { cost: number | null; score: number | null }[]): number[] {
  return points.map((a, i) => {
    if (a.cost === null || a.score === null) return -1;
    return points.findIndex(
      (b, j) => j !== i && b.cost !== null && b.score !== null && b.cost <= a.cost! && b.score >= a.score! && (b.cost < a.cost! || b.score > a.score!)
    );
  });
}

/** Every model the experiment's trials called, with its totals and the price it was read at. */
export interface ModelTotal {
  model: string | null;
  calls: number;
  input: number;
  cached: number;
  output: number;
  costUsd: number | null;
  price: ModelUsage["price"];
  priceError: string | null;
  unreportedCalls: number;
}

export function modelTotals(result: AgentExperimentResult): ModelTotal[] {
  const totals = new Map<string, ModelTotal>();
  for (const trial of result.trials) {
    for (const m of usageOf(trial)?.models ?? []) {
      const key = m.model ?? "\u0000";
      const t = totals.get(key) ?? { model: m.model, calls: 0, input: 0, cached: 0, output: 0, costUsd: null, price: null, priceError: null, unreportedCalls: 0 };
      t.calls += m.calls;
      t.input += m.input_tokens - m.cached_tokens;
      t.cached += m.cached_tokens;
      t.output += m.output_tokens;
      t.unreportedCalls += m.unreported_calls;
      if (m.cost_usd !== null) t.costUsd = (t.costUsd ?? 0) + m.cost_usd;
      t.price ??= m.price;
      t.priceError ??= m.price_error;
      totals.set(key, t);
    }
  }
  return [...totals.values()].sort((a, b) => (b.costUsd ?? -1) - (a.costUsd ?? -1) || b.calls - a.calls);
}

/** The price tables the trials were priced with, e.g. "genai-prices 0.1.13". */
export function pricingSources(result: AgentExperimentResult): string[] {
  return [...new Set(result.trials.flatMap((t) => usageOf(t)?.pricing ?? []))];
}

/** One top-level key of the agent variants' init data whose value is not the same in every one. */
export interface VariantDifference {
  key: string;
  /** Each variant's value, in the variants' order; `undefined` where the variant doesn't set it. */
  values: unknown[];
}

/** The top-level init-data keys whose values differ between agent variants, in the order the
    variants first set them: what the experiment compares. A variant without init data sets none. */
export function variantDifferences(variants: AgentVariant[]): VariantDifference[] {
  if (variants.length < 2) return [];
  const keys = [...new Set(variants.flatMap((variant) => Object.keys(variant.start_data ?? {})))];
  return keys.flatMap((key) => {
    const values = variants.map((variant) => variant.start_data?.[key]);
    const seen = new Set(values.map((value) => (value === undefined ? "" : JSON.stringify(value))));
    return seen.size > 1 ? [{ key, values }] : [];
  });
}
