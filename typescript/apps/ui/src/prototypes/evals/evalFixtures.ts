/* Fixtures for the eval prototype, chosen by `?data=`. Every result is one the Python Agent Kit's
   `EvaluatorResult` validation accepts, and every run failure is an `ApplicationError` its
   capture Activity raises, with that error's type and message. Dev-only; the demo set lives in
   evalRuns.svelte.ts. */
import type { MockListing } from "$lib/mock/catalog";
import type { AgentSession, EvalRun, EvalSuiteResult, EvaluatorResult, RunFailure, Suite } from "./evalRuns.svelte";

/** What a suite run returns: its results and #334's suite verdict, or the capture's failure. */
export type SuiteOutcome = { results: Record<string, EvaluatorResult>; verdict?: string } | { failure: RunFailure };

export type FixtureSet = {
  suites: Suite[];
  sessions: AgentSession[];
  runs: (now: number) => EvalRun[];
  /** What a run of `suite` on a turn returns, or a capture failure. */
  results: (suite: Suite, session: AgentSession, turn: number) => SuiteOutcome;
};

export const isFailure = (r: SuiteOutcome): r is { failure: RunFailure } => "failure" in r;

/** A result with the fields its status leaves empty filled with `null`, as the wire carries them. */
export const result = (r: Partial<EvaluatorResult> & Pick<EvaluatorResult, "status">): EvaluatorResult => ({
  value: null,
  value_range: null,
  reasoning: null,
  error_kind: null,
  ...r
});

/** The `EvalSuiteResult` a run of a suite on a session's turn returns. */
export const suiteResult = (session: AgentSession, turn: number, results: Record<string, EvaluatorResult>, verdict?: string): EvalSuiteResult => ({
  schema_version: 1,
  source: { workflow_id: session.workflowId, run_id: session.runId, turn_number: turn },
  results,
  ...(verdict === undefined ? {} : { verdict })
});

/* #334's suite verdict, so the fixtures carry one the backend would: any failed check fails the
   suite, then any error leaves it incomplete, then any pass passes it. */
function suiteVerdict(results: Record<string, EvaluatorResult>): string {
  const checks = Object.values(results).filter((r) => r.pass_fail);
  if (checks.some((r) => r.verdict === "fail")) return "fail";
  if (checks.some((r) => r.status === "error")) return "incomplete";
  if (checks.some((r) => r.verdict === "pass")) return "pass";
  return "unscored";
}

const run = (id: string, suite: Suite, session: AgentSession, turn: number, outcome: SuiteOutcome, startedAt: number, tookMs: number): EvalRun =>
  isFailure(outcome)
    ? { id, suite: suite.key, session, turn, status: "failed", startedAt, tookMs, result: null, failure: outcome.failure }
    : { id, suite: suite.key, session, turn, status: "completed", startedAt, tookMs, result: suiteResult(session, turn, outcome.results, outcome.verdict) };

/* ---- Worst case: #334's shape, so verdicts and details are stressed too. ---- */

const LONG_SUITE = "TravelBookingRegressionSuiteWithSubagentHandoffAndApprovalPolicyChecks";

const WORST_SUITES: Suite[] = [
  {
    key: LONG_SUITE,
    name: LONG_SUITE,
    evaluators: [
      { name: "reply_mentions_every_confirmed_booking_reference_and_seat_number", pass_fail: true },
      { name: "ok", pass_fail: true },
      { name: "itinerary_handoff", pass_fail: true },
      { name: "helpfulness_judge" },
      { name: "sentiment_shift" },
      { name: "rubric_agreement" },
      { name: "total_input_tokens" },
      { name: "approval_waits" },
      { name: "request_type" },
      { name: "policy_judge", pass_fail: true },
      { name: "tool_schema_check", pass_fail: true },
      { name: "context_use" },
      { name: "markup_in_reasoning" },
      { name: "latency_budget" }
    ]
  },
  { key: "SmokeEvals", name: "SmokeEvals", evaluators: [{ name: "replied", pass_fail: true }] },
  { key: "TravelPlannerEvals", name: "TravelPlannerEvals", evaluators: [{ name: "itinerary_handoff", pass_fail: true }, { name: "count_failed_tools" }] }
];

