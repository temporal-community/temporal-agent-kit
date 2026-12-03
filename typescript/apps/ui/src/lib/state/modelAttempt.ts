/**
 * How one model call went, in the words every view uses for it.
 *
 * A model call made inside a Temporal activity is retried when it fails, and every attempt
 * repeats the whole request as its own interaction: the attempts share a `retry_key`, count up
 * in `attempt`, and the highest one supersedes the rest. An attempt's end says how it went
 * (`outcome`), why it failed (`error`) and whether Temporal will try again (`will_retry`).
 *
 * Events replayed from before these fields existed lack them, as does a producer that cannot
 * tell; either reads as unknown here, which every view draws exactly as it did before.
 */
import type { AgentSseEventMap } from "$lib/api/types";

export type ModelOutcome = NonNullable<AgentSseEventMap["model_interaction_ended"]["outcome"]>;

export interface ModelAttemptStart {
  /** The call the attempt belongs to; null when unknown, so it is linked to no other. */
  retryKey: string | null;
  /** 1-based; null when unknown. */
  attempt: number | null;
}

export interface ModelAttemptEnd {
  outcome: ModelOutcome | null;
  error: string | null;
  willRetry: boolean | null;
}

type StartData = Partial<Pick<AgentSseEventMap["model_interaction_started"], "retry_key" | "attempt">>;
type EndData = Partial<Pick<AgentSseEventMap["model_interaction_ended"], "outcome" | "error" | "will_retry">>;

const OUTCOMES = new Set<string>(["ok", "error", "timeout", "cancelled"]);

export function attemptStart(data: StartData): ModelAttemptStart {
  return {
    retryKey: typeof data.retry_key === "string" && data.retry_key ? data.retry_key : null,
    attempt: typeof data.attempt === "number" && Number.isInteger(data.attempt) && data.attempt > 0 ? data.attempt : null
  };
}

export function attemptEnd(data: EndData): ModelAttemptEnd {
  return {
    outcome: typeof data.outcome === "string" && OUTCOMES.has(data.outcome) ? (data.outcome as ModelOutcome) : null,
    error: typeof data.error === "string" && data.error.trim() ? data.error.trim() : null,
    willRetry: typeof data.will_retry === "boolean" ? data.will_retry : null
  };
}

/** An error or a timeout: drawn as a failure. A cancelled call did not fail; it was stopped. */
export function attemptFailed(outcome: ModelOutcome | null): boolean {
  return outcome === "error" || outcome === "timeout";
}

/** "attempt 2"; empty for a first attempt or an unknown one, which need no number. */
export function attemptLabel(attempt: number | null | undefined): string {
  return attempt != null && attempt > 1 ? `attempt ${attempt}` : "";
}

/**
 * The outcome in a word or two, lower case: "failed", "timed out, retrying", "failed, retried",
 * "cancelled". Empty for a call that completed, or whose outcome is unknown.
 *
 * `retried` is for an attempt a later one has since superseded, which says it in the past tense
 * whether or not its own end announced the retry.
 */
export function outcomeWords(end: ModelAttemptEnd, retried = false): string {
  const failed = end.outcome === "timeout" ? "timed out" : end.outcome === "error" ? "failed" : "";
  if (end.outcome === "cancelled") return retried ? "cancelled, retried" : "cancelled";
  if (!failed) return retried ? "retried" : "";
  if (retried) return `${failed}, retried`;
  return end.willRetry ? `${failed}, retrying` : failed;
}

/** `outcomeWords` with a capital, and the error after it when there is one: "Failed, retrying: 503 …". */
export function failureDetail(end: ModelAttemptEnd, retried = false): string {
  const words = outcomeWords(end, retried);
  const head = words ? words[0]!.toUpperCase() + words.slice(1) : "";
  if (!end.error) return head;
  return head ? `${head}: ${end.error}` : end.error;
}
