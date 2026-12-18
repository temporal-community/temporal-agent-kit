// A running experiment's progress, folded from its event stream: which trials have ended and how,
// which are running and in which step, whether it is stopping, and the figures the console shows
// while it runs: time left, cost so far and projected. Pure, so it can be tested without a DOM.

import type {
  AgentExperimentResult,
  ExperimentEventFrame,
  ExperimentRun,
  ExperimentStopping,
  ExperimentTrialResult,
  TrialRef,
  WorkflowExecutionRef
} from "$lib/api/types";
import { cellsOf, variantCosts, variantScores, type EvalErrorPolicy, type Matrix, type Outcome, type PassCriterion } from "./experimentStats";

/** A trial's place in the matrix as one string. */
export const trialKey = (trial: Pick<TrialRef, "task_id" | "variant_id" | "repetition">): string =>
  `${trial.task_id}\u0000${trial.variant_id}\u0000${trial.repetition}`;

/** A trial that has started and not ended: its agent running, or its eval suite. */
export interface RunningTrial {
  trial: TrialRef;
  step: "agent" | "eval";
  agent: WorkflowExecutionRef;
}

/** What the stream has said so far. */
export interface ExperimentProgress {
  /** Trials in the matrix; null until `experiment_started` is read. */
  total: number | null;
  maxConcurrency: number | null;
  /** When the experiment started and when it published its latest event, in epoch ms. */
  startedAt: number | null;
  latestAt: number | null;
  /** By `trialKey`. */
  running: ReadonlyMap<string, RunningTrial>;
  /** The trials that have ended, in the order they ended. */
  ended: readonly ExperimentTrialResult[];
  stopping: ExperimentStopping | null;
  /** How it ended; null until `experiment_ended` is read. */
  end: "completed" | "stopped" | null;
  /** The offset to read from next. */
  offset: number;
}

/** Folds frames as they arrive, each in constant time, and hands out snapshots to draw. */
export class ProgressFold {
  #total: number | null = null;
  #maxConcurrency: number | null = null;
  #startedAt: number | null = null;
  #latestAt: number | null = null;
  #running = new Map<string, RunningTrial>();
  #ended: ExperimentTrialResult[] = [];
  #stopping: ExperimentStopping | null = null;
  #end: "completed" | "stopped" | null = null;
  #offset = 0;

  get offset(): number {
    return this.#offset;
  }

  get ended(): boolean {
    return this.#end !== null;
  }

