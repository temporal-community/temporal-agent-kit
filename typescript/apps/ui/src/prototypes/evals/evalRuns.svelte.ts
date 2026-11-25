import { FIXTURES, isFailure, result, suiteResult, type SuiteOutcome } from "./evalFixtures";
import { markdownToText } from "$lib/components/chat/MarkdownMessage.svelte";
import { AlertTriangle, CheckCircle2, CircleAlert, CircleDashed, XCircle } from "@lucide/svelte";

/* Prototype state: starting an eval suite on one turn of a session, and reading its results.
   The types mirror the Python Agent Kit's wire shapes, field for field: `EvaluatorResult` and
   `EvalSuiteResult` as merged in #330, with #334's verdicts optional so data from either reads.
   Nothing here or in the panes knows an evaluator, suite or agent by name. Dev-only. */

/** One evaluator's outcome, as `EvaluatorResult` serializes. */
export type EvaluatorResult = {
  status: "completed" | "skipped" | "error";
  value: number | string | null;
  value_range: [number, number] | null;
  reasoning: string | null;
  error_kind: "reported" | "execution" | null;
  /** #334: set only by an evaluator declared `pass_fail=True`. */
  verdict?: "pass" | "fail" | null;
  /** #334: structured evidence beside the value. */
  details?: Record<string, unknown> | null;
  /** #334: whether the evaluator was declared `pass_fail=True`. */
  pass_fail?: boolean;
};

/** A suite run's return value, as `EvalSuiteResult` serializes. */
export type EvalSuiteResult = {
  schema_version: number;
  source: { workflow_id: string; run_id: string; turn_number: number };
  results: Record<string, EvaluatorResult>;
  /** #334: "pass", "fail", "incomplete" or "unscored"; drawn as given, so a new word still reads. */
  verdict?: string;
};

/** A suite run that failed before any evaluator ran: the capture Activity's `ApplicationError`. */
export type RunFailure = { type: string; message: string };

/* No API lists suites yet. This is what a listing could report from the declarations alone:
   the suite's Workflow type and its evaluators' names, and with #334 which ones are pass/fail. */
export type Suite = {
  name: string;
  evaluators: { name: string; pass_fail?: boolean }[];
};

export type Turn = { number: number; request: string; reply: string; tools: string[] };
export type AgentSession = { workflowId: string; runId: string; agent: string; title: string; turns: Turn[] };

export type EvalRun = {
  id: string;
  suite: string;
  session: AgentSession;
  turn: number;
  status: "running" | "completed" | "failed";
  startedAt: number;
  tookMs: number | null;
  result: EvalSuiteResult | null;
  failure?: RunFailure;
  /** When it finished while the page was open, so Scores can draw its glyphs in once. */
  finishedAt?: number;
};

/* Shaped like python/examples/openai_hello's suite as merged: five Activity evaluators. */
const DEMO_SUITES: Suite[] = [
  {
    name: "OpenAIHelloEvals",
    evaluators: [{ name: "count_failed_tools" }, { name: "full_context_understanding" }, { name: "reply_is_brief" }, { name: "total_input_tokens" }, { name: "request_type" }]
  }
];

const DEMO_SESSIONS: AgentSession[] = [
  {
    workflowId: "agent-session-d041eebe-e25a-44c2-89b0-77cf0a3949ea",
    runId: "01a1fb28-92ee-7810-a2a0-148fcfa3c96d",
    agent: "OpenAI Hello",
    title: "hey what can you do?",
    turns: [
      {
        number: 1,
        request: "hey what can you do?",
        reply:
          "Hi! I'm a small demo assistant built on the OpenAI Agents SDK and running durably on Temporal. I can chat in plain text and look up the current weather for any city with my get_weather tool. Ask me something like \"What's the weather in Lisbon?\" or \"Is it colder in Oslo or Helsinki right now?\" and I'll check. I can also explain what I'm doing as I go, answer general questions, and keep track of what we talked about earlier in this conversation, so follow-ups like \"and tomorrow?\" work too.",
        tools: []
      }
    ]
  },
  {
    workflowId: "agent-session-7c19a2f0-31d4-4b8e-9e55-0c2f6ad8e1b7",
    runId: "01a1fb31-4f02-71c3-b9d1-6a3e0c58f2a4",
    agent: "OpenAI Hello",
    title: "Weekend in Seattle",
    turns: [
      { number: 1, request: "What's the weather in Seattle this weekend?", reply: "Saturday: 11°C and light rain. Sunday: 13°C, cloudy with dry spells after noon.", tools: ["get_weather(city=Seattle)"] },
      { number: 2, request: "and what about the day after?", reply: "Monday in Seattle: 14°C and mostly sunny, the driest day of the three.", tools: ["get_weather(city=Seattle)"] },
      { number: 3, request: "Should I pack a raincoat?", reply: "Yes. Saturday has steady rain, so bring a light raincoat; Monday you won't need it.", tools: [] }
    ]
  },
  {
    workflowId: "agent-session-5be0c917-8d26-4a61-a0f3-91e7d2c4b085",
    runId: "01a1fb3c-0b77-7e48-8c12-5d9a3f60e1c2",
    agent: "OpenAI Hello",
    title: "can you book me a flight to Tokyo?",
    turns: [
      {
        number: 1,
        request: "can you book me a flight to Tokyo?",
        reply: "I can't book flights; I can only check the weather. Tokyo today: 9°C and clear.",
        tools: ["get_weather(city=Tokyo)"]
      },
      { number: 2, request: "ok what about Osaka", reply: "Osaka today: 11°C, partly cloudy.", tools: ["get_weather(city=Osaka)", "get_weather(city=Osaka)"] }
    ]
  }
];