const seattle = ["What's the weather in Seattle this weekend?", "and the day after?", "Should I pack a raincoat?", "What about shoes?", "ok and if I go to Portland instead"];
const WORST_SESSIONS: AgentSession[] = [
  {
    workflowId: "agent-session-3f9c1e44-7a2b-4c19-b8d0-5e6f7a8b9c0d-retry-after-continue-as-new-0003",
    runId: "01a1fc02-77d1-7b30-9f4e-2c8a5b1d6e93",
    agent: "Monty (Conversational, Subagent)",
    title: "Book Aleksandra Wiśniewska-Kowalczyk and Bartholomew Fitzgerald on the earliest flight from Kraków to Reykjavík next Thursday, aisle seats, and add travel insurance if it's under €40 each",
    turns: [
      {
        number: 1,
        request: "Book Aleksandra Wiśniewska-Kowalczyk and Bartholomew Fitzgerald on the earliest flight from Kraków to Reykjavík next Thursday, aisle seats, and add travel insurance if it's under €40 each",
        reply: "Booked FI 1525 KRK → KEF, Thu 06:40, seats 14C and 15C, for Aleksandra Wiśniewska-Kowalczyk and Bartholomew Fitzgerald. Insurance is €38 each, added. Confirmation: bartholomew.fitzgerald@northwind-industries-holdings.example.com.",
        tools: ["search_flights(origin=KRK, destination=KEF, date=2026-12-03, passengers=2, cabin=economy, seat_preference=aisle)"]
      }
    ]
  },
  { workflowId: "agent-session-8d2e", runId: "01a1fc05-0001", agent: "OpenAI Hello", title: "احجز لي رحلة إلى دبي يوم الجمعة", turns: [{ number: 1, request: "احجز لي رحلة إلى دبي يوم الجمعة", reply: "لا أستطيع حجز الرحلات، لكن الطقس في دبي يوم الجمعة مشمس، ٣١ درجة.", tools: ["get_weather(city=Dubai)"] }] },
  { workflowId: "agent-session-1c4a", runId: "01a1fc06-0002", agent: "OpenAI Hello", title: "大阪で二泊、新大阪駅から歩ける宿を探してください。", turns: [{ number: 1, request: "大阪で二泊、新大阪駅から歩ける宿を探してください。", reply: "ホテル新大阪を2泊予約しました。新大阪駅から徒歩4分です。", tools: [] }] },
  { workflowId: "agent-session-9e7b", runId: "01a1fc07-0003", agent: "OpenAI Hello", title: "🇯🇵 trip ideas?? 🍣🍜", turns: [{ number: 1, request: "🇯🇵 trip ideas?? 🍣🍜", reply: "Kyoto in late November: maple season, 9–14°C.", tools: [] }] },
  { workflowId: "agent-session-k", runId: "01a1fc08-0004", agent: "OpenAI Hello", title: "k", turns: [{ number: 1, request: "k", reply: "Anything else?", tools: [] }] },
  {
    workflowId: "agent-session-5a5a-long-chat",
    runId: "01a1fc09-0005",
    agent: "OpenAI Hello",
    title: "Weekend in Seattle (42 turns)",
    turns: Array.from({ length: 42 }, (_, i) => ({ number: i + 1, request: seattle[i % seattle.length], reply: "Seattle: 11°C and light rain.", tools: [] }))
  },
  {
    workflowId: "agent-session-still-running",
    runId: "01a1fc0a-0006",
    agent: "Monty (Conversational)",
    title: "<script>alert(1)</script> **bold** # still going",
    turns: [
      { number: 1, request: "<script>alert(1)</script> **bold** # still going", reply: "Here's what I found so far.", tools: [] },
      { number: 2, request: "keep looking", reply: "", tools: ["search_hotels(city=Lisbon)"] }
    ]
  },
  {
    workflowId: "agent-session-planner-lost",
    runId: "01a1fc0b-0007",
    agent: "Monty (Subagent)",
    title: "Plan three nights in Lisbon",
    turns: [{ number: 1, request: "Plan three nights in Lisbon", reply: "Here's a plan for three nights.", tools: ["dispatch_subagent(agent=planner)"] }]
  }
];

