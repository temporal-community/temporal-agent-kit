import { SvelteSet } from "svelte/reactivity";
import type { AgentApi } from "$lib/api/client";
import type { ExperimentDetail, ExperimentRun, StartExperimentRequest } from "$lib/api/types";
import type { EvalErrorPolicy, PassCriterion } from "./experimentStats";

/* The experiments the evals place lists: each one's summary from the list, and its input and
   result once it is opened. The panes share one set of controls, so k or what counts as a pass
   reads the same on Results, Diagnostics and Cost. */

/* While an open experiment runs, it is asked for this often. */
const POLL_MS = 5_000;

const messageOf = (error: unknown): string => (error instanceof Error ? error.message : String(error));

export type ExperimentStatus = "running" | "completed" | "failed";

export function statusOf(run: ExperimentRun): ExperimentStatus {
  return run.execution_status === "RUNNING" ? "running" : run.execution_status === "COMPLETED" ? "completed" : "failed";
}

/** What an opened experiment has read: its detail, or why it couldn't be read. */
export type Opened = { detail: ExperimentDetail | null; readError: string | null };

class Experiments {
  runs = $state<ExperimentRun[]>([]);
  #selected = $state<string | null>(null);
  /** The run ID of the experiment open in evals, or null. Opening another closes its task rows. */
  get selected(): string | null {
    return this.#selected;
  }
  set selected(runId: string | null) {
    if (runId !== this.#selected) this.openTasks.clear();
    this.#selected = runId;
  }
  /** By run ID; an experiment's input and result are read when it is opened. */
  opened = $state<Record<string, Opened>>({});
  loaded = $state(false);
  refreshing = $state(false);
  runsError = $state<string | null>(null);
  /** What a screen reader hears when an experiment starts or ends. */
  announcement = $state("");

  /** Shared by the panes. k is capped by the repetitions the open experiment ran. */
  k = $state(3);
  criterion = $state<PassCriterion>({ kind: "verdict" });
  policy = $state<EvalErrorPolicy>("exclude");
  /** The agent variant Diagnostics recounts, by id; the first when unset or gone. */
  diagnosticsVariant = $state<string | null>(null);
  /** The agent variant Cost compares the others with, by id; the first when unset or gone. */
  costReference = $state<string | null>(null);
  /** The task IDs whose rows Results has opened to show every evaluator. */
  readonly openTasks = new SvelteSet<string>();

  toggleTask(task: string): void {
    if (!this.openTasks.delete(task)) this.openTasks.add(task);
  }

  #api: AgentApi | null = null;
  #loading: Promise<void> | null = null;
  #polling = false;

  get current(): ExperimentRun | null {
    return this.runs.find((r) => r.run_id === this.selected) ?? null;
  }

  get currentOpened(): Opened | null {
    return this.selected ? (this.opened[this.selected] ?? null) : null;
  }

  /** Read the list from `api`, once per `api`: every experiment pane calls this as it mounts. */
  connect(api: AgentApi): Promise<void> {
    if (this.#api !== api || !this.#loading) {
      this.#api = api;
      this.#loading = this.#readRuns(api);
    }
    return this.#loading;
  }

  async refresh(): Promise<void> {
    if (!this.#api || this.refreshing) return;
    this.refreshing = true;
    try {
      await this.#readRuns(this.#api);
      /* A finished experiment's result doesn't change, but a running one's open view does. */
      const open = this.current;
      if (open && statusOf(open) === "running") await this.#read(open);
    } finally {
      this.refreshing = false;
    }
  }

  async #readRuns(api: AgentApi): Promise<void> {
    try {
      const page = await api.listExperiments();
      /* An experiment started here can be missing from a list read just after it. */
      const ids = new Set(page.experiments.map((r) => r.run_id));
      const starting = this.runs.filter((r) => statusOf(r) === "running" && !ids.has(r.run_id));
      this.runs = [...starting, ...page.experiments];
      this.runsError = null;
    } catch (error) {
      this.runsError = messageOf(error);
    } finally {
      this.loaded = true;
    }
  }

  #reading = new Set<string>();

  /** Read the open experiment's input and result, once; a running one is polled until it ends. */
  async open(runId: string): Promise<void> {
    const run = this.runs.find((r) => r.run_id === runId);
    const known = this.opened[runId];
    if (!this.#api || !run || this.#reading.has(runId)) return;
    /* Read once: a running experiment's later reads are the poll's, so the panes asking again as
       each read updates the run never read it twice. */
    if (!known?.detail && !known?.readError) await this.#read(run);
    this.#poll();
  }

  /** Read `runId` again after its read failed. */
  retry(runId: string): Promise<void> {
    const { [runId]: _, ...rest } = this.opened;
    this.opened = rest;
    return this.open(runId);
  }

  async #read(run: ExperimentRun): Promise<void> {
    this.#reading.add(run.run_id);
    try {
      const detail = await this.#api!.getExperiment(run.workflow_id, run.run_id);
      if (!detail) {
        this.opened = { ...this.opened, [run.run_id]: { detail: null, readError: "The server no longer has this experiment." } };
        return;
      }
      const ended = statusOf(run) === "running" && statusOf(detail.experiment) !== "running";
      this.opened = { ...this.opened, [run.run_id]: { detail, readError: null } };
      this.runs = this.runs.map((r) => (r.run_id === run.run_id ? detail.experiment : r));
      if (ended) this.announcement = `${statusOf(detail.experiment) === "completed" ? "Completed" : "Failed"}: experiment ${run.workflow_id}.`;
    } catch (error) {
      this.opened = { ...this.opened, [run.run_id]: { detail: this.opened[run.run_id]?.detail ?? null, readError: messageOf(error) } };
    } finally {
      this.#reading.delete(run.run_id);
    }
  }

  /* Only the open experiment is polled: its result is what the panes show. */
  #poll(): void {
    const open = this.current;
    if (this.#polling || !open || statusOf(open) !== "running") return;
    this.#polling = true;
    setTimeout(async () => {
      try {
        const now = this.current;
        if (now && statusOf(now) === "running" && !this.opened[now.run_id]?.readError) await this.#read(now);
      } finally {
        this.#polling = false;
        this.#poll();
      }
    }, POLL_MS);
  }

  /** Start an experiment and open it. Throws why it could not be started. */
  async start(request: StartExperimentRequest): Promise<void> {
    if (!this.#api) throw new Error("The experiments have not loaded yet.");
    const run = await this.#api.startExperiment(request);
    this.runs = [run, ...this.runs.filter((r) => r.run_id !== run.run_id)];
    this.selected = run.run_id;
    this.announcement = `Running experiment ${run.workflow_id}.`;
    void this.open(run.run_id);
  }
}

export const experiments = new Experiments();
