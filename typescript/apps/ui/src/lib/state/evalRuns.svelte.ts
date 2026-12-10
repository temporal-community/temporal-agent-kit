import { markdownToText } from "$lib/components/chat/MarkdownMessage.svelte";
import type { AgentApi } from "$lib/api/client";
import type { AgentRegistration, AgentWorker, CheckResult, EvalRunDetail, EvalRunFailure, EvalRunSummary, EvaluatorResult, EvalSuite, EvalSuiteResult } from "$lib/api/types";
import { AlertTriangle, CheckCircle2, CircleAlert, CircleDashed, XCircle } from "@lucide/svelte";

/* The evals state: the registered suites, the runs started on a session's turn, and their
   results, read from the API's eval routes. Nothing here or in the components knows an
   evaluator, suite or agent by name. */

export type { CheckResult, EvaluatorResult, EvalSuiteResult };
export type RunFailure = EvalRunFailure;

/** A registered suite: its key, the name the panes show, and its evaluators in declaration order,
    each a check (the suite passes or fails its result) or an observation (reported as is). */
export type Suite = {
  key: string;
  name: string;
  evaluators: { name: string; check: boolean }[];
  /* What Home's list and the suites dialog show of a registered suite. */
  description?: string;
  workflowType?: string;
  taskQueue?: string;
  worker?: AgentWorker;
  retired?: boolean;
};

const suiteOf = (s: EvalSuite): Suite => ({
  key: s.key,
  name: s.label,
  evaluators: [...s.checks.map((name) => ({ name, check: true })), ...s.observations.map((name) => ({ name, check: false }))],
  description: s.description,
  workflowType: s.workflow_type,
  taskQueue: s.task_queue,
  worker: s.worker,
  retired: s.retired
});

/** One evaluator's row in a run's results: its check when the suite judges it, and its result. */
export type Score = { name: string; check: CheckResult | null; result: EvaluatorResult };

/** A suite result's rows: its checks, then its observations, each in the suite's order. */
export const scoresOf = (r: EvalSuiteResult): Score[] => [
  ...Object.entries(r.checks).map(([name, check]) => ({ name, check, result: check.result })),
  ...Object.entries(r.observations).map(([name, result]) => ({ name, check: null, result }))
];

export type Turn = { number: number; request: string; reply: string; tools: string[] };
export type AgentSession = { workflowId: string; runId: string; agent: string; title: string; turns: Turn[] };

export type EvalRun = {
  /** The run's Temporal run ID: one workflow ID can hold several runs, when a caller reuses it. */
  id: string;
  workflowId: string;
  /** The suite's key. */
  suite: string;
  session: AgentSession;
  turn: number;
  status: "running" | "completed" | "failed";
  startedAt: number;
  tookMs: number | null;
  /** The suite's verdict, listed with the run; it needs no result. */
  verdict: EvalSuiteResult["verdict"] | null;
  /** Read when the run is opened, not with the list. */
  result: EvalSuiteResult | null;
  failure?: RunFailure;
  /** Whether its result or failure has been read; a finished run's is read when it is opened. */
  detailed: boolean;
  /** When it finished while the page was open, so Scores can draw its glyphs in once. */
  finishedAt?: number;
  /** Why its result could not be read, said in the results pane; cleared when it is read again. */
  readError?: string;
};

export type ScoreGlyph = "failed" | "passed" | "scored" | "error" | "blocked" | "skipped";

/** The glyph an evaluator's row draws. Every row has one, as every trace row does. Only a check's
    outcome says a result is good or bad; an observation's completed result is the muted check,
    since the console can't know whether its value is good. A check whose own rule raised is a
    crash, as an evaluator that raised is. */
export function glyphFor(s: Score): ScoreGlyph {
  const r = s.result;
  if (r.status === "skipped") return "skipped";
  if (r.status === "error") return r.error_kind === "execution" ? "blocked" : "error";
  if (s.check?.outcome === "fail") return "failed";
  if (s.check?.outcome === "pass") return "passed";
  if (s.check?.outcome === "error") return "blocked";
  return "scored";
}

/** The console's own glyphs (StateGlyph's), plus a dashed circle for skipped. */
export const GLYPHS: Record<ScoreGlyph, typeof CheckCircle2> = {
  failed: XCircle,
  passed: CheckCircle2,
  scored: CheckCircle2,
  error: CircleAlert,
  blocked: AlertTriangle,
  skipped: CircleDashed
};