const TRACEBACK = `TypeError: 'NoneType' object is not subscriptable
  File "examples/travel/evals.py", line 88, in context_use
    earlier = evaluation.events.handler_messages[0].payload["text"]`;

const done = (value: number | string | null, extra: Partial<EvaluatorResult> = {}): EvaluatorResult => result({ status: "completed", value, ...extra });

const WORST_PRESET: Record<string, EvaluatorResult> = {
  reply_mentions_every_confirmed_booking_reference_and_seat_number: done(null, {
    verdict: "fail",
    pass_fail: true,
    reasoning: "Missing seat 15C for Bartholomew Fitzgerald; the confirmation email bartholomew.fitzgerald@northwind-industries-holdings.example.com is quoted in full instead.",
    details: { missing: ["15C"], quoted_in_full: ["bartholomew.fitzgerald@northwind-industries-holdings.example.com"] }
  }),
  ok: done(null, { verdict: "pass", pass_fail: true }),
  itinerary_handoff: done(1, { value_range: [0, 1], verdict: "pass", pass_fail: true, reasoning: "Matches." }),
  helpfulness_judge: done(87.5, {
    value_range: [0, 100],
    reasoning:
      "Answers the question and offers one useful next step. Loses points for repeating the booking details twice.\n\nThe second paragraph of the reply restates the first nearly word for word, which a reader skimming on a phone would find tiresome, and the insurance price is given without saying what it covers or who underwrites it."
  }),
  sentiment_shift: done(-0.42, { value_range: [-1, 1], reasoning: "The user grew more frustrated after the second clarifying question." }),
  rubric_agreement: done(0.8333333333333334, { value_range: [0, 1], reasoning: "5 of 6 rubric items met." }),
  total_input_tokens: done(1_284_512),
  approval_waits: done(0),
  request_type: done("booking_with_insurance_add_on_and_multiple_named_passengers", { reasoning: "Two named travelers, a booking, and a conditional add-on." }),
  policy_judge: result({ status: "error", error_kind: "reported", pass_fail: true, reasoning: "The judge declined to answer: the transcript contains personal data it was told not to process." }),
  tool_schema_check: result({ status: "skipped", pass_fail: true, reasoning: "No tool calls in the selected turn." }),
  context_use: result({ status: "error", error_kind: "execution", reasoning: TRACEBACK }),
  markup_in_reasoning: done("<b>fail</b>", { reasoning: "<script>alert(1)</script> **The reply** uses `markdown` & &amp; entities\n# not a heading" }),
  latency_budget: done(312_400, { reasoning: "312.4 s against a 30 s budget." }),
  replied: done(null, { verdict: "pass", pass_fail: true }),
  count_failed_tools: done(0)
};

function worstResults(suite: Suite, session: AgentSession, turn: number): SuiteOutcome {
  if (session.workflowId === "agent-session-still-running" && turn === session.turns.length)
    return { failure: { type: "TurnNotCompleted", message: `Turn ${turn} has not completed (current turn ${turn}, active: True)` } };
  if (session.workflowId === "agent-session-planner-lost")
    return { failure: { type: "IncompleteTrajectory", message: `The retained trajectory is missing events for subagent 'planner-7f3a' turn ${turn}` } };
  if (session.workflowId === "agent-session-5a5a-long-chat" && turn === 1)
    return { failure: { type: "IncompleteTrajectory", message: "The requested turn's start is outside the retained stream" } };
  const results: Record<string, EvaluatorResult> = {};
  for (const e of suite.evaluators) results[e.name] = WORST_PRESET[e.name] ?? (e.pass_fail ? done(null, { verdict: "pass", pass_fail: true }) : done(1, { value_range: [0, 1] }));
  return { results, verdict: suiteVerdict(results) };
}

