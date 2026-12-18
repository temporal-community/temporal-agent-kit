import { SvelteSet } from "svelte/reactivity";
import type { AgentApi } from "$lib/api/client";
import type { ExperimentDetail, ExperimentRun, StartExperimentRequest, StopExperimentAck } from "$lib/api/types";
import { ProgressFold, type ExperimentProgress } from "./experimentProgress";
import type { EvalErrorPolicy, PassCriterion } from "./experimentStats";

/* The experiments the evals place lists: each one's summary from the list, and its input and
   result once it is opened. The panes share one set of controls, so k or what counts as a pass
   reads the same on Results, Diagnostics and Cost. */

/* A running experiment that is open is followed on its event stream. When the stream ends, the
   experiment is read; while it still runs, the stream is read again after this long, doubling to
   the most. One that has published its end is read until it closes with its result. */
const RECONNECT_MS = 1_000;
const RECONNECT_MAX_MS = 15_000;
/* How often a stream's progress is handed to the panes: a replay of a long run arrives as a
   burst of events, drawn once. */
const PUBLISH_MS = 150;

const sleep = (ms: number, signal: AbortSignal) =>
  new Promise<void>((resolve) => {
    const timer = setTimeout(resolve, ms);
    signal.addEventListener("abort", () => (clearTimeout(timer), resolve()), { once: true });
  });

const messageOf = (error: unknown): string => (error instanceof Error ? error.message : String(error));

export type ExperimentStatus = "running" | "completed" | "stopped" | "failed";

export function statusOf(run: ExperimentRun): ExperimentStatus {
  if (run.execution_status === "RUNNING") return "running";
  if (run.execution_status === "COMPLETED") return run.stop ? "stopped" : "completed";
  return "failed";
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
    /* Only the open experiment is followed; another's stream resumes where it left off when it
       is opened again. */
    if (this.#following && this.#following.runId !== runId) this.#unfollow();
  }
  /** By run ID; an experiment's input and result are read when it is opened. */
  opened = $state<Record<string, Opened>>({});
  /** By run ID: a running experiment's progress, from its event stream while it is open. */
  progress = $state.raw<Record<string, ExperimentProgress>>({});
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
  #folds = new Map<string, ProgressFold>();
  #following: { runId: string; abort: AbortController } | null = null;
  #publishing = new Map<string, ReturnType<typeof setTimeout>>();

  get current(): ExperimentRun | null {
    return this.runs.find((r) => r.run_id === this.selected) ?? null;
  }

  get currentOpened(): Opened | null {
    return this.selected ? (this.opened[this.selected] ?? null) : null;
  }

  get currentProgress(): ExperimentProgress | null {
    return this.selected ? (this.progress[this.selected] ?? null) : null;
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
      /* A finished experiment's result doesn't change, and a running one's open view follows
         its stream. A running one the stream has not reached yet is read. */
      const open = this.current;
      if (open && statusOf(open) === "running" && this.#following?.runId !== open.run_id) await this.#read(open);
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

  /** Read the open experiment's input and result, once; a running one is followed on its event
      stream until it ends. */
  async open(runId: string): Promise<void> {
    const run = this.runs.find((r) => r.run_id === runId);
    const known = this.opened[runId];
    if (!this.#api || !run || this.#reading.has(runId)) return;
    /* Read once: a running experiment's later reads are the stream's, so the panes asking again
       as each read updates the run never read it twice. */
    if (!known?.detail && !known?.readError) await this.#read(run);
    const now = this.runs.find((r) => r.run_id === runId);
    if (now && statusOf(now) === "running" && !this.opened[runId]?.readError && this.selected === runId) this.#follow(now);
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
      const word = { running: "Running", completed: "Completed", stopped: "Stopped", failed: "Failed" }[statusOf(detail.experiment)];
      if (ended) this.announcement = `${word}: experiment ${run.workflow_id}.`;
    } catch (error) {
      this.opened = { ...this.opened, [run.run_id]: { detail: this.opened[run.run_id]?.detail ?? null, readError: messageOf(error) } };
    } finally {
      this.#reading.delete(run.run_id);
    }
  }

  #follow(run: ExperimentRun): void {
    if (this.#following?.runId === run.run_id) return;
    this.#unfollow();
    const abort = new AbortController();
    this.#following = { runId: run.run_id, abort };
    void this.#stream(run, abort.signal).finally(() => {
      if (this.#following?.abort === abort) this.#following = null;
    });
  }

  #unfollow(): void {
    this.#following?.abort.abort();
    this.#following = null;
  }

  /* Fold the experiment's events into its progress until it closes. A dropped stream is read
     again from where it left off; when the stream ends, the experiment is read for its result. */
  async #stream(run: ExperimentRun, signal: AbortSignal): Promise<void> {
    const id = run.run_id;
    let fold = this.#folds.get(id);
    if (!fold) this.#folds.set(id, (fold = new ProgressFold()));
    let wait = RECONNECT_MS;
    while (!signal.aborted) {
      if (!fold.ended) {
        try {
          for await (const frame of this.#api!.experimentEvents(run.workflow_id, fold.offset, signal)) {
            fold.apply(frame);
            this.#publish(id);
            wait = RECONNECT_MS;
          }
        } catch {
          /* Read below, then read the stream again after a wait. */
        }
        if (signal.aborted) return;
        this.#publishNow(id);
      }
      const latest = () => this.runs.find((r) => r.run_id === id) ?? run;
      await this.#read(latest());
      if (signal.aborted || statusOf(latest()) !== "running") return;
      await sleep(wait, signal);
      wait = Math.min(wait * 2, RECONNECT_MAX_MS);
    }
  }

  #publish(runId: string): void {
    if (this.#publishing.has(runId)) return;
    this.#publishing.set(runId, setTimeout(() => this.#publishNow(runId), PUBLISH_MS));
  }

  #publishNow(runId: string): void {
    clearTimeout(this.#publishing.get(runId));
    this.#publishing.delete(runId);
    const fold = this.#folds.get(runId);
    if (fold) this.progress = { ...this.progress, [runId]: fold.snapshot() };
  }

  /** Stop a running experiment, giving `reason` as why. Throws why it could not be stopped. */
  async stop(run: ExperimentRun, reason: string | null): Promise<StopExperimentAck> {
    if (!this.#api) throw new Error("The experiments have not loaded yet.");
    const ack = await this.#api.stopExperiment(run.workflow_id, reason);
    this.announcement = `Stopping experiment ${run.workflow_id}.`;
    return ack;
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