/** The hue each glyph draws in, wherever it's drawn: the row, the count, the ring's segment. */
export const GLYPH_HUE: Record<ScoreGlyph, string> = {
  failed: "--error",
  passed: "--success",
  error: "--error",
  /* A crash is a problem, not information: the warning hue, beside an error's red. */
  blocked: "--warning",
  /* Neutral, but as bright as the result beside it: a 13px line in the notes' gray read as faint
     next to a bold name. Gray rather than the accent, which says "active". */
  scored: "--text-2",
  skipped: "--text-2"
};

/** A row's state in its own words: a completed check's outcome, else its result's `status`, and
    for an error its `error_kind` too, so a word the console has never seen still reads as
    reported. A check whose rule raised says so. */
export function scoreWord(s: Score): string {
  const r = s.result;
  if (r.status === "error") return r.error_kind ? `${r.error_kind} error` : r.status;
  if (r.status === "completed" && s.check) return s.check.outcome === "error" ? "rule error" : s.check.outcome;
  return r.status;
}

/* The Ring set's rollup order: what needs attention, then what's at rest. */
const RING_ORDER: ScoreGlyph[] = ["blocked", "error", "failed", "passed", "scored", "skipped"];

export type Outcome = {
  segments: { hue: string; count: number }[];
  /** When every evaluator drew the same hue, the glyph that says so; a ring only splits a mix. */
  glyph: ScoreGlyph | null;
  /** The ring in words, for assistive tech and the tip. */
  tally: string;
};

/** A completed run's rollup: its evaluators counted by the glyph each draws, in that glyph's hue,
    a hue's neighbors joined into one segment. */
export function rollup(scores: Score[]): Outcome {
  const counts = countsOf(scores);
  const segments: Outcome["segments"] = [];
  for (const { glyph, count } of counts) {
    const last = segments.at(-1);
    if (last?.hue === GLYPH_HUE[glyph]) last.count += count;
    else segments.push({ hue: GLYPH_HUE[glyph], count });
  }
  /* One hue all round is one state: completed (skips join it in gray) or the one problem. */
  const glyph = segments.length === 1 ? (counts.find((c) => GLYPH_HUE[c.glyph] === segments[0].hue)?.glyph ?? null) : null;
  return { segments, glyph, tally: counts.map((c) => `${c.count} ${c.word}`).join(", ") };
}

/** The results counted by the word each reports, only the words that occur, in the ring's order. */
export function countsOf(scores: Score[]): { word: string; glyph: ScoreGlyph; count: number }[] {
  const counts = new Map<string, { word: string; glyph: ScoreGlyph; count: number }>();
  for (const sc of scores) {
    const word = scoreWord(sc);
    const entry = counts.get(word) ?? { word, glyph: glyphFor(sc), count: 0 };
    entry.count += 1;
    counts.set(word, entry);
  }
  return [...counts.values()].sort((a, b) => RING_ORDER.indexOf(a.glyph) - RING_ORDER.indexOf(b.glyph));
}

/* While a run is running, its result is asked for this often. */
const POLL_MS = 1_500;

const messageOf = (error: unknown): string => (error instanceof Error ? error.message : String(error));

/** The session a live run evaluates, as far as the run list knows it: its id and title. Its
    transcript isn't fetched, so the results pane shows the turn by number. */
function sessionStub(id: string | null, runId: string, title?: string | null): AgentSession {
  return { workflowId: id ?? "", runId, agent: "", title: title || id || "Unknown session", turns: [] };
}

function liveRun(summary: EvalRunSummary, session: AgentSession, detail?: EvalRunDetail | null): EvalRun {
  const status = summary.execution_status === "RUNNING" ? "running" : summary.execution_status === "COMPLETED" ? "completed" : "failed";
  return {
    id: summary.run_id,
    workflowId: summary.workflow_id,
    suite: summary.suite,
    session,
    turn: summary.source?.turn_number ?? detail?.result?.source.turn_number ?? 0,
    status,
    startedAt: summary.created_at * 1000,
    tookMs: summary.closed_at === null ? null : (summary.closed_at - summary.created_at) * 1000,
    verdict: summary.verdict ?? detail?.result?.verdict ?? null,
    result: detail?.result ?? null,
    failure: detail?.failure ?? undefined,
    detailed: detail != null
  };
}