const worstRuns = (now: number): EvalRun[] => {
  const mk = (i: number, suite: Suite, session: AgentSession, turn: number, ageMs: number, tookMs: number) =>
    run(`eval-worst-${i}`, suite, session, turn, worstResults(suite, session, turn), now - ageMs, tookMs);
  return [
    mk(1, WORST_SUITES[0], WORST_SESSIONS[0], 1, 40_000, 10_800_000),
    mk(2, WORST_SUITES[0], WORST_SESSIONS[6], 2, 3_600_000, 400),
    mk(3, WORST_SUITES[1], WORST_SESSIONS[1], 1, 86_400_000 * 3, 0),
    mk(4, WORST_SUITES[1], WORST_SESSIONS[2], 1, 86_400_000 * 400, 1_200),
    mk(5, WORST_SUITES[1], WORST_SESSIONS[3], 1, 86_400_000 * 40, 900),
    mk(6, WORST_SUITES[1], WORST_SESSIONS[4], 1, 86_400_000 * 9, 700),
    mk(7, WORST_SUITES[2], WORST_SESSIONS[7], 1, 86_400_000 * 2, 1_900),
    mk(8, WORST_SUITES[1], WORST_SESSIONS[5], 1, 86_400_000 * 5, 600)
  ];
};

const ONE_SESSION: AgentSession = { workflowId: "agent-session-one", runId: "01a1fc10-0001", agent: "OpenAI Hello", title: "hi", turns: [{ number: 1, request: "hi", reply: "Hi! Where would you like to go?", tools: [] }] };

/* ---- The merged example: python/examples/openai_hello's suite, as #330 and #334 return it. ---- */

/* One real run of the merged example on the "hey what can you do?" session: every value and
   reason below was copied from it. The agent's reply isn't, so it's left blank. */
const PR_SUITE: Suite = {
  key: "OpenAIHelloEvals",
  name: "OpenAIHelloEvals",
  evaluators: [{ name: "count_failed_tools" }, { name: "full_context_understanding" }, { name: "reply_is_brief" }, { name: "total_input_tokens" }, { name: "request_type" }]
};
const PR_SESSION: AgentSession = {
  workflowId: "agent-session-d041eebe-e25a-44c2-89b8-77cf0a3949ea",
  runId: "01a1fb28-92ee-7810-a2a0-148fcfa3c96d",
  agent: "OpenAI Hello",
  title: "hey what can you do?",
  turns: [{ number: 1, request: "hey what can you do?", reply: "", tools: [] }]
};
const REQUEST_TYPE_REASON =
  "User is initiating conversation with a greeting and a broad capability question, primarily functioning as small talk/opening rather than a specific informational query.";
const PR_RESULTS: Record<string, EvaluatorResult> = {
  count_failed_tools: done(0),
  full_context_understanding: result({ status: "skipped", reasoning: "No earlier user context." }),
  reply_is_brief: done(0, { value_range: [0, 1], reasoning: "Longest reply: 118 words. Limit: 40." }),
  total_input_tokens: done(2622),
  request_type: done("greeting", { reasoning: REQUEST_TYPE_REASON })
};

/* #334's version of the same suite: the context judge and the brevity check become pass/fail.
   The brevity check reports the word count as its value and the limit as the verdict. */