  apply(frame: ExperimentEventFrame): void {
    /* A reconnect resumes from the offset, so a frame already folded is never read again. */
    if (frame.resume_offset <= this.#offset) return;
    this.#offset = frame.resume_offset;
    const at = Date.parse(frame.timestamp);
    if (!Number.isNaN(at)) this.#latestAt = Math.max(this.#latestAt ?? at, at);
    switch (frame.type) {
      case "experiment_started":
        this.#total = frame.trials;
        this.#maxConcurrency = frame.max_concurrency;
        if (!Number.isNaN(at)) this.#startedAt = at;
        break;
      case "trial_agent_started":
        this.#running.set(trialKey(frame.trial), { trial: frame.trial, step: "agent", agent: frame.agent_execution });
        break;
      case "trial_eval_started": {
        const running = this.#running.get(trialKey(frame.trial));
        if (running) this.#running.set(trialKey(frame.trial), { ...running, step: "eval" });
        break;
      }
      case "trial_ended":
        this.#running.delete(trialKey(frame.trial));
        this.#ended.push({ trial: frame.trial, outcome: frame.outcome });
        break;
      case "experiment_stopping":
        this.#stopping = frame;
        break;
      case "experiment_ended":
        this.#end = frame.outcome;
        break;
      /* trial_agent_ended: an agent that failed is followed by its trial_ended, and one that
         completed by its eval suite starting, so it changes nothing drawn. */
    }
  }

  snapshot(): ExperimentProgress {
    return {
      total: this.#total,
      maxConcurrency: this.#maxConcurrency,
      startedAt: this.#startedAt,
      latestAt: this.#latestAt,
      running: new Map(this.#running),
      ended: [...this.#ended],
      stopping: this.#stopping,
      end: this.#end,
      offset: this.#offset
    };
  }
}

/** The trials that have ended, as the result the reports compute from, in matrix order. */
export function partialResult(run: ExperimentRun, progress: ExperimentProgress): AgentExperimentResult {
  return {
    experiment_id: run.workflow_id,
    experiment_run_id: run.run_id,
    trials: [...progress.ended].sort((a, b) => a.trial.index - b.trial.index),
    stop: progress.stopping?.stop ?? null
  };
}

/** Where a trial that has not ended is: running its agent or its eval suite, or not started. */
export type PendingStep = "agent" | "eval" | "waiting";

export function pendingStep(progress: ExperimentProgress, task: string, variant: string, repetition: number): PendingStep {
  return progress.running.get(trialKey({ task_id: task, variant_id: variant, repetition }))?.step ?? "waiting";
}

/** Below this many counted trials, none passing says too little to call out. */
export const ALL_FAILING_AFTER = 5;

/** Trials that end before time left is estimated: the rate of the first one or two says little. */
export const ESTIMATE_AFTER = 3;

export interface VariantProgress {
  variant: string;
  trials: number;
  /** Ended, however. */
  ended: number;
  running: number;
  /** Counted under the pass criterion and eval error policy, and passing. */
  counted: number;
  passed: number;
  /** Agent usage of its ended trials, a trial not priced at its variant's mean; null when none
      was priced. */
  costUsd: number | null;
  /** `costUsd` plus each trial still to run at the variant's mean; null until one is priced. */
  projectedUsd: number | null;
}

export interface ProgressFigures {
  total: number;
  /** Each ended trial by its outcome. */
  outcomes: Record<Outcome, number>;
  ended: number;
  agentRunning: number;
  evalRunning: number;
  /** Neither ended nor running. */
  notStarted: number;
  counted: number;
  passed: number;
  /** None of at least `ALL_FAILING_AFTER` counted trials passed. */
  allFailing: boolean;
  /** From the experiment's start to its latest event. */
  elapsedMs: number | null;
  /** Ended trials a minute, so far. */
  perMinute: number | null;
  /** The trials still to run at the rate trials have ended so far; null until `ESTIMATE_AFTER`
      have ended or while the experiment is stopping. */
  leftMs: number | null;
  costUsd: number | null;
  /** null until every agent variant with trials left has one priced. */
  projectedUsd: number | null;
  variants: VariantProgress[];
}

const sum = (xs: (number | null)[]): number | null => {
  const known = xs.filter((x): x is number => x !== null);
  return known.length ? known.reduce((s, x) => s + x, 0) : null;
};

export function progressFigures(
  run: ExperimentRun,
  progress: ExperimentProgress,
  matrix: Matrix,
  criterion: PassCriterion,
  policy: EvalErrorPolicy
): ProgressFigures {
  const result = partialResult(run, progress);
  const perVariant = matrix.tasks.length * matrix.repetitions;
  const total = progress.total ?? perVariant * matrix.variants.length;
  const outcomes: Record<Outcome, number> = { pass: 0, fail: 0, agentError: 0, evalError: 0, stopped: 0, notRun: 0 };
  const cells = cellsOf(result, matrix, { criterion, policy });
  for (const row of cells) for (const cell of row) for (const o of cell.outcomes) outcomes[o] += 1;
  const scores = variantScores(cells, matrix, 1);
  const costs = variantCosts(result, matrix, criterion);
  const running = [...progress.running.values()];
  const stopping = progress.stopping !== null || progress.end !== null;
  /* An agent variant with trials to run and none priced yet: no projection holds without it. */
  let unpriced = false;

  const variants = matrix.variants.map((variant, v): VariantProgress => {
    const ended = result.trials.filter((t) => t.trial.variant_id === variant).length;
    const runningHere = running.filter((t) => t.trial.variant_id === variant).length;
    const cost = costs[v];
    const left = stopping ? 0 : Math.max(0, perVariant - ended);
    if (left > 0 && cost.meanUsd === null) unpriced = true;
    return {
      variant,
      trials: perVariant,
      ended,
      running: runningHere,
      counted: scores[v].counted,
      passed: scores[v].passed,
      costUsd: cost.totalUsd,
      projectedUsd: left === 0 ? cost.totalUsd : cost.meanUsd === null ? null : (cost.totalUsd ?? 0) + cost.meanUsd * left
    };
  });

  const ended = result.trials.length;
  const counted = scores.reduce((s, x) => s + x.counted, 0);
  const passed = scores.reduce((s, x) => s + x.passed, 0);
  const elapsedMs = progress.startedAt !== null && progress.latestAt !== null ? Math.max(0, progress.latestAt - progress.startedAt) : null;
  const perMinute = elapsedMs ? (ended / elapsedMs) * 60_000 : null;
  const left = Math.max(0, total - ended);
  const leftMs = !stopping && ended >= ESTIMATE_AFTER && perMinute ? (left / perMinute) * 60_000 : null;

  return {
    total,
    outcomes,
    ended,
    agentRunning: running.filter((t) => t.step === "agent").length,
    evalRunning: running.filter((t) => t.step === "eval").length,
    notStarted: Math.max(0, total - ended - running.length),
    counted,
    passed,
    allFailing: counted >= ALL_FAILING_AFTER && passed === 0,
    elapsedMs,
    perMinute,
    leftMs,
    costUsd: sum(variants.map((v) => v.costUsd)),
    projectedUsd: unpriced ? null : sum(variants.map((v) => v.projectedUsd)),
    variants
  };
}