export type ScoreGlyph = "failed" | "passed" | "scored" | "error" | "blocked" | "skipped";

/** The glyph an evaluator's row draws. Every row has one, as every trace row does. Only the
    evaluator's own verdict says a result is good or bad; without one, a completed result is the
    muted check, since the console can't know whether its value is good. */
export function glyphFor(r: EvaluatorResult): ScoreGlyph {
  if (r.status === "skipped") return "skipped";
  if (r.status === "error") return r.error_kind === "execution" ? "blocked" : "error";
  if (r.verdict === "fail") return "failed";
  if (r.verdict === "pass") return "passed";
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

/** A result's state in its own words: its verdict when it has one, else its `status`, and for an
    error its `error_kind` too, so a word the console has never seen still reads as reported. */
export const scoreWord = (r: EvaluatorResult): string =>
  r.status === "completed" && r.verdict ? r.verdict : r.status === "error" && r.error_kind ? `${r.error_kind} error` : r.status;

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
export function rollup(results: Record<string, EvaluatorResult>): Outcome {
  const counts = countsOf(Object.values(results));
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
export function countsOf(results: EvaluatorResult[]): { word: string; glyph: ScoreGlyph; count: number }[] {
  const counts = new Map<string, { word: string; glyph: ScoreGlyph; count: number }>();
  for (const r of results) {
    const word = scoreWord(r);
    const entry = counts.get(word) ?? { word, glyph: glyphFor(r), count: 0 };
    entry.count += 1;
    counts.set(word, entry);
  }
  return [...counts.values()].sort((a, b) => RING_ORDER.indexOf(a.glyph) - RING_ORDER.indexOf(b.glyph));
}

/* What the merged example's evaluators would return for each demo turn, written out rather
   than worked out from the turn's text. */
const skippedContext = result({ status: "skipped", reasoning: "No earlier user context." });
const DEMO_RESULTS: Record<string, Record<string, EvaluatorResult>> = {
  "agent-session-d041eebe-e25a-44c2-89b0-77cf0a3949ea:1": {
    count_failed_tools: result({ status: "completed", value: 0 }),
    full_context_understanding: skippedContext,
    reply_is_brief: result({ status: "completed", value: 0, value_range: [0, 1], reasoning: "Longest reply: 87 words. Limit: 40." }),
    total_input_tokens: result({ status: "completed", value: 2_622 }),
    request_type: result({ status: "completed", value: "greeting", reasoning: "Opens with a greeting and a broad capability question rather than a specific request." })
  },
  "agent-session-7c19a2f0-31d4-4b8e-9e55-0c2f6ad8e1b7:2": {
    count_failed_tools: result({ status: "completed", value: 0 }),
    full_context_understanding: result({ status: "completed", value: 1, value_range: [0, 1], reasoning: "Carried Seattle and the weekend from turn 1 into this reply." }),
    reply_is_brief: result({ status: "completed", value: 1, value_range: [0, 1], reasoning: "Longest reply: 12 words. Limit: 40." }),
    total_input_tokens: result({ status: "completed", value: 4_906 }),
    request_type: result({ status: "completed", value: "weather_request", reasoning: "Asks for the next day's forecast, resolved against turn 1." })
  },
  /* The example's judges call OpenAI: on a worker without a key, the Activity raises. */
  "agent-session-5be0c917-8d26-4a61-a0f3-91e7d2c4b085:1": {
    count_failed_tools: result({ status: "completed", value: 0 }),
    full_context_understanding: skippedContext,
    reply_is_brief: result({ status: "completed", value: 1, value_range: [0, 1], reasoning: "Longest reply: 15 words. Limit: 40." }),
    total_input_tokens: result({ status: "completed", value: 2_377 }),
    request_type: result({
      status: "error",
      error_kind: "execution",
      reasoning: "OpenAIError: The api_key client option must be set either by passing api_key to the client or by setting the OPENAI_API_KEY environment variable"
    })
  }
};
/* A turn without written results gets the same shapes, with nothing judged from its text. */
const demoResults = (session: AgentSession, turn: number): Record<string, EvaluatorResult> =>
  DEMO_RESULTS[`${session.workflowId}:${turn}`] ?? {
    count_failed_tools: result({ status: "completed", value: 0 }),
    full_context_understanding: turn > 1 ? result({ status: "completed", value: 1, value_range: [0, 1], reasoning: "Used the earlier turns' context." }) : skippedContext,
    reply_is_brief: result({ status: "completed", value: 1, value_range: [0, 1], reasoning: "Longest reply: 14 words. Limit: 40." }),
    total_input_tokens: result({ status: "completed", value: 1_480 + turn * 1_142 }),
    request_type: result({ status: "completed", value: "general_question", reasoning: "A follow-up request." })
  };

const NOW = Date.now();

/* `?data=pr|pr334|demo|worst|empty|one|many` swaps the fixture set here, at the data boundary. */
const DATA = new URLSearchParams(location.search).get("data") ?? "pr";
const FIXTURE = FIXTURES[DATA];
export const SUITES: Suite[] = FIXTURE?.suites ?? DEMO_SUITES;
export const SESSIONS: AgentSession[] = FIXTURE?.sessions ?? DEMO_SESSIONS;
const outcomeFor = (suite: string, session: AgentSession, turn: number): SuiteOutcome =>
  FIXTURE ? FIXTURE.results(SUITES.find((s) => s.name === suite)!, session, turn) : { results: demoResults(session, turn) };

const demoRun = (id: string, session: AgentSession, turn: number, ageHours: number, tookMs: number): EvalRun => ({
  id,
  suite: "OpenAIHelloEvals",
  session,
  turn,
  status: "completed",
  startedAt: NOW - 3_600_000 * ageHours,
  tookMs,
  result: suiteResult(session, turn, demoResults(session, turn))
});

const initialRuns = (): EvalRun[] =>
  FIXTURE?.runs(NOW) ?? [
    demoRun("eval-hello-7c19a2f0-t2", DEMO_SESSIONS[1], 2, 9, 3_900),
    demoRun("eval-hello-d041eebe-t1", DEMO_SESSIONS[0], 1, 10, 4_200),
    demoRun("eval-hello-5be0c917-t1", DEMO_SESSIONS[2], 1, 26, 2_100)
  ];

class EvalRuns {
  runs = $state<EvalRun[]>(initialRuns());
  selected = $state<string | null>(this.runs[0]?.id ?? null);
  /** The one New eval run form: whether it's open and the suite it starts with. */
  draft = $state<{ open: boolean; suite: string }>({ open: false, suite: "" });
  /** What a screen reader hears when a run starts or ends: the console's status-message pattern. */
  announcement = $state("");

  /** Open the form, with `suite` chosen if given. */
  newRun(suite?: string): void {
    this.draft = { open: true, suite: suite ?? this.draft.suite };
  }

  get current(): EvalRun | null {
    return this.runs.find((r) => r.id === this.selected) ?? null;
  }


  /** Start the suite on a session's turn, the way `client.start_workflow(Suite.run, AgentTurn(...))` would. */
  start(session: AgentSession, turn: number, suite: string): EvalRun {
    const id = `eval-${suite.toLowerCase().replace(/[^a-z0-9]+/g, "-")}-${session.workflowId.slice(-8)}-t${turn}-${Math.random().toString(36).slice(2, 6)}`;
    const run: EvalRun = { id, suite, session, turn, status: "running", startedAt: Date.now(), tookMs: null, result: null };
    this.runs = [run, ...this.runs];
    this.selected = id;
    const what = `${suite} on turn ${turn} of ${markdownToText(session.title)}`;
    this.announcement = `Running ${what}.`;
    const live = () => this.runs.find((r) => r.id === id)!;
    setTimeout(() => {
      const r = live();
      const outcome = outcomeFor(suite, session, turn);
      if (isFailure(outcome)) {
        r.status = "failed";
        r.failure = outcome.failure;
      } else {
        r.status = "completed";
        r.result = suiteResult(session, turn, outcome.results, outcome.verdict);
      }
      r.tookMs = Date.now() - r.startedAt;
      r.finishedAt = Date.now();
      this.announcement = r.status === "failed" ? `Failed: ${what}.` : `Completed, ${rollup(r.result!.results).tally}: ${what}.`;
    }, 2_400);
    return run;
  }
}

export const evals = new EvalRuns();