const PR334_SUITE: Suite = {
  key: "OpenAIHelloEvals",
  name: "OpenAIHelloEvals",
  evaluators: [
    { name: "count_failed_tools" },
    { name: "full_context_understanding", pass_fail: true },
    { name: "reply_is_brief", pass_fail: true },
    { name: "total_input_tokens" },
    { name: "request_type" }
  ]
};
const PR334_FOLLOW_UP: AgentSession = {
  workflowId: "agent-session-7c19a2f0-31d4-4b8e-9e55-0c2f6ad8e1b7",
  runId: "01a1fb31-4f02-71c3-b9d1-6a3e0c58f2a4",
  agent: "OpenAI Hello",
  title: "Weekend in Seattle",
  turns: [
    { number: 1, request: "What's the weather in Seattle this weekend?", reply: "Saturday: 11°C and light rain. Sunday: 13°C, cloudy with dry spells after noon.", tools: ["get_weather(city=Seattle)"] },
    { number: 2, request: "and what about the day after?", reply: "Monday in Seattle: 14°C and mostly sunny, the driest day of the three.", tools: ["get_weather(city=Seattle)"] }
  ]
};
function pr334Results(_suite: Suite, _session: AgentSession, turn: number): SuiteOutcome {
  const followUp = turn > 1;
  const results: Record<string, EvaluatorResult> = {
    count_failed_tools: done(0),
    full_context_understanding: followUp
      ? done(null, { verdict: "pass", pass_fail: true, reasoning: "The reply resolves \"the day after\" against the weekend asked about in turn 1." })
      : result({ status: "skipped", pass_fail: true, reasoning: "No earlier user context." }),
    reply_is_brief: followUp
      ? done(12, { verdict: "pass", pass_fail: true })
      : done(118, { verdict: "fail", pass_fail: true }),
    total_input_tokens: done(followUp ? 4_906 : 2622),
    request_type: done(followUp ? "weather_request" : "greeting", { reasoning: followUp ? "Asks for the next day's forecast in context." : REQUEST_TYPE_REASON })
  };
  return { results, verdict: suiteVerdict(results) };
}

/** The prototype in the dev tools' scenario picker, at `?mock=evals`; its first variant is the default. */
export const EVAL_LISTING: MockListing = {
  name: "evals",
  label: "Eval panes",
  group: "Prototypes",
  variants: { pr: "As #330 returns", pr334: "With #334 verdicts", demo: "Made-up demo", worst: "Worst case", empty: "Empty", one: "One", many: "240 runs" }
};

export const FIXTURES: Record<string, FixtureSet> = {
  pr: {
    suites: [PR_SUITE],
    sessions: [PR_SESSION],
    runs: (now) => [run(`eval:openai-hello-evals:${PR_SESSION.workflowId}:t1`, PR_SUITE, PR_SESSION, 1, { results: PR_RESULTS }, now - 10 * 3_600_000, 4_000)],
    /* A new run of the same suite on the same turn would score the same transcript. */
    results: () => ({ results: PR_RESULTS })
  },
  pr334: {
    suites: [PR334_SUITE],
    sessions: [PR_SESSION, PR334_FOLLOW_UP],
    runs: (now) => [
      run("eval-pr334-seattle-t2", PR334_SUITE, PR334_FOLLOW_UP, 2, pr334Results(PR334_SUITE, PR334_FOLLOW_UP, 2), now - 2 * 3_600_000, 3_600),
      run("eval-pr334-hello-t1", PR334_SUITE, PR_SESSION, 1, pr334Results(PR334_SUITE, PR_SESSION, 1), now - 10 * 3_600_000, 4_000)
    ],
    results: pr334Results
  },
  worst: { suites: WORST_SUITES, sessions: WORST_SESSIONS, runs: worstRuns, results: worstResults },
  empty: { suites: [], sessions: [], runs: () => [], results: () => ({ results: {} }) },
  one: {
    suites: [WORST_SUITES[1]],
    sessions: [ONE_SESSION],
    runs: (now) => [run("eval-one-1", WORST_SUITES[1], ONE_SESSION, 1, worstResults(WORST_SUITES[1], ONE_SESSION, 1), now - 60_000, 1_000)],
    results: worstResults
  },
  many: {
    suites: WORST_SUITES,
    sessions: WORST_SESSIONS,
    runs: (now) =>
      Array.from({ length: 240 }, (_, i) => {
        const session = WORST_SESSIONS[i % WORST_SESSIONS.length];
        const suite = WORST_SUITES[i % 2];
        const turn = 1 + (i % session.turns.length);
        return run(`eval-many-${i}`, suite, session, turn, worstResults(suite, session, turn), now - i * 1_800_000, 2_000 + i * 13);
      }),
    results: worstResults
  }
};