class EvalRuns {
  suites = $state<Suite[]>([]);
  sessions = $state<AgentSession[]>([]);
  runs = $state<EvalRun[]>([]);
  /** The run open in evals, or null: none is opened until one is picked or linked. */
  selected = $state<string | null>(null);
  /** False until the suites' first live load settles; Home's list reads only these. */
  suitesLoaded = $state(false);
  /** What a screen reader hears when a run starts or ends: the console's status-message pattern. */
  announcement = $state("");
  /** Why the suites could not be read, said where they are listed; null once they are. */
  suitesError = $state<string | null>(null);
  /** Why the runs could not be read or polled, said over the run list; null once they are. */
  runsError = $state<string | null>(null);
  /** False until the first live load settles, so the panes don't flash their empty states. */
  loaded = $state(false);
  /** True while the run list is read again. */
  refreshing = $state(false);
  #api: AgentApi | null = null;
  #polling = false;
  /* Counts suite reads, so a read that started before a newer one never writes over it. */
  #suitesRead = 0;

  get current(): EvalRun | null {
    return this.runs.find((r) => r.id === this.selected) ?? null;
  }

  /** The name a suite is shown by: its label, or its key for a suite no longer registered. */
  suiteName(key: string): string {
    return this.suites.find((s) => s.key === key)?.name ?? key;
  }

  /** Read suites, sessions and runs from `api`, once per `api`: every eval pane calls this as it
      mounts. */
  connect(api: AgentApi): Promise<void> {
    if (this.#api !== api || !this.#loading) {
      this.#api = api;
      this.#loading = this.#load(api);
    }
    return this.#loading;
  }

  #loading: Promise<void> | null = null;
  #suitesApi: AgentApi | null = null;

  /** Read only the registered suites from `api`, once per `api`: Home lists them without their
      runs. `connect` reads them again with everything else. */
  async loadSuites(api: AgentApi): Promise<void> {
    if (this.#suitesApi === api) return;
    this.#suitesApi = api;
    await this.refreshSuites(api);
  }

  /** Read the registered suites again. */
  async refreshSuites(api: AgentApi | null = this.#suitesApi ?? this.#api): Promise<void> {
    if (!api) return;
    const read = ++this.#suitesRead;
    try {
      const suites = (await api.listEvalSuites()).eval_suites.map(suiteOf);
      if (read !== this.#suitesRead) return;
      this.suites = suites;
      this.suitesError = null;
    } catch (error) {
      if (read === this.#suitesRead) this.suitesError = messageOf(error);
    } finally {
      this.suitesLoaded = true;
    }
  }

  /** Register every suite, or none, then read the list again. Throws the server's refusal. */
  async registerSuites(api: AgentApi, registrations: AgentRegistration[]): Promise<void> {
    await api.registerEvalSuites(registrations);
    await this.refreshSuites(api);
  }

  /** Stop `key` starting new runs; it and its runs stay listed. Throws the server's refusal. */
  async retireSuite(api: AgentApi, key: string): Promise<void> {
    await api.retireEvalSuite(key);
    await this.refreshSuites(api);
  }

  /** Register `key` again as it was registered, which makes it active. */
  async restoreSuite(api: AgentApi, key: string): Promise<void> {
    await this.registerSuites(api, [await api.evalSuiteRegistration(key)]);
  }

  /** Remove `key`: it and its runs leave the lists, as the server's run list leaves them out. */
  async deleteSuite(api: AgentApi, key: string): Promise<void> {
    await api.deleteEvalSuite(key);
    this.runs = this.runs.filter((run) => run.suite !== key);
    if (this.current === null) this.selected = null;
    await this.refreshSuites(api);
  }

  async #load(api: AgentApi): Promise<void> {
    await Promise.all([this.refreshSuites(api), this.#readRuns(api)]);
  }

  /** Read the sessions and the runs again: the run list's refresh. */
  async refreshRuns(): Promise<void> {
    if (!this.#api || this.refreshing) return;
    this.refreshing = true;
    try {
      await this.#readRuns(this.#api);
    } finally {
      this.refreshing = false;
    }
  }

  async #readRuns(api: AgentApi): Promise<void> {
    try {
      const [sessions, runs] = await Promise.all([api.listSessions(), api.listEvalRuns()]);
      this.sessions = sessions.sessions.map((s) => ({ ...sessionStub(s.workflow_id, "", s.title), agent: s.label }));
      const titles = new Map(this.sessions.map((s) => [s.workflowId, s.title]));
      const known = new Map(this.runs.map((r) => [r.id, r]));
      /* The list is one request: each row's verdict comes with it, and a run's result is read
         only when it is opened. A result already read is kept while its run stays finished. */
      const listed = runs.evals.map((r) => {
        const run = liveRun(r, sessionStub(r.source?.workflow_id ?? null, r.source?.run_id ?? "", titles.get(r.source?.workflow_id ?? "")));
        const kept = known.get(run.id);
        return kept?.detailed && kept.status === run.status ? { ...run, result: kept.result, failure: kept.failure, detailed: true } : run;
      });
      /* A run started here can be missing from a list read just after it: visibility lags the start. */
      const ids = new Set(listed.map((r) => r.id));
      const starting = this.runs.filter((r) => r.status === "running" && !ids.has(r.id));
      this.runs = [...starting, ...listed];
      this.runsError = null;
      this.#poll();
    } catch (error) {
      this.runsError = messageOf(error);
    } finally {
      this.loaded = true;
    }
  }

  /** How many turns `sessionId` has completed, from its status: the run form's turn picker.
      Throws when the status can't be read. */
  async completedTurns(sessionId: string): Promise<number> {
    if (!this.#api) throw new Error("The evals have not loaded yet.");
    const status = await this.#api.agentStatus(sessionId);
    return Math.max(0, status.current_turn - (status.turn_active ? 1 : 0));
  }

  #reading = new Set<string>();

  /** Read the result or failure of the finished run `id`, once: the results pane asks as it
      opens one. */
  async loadResult(id: string): Promise<void> {
    const run = this.runs.find((r) => r.id === id);
    if (!this.#api || !run || run.detailed || run.readError || run.status === "running" || this.#reading.has(id)) return;
    this.#reading.add(id);
    try {
      await this.#refresh(run);
    } catch (error) {
      this.#update(id, { readError: messageOf(error) });
    } finally {
      this.#reading.delete(id);
    }
  }

  /** Read the result of `id` again, after its read failed. */
  retryResult(id: string): Promise<void> {
    this.#update(id, { readError: undefined });
    return this.loadResult(id);
  }

  #update(id: string, change: Partial<EvalRun>): void {
    this.runs = this.runs.map((r) => (r.id === id ? { ...r, ...change } : r));
  }

  /** Read `run` again, into the store's runs. */
  async #refresh(run: EvalRun): Promise<void> {
    const detail = await this.#api!.getEvalRun(run.workflowId, run.id);
    if (!detail) {
      /* Gone from the server: deleted, or its suite was. Said in its pane, and no longer polled. */
      this.#update(run.id, { readError: "The server no longer has this run." });
      return;
    }
    const updated = liveRun(detail.run, run.session, detail);
    const ended = run.status === "running" && updated.status !== "running";
    if (ended) updated.finishedAt = Date.now();
    // A new array, so the runs table sees the change.
    this.runs = this.runs.map((r) => (r.id === run.id ? updated : r));
    if (ended) this.#announceEnd(updated);
  }

  #poll(): void {
    const polled = (r: EvalRun): boolean => r.status === "running" && !r.readError;
    if (this.#polling || !this.runs.some(polled)) return;
    this.#polling = true;
    setTimeout(async () => {
      try {
        await Promise.all(this.runs.filter(polled).map((r) => this.#refresh(r)));
      } catch (error) {
        this.runsError = messageOf(error);
      } finally {
        this.#polling = false;
        this.#poll();
      }
    }, POLL_MS);
  }

  #announceEnd(run: EvalRun): void {
    const what = `${this.suiteName(run.suite)} on turn ${run.turn} of ${markdownToText(run.session.title)}`;
    this.announcement = run.status === "failed" || !run.result ? `Failed: ${what}.` : `Completed, ${rollup(scoresOf(run.result)).tally}: ${what}.`;
  }

  /** Start the suite on a session's turn. Throws why it could not be started. */
  async start(session: AgentSession, turn: number, suite: string): Promise<void> {
    const what = `${this.suiteName(suite)} on turn ${turn} of ${markdownToText(session.title)}`;
    if (!this.#api) throw new Error("The evals have not loaded yet.");
    const summary = await this.#api.startEvalRun({ suite, session_id: session.workflowId, turn_number: turn });
    const run = liveRun(summary, { ...session, runId: summary.source?.run_id ?? session.runId });
    this.runs = [run, ...this.runs.filter((r) => r.id !== run.id)];
    this.selected = run.id;
    this.announcement = `Running ${what}.`;
    this.#poll();
  }
}

export const evals = new EvalRuns();
