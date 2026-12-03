// Model-interaction events, and retry behaviour, for model calls made inside an activity (Python's
// integration_helpers/_model_interaction.py).
//
// A model call that fails inside an activity is retried by Temporal: each attempt runs the
// activity from scratch and repeats the whole request. Without help, a consumer of the event
// stream sees every attempt as an unrelated model interaction that "ended", with no sign that it
// failed, why, or that another attempt is coming. The helpers here fill that in:
//
// - `modelInteractionStarted` stamps the interaction with its `retry_key` and `attempt`, so a
//   consumer can tell that interactions are attempts of one call and that a later attempt
//   supersedes what an earlier one streamed.
// - `modelInteractionEnded` records how the call ended (`outcome`, `error`, `will_retry`) and
//   whether the provider had started responding (`response_started`), which tells a cost view
//   whether the failed attempt can have cost anything.
// - `ModelCallAttempt` is for integrations that run the provider call themselves (rather than
//   inside a framework's own activity). It ends the attempt shortly before its start-to-close
//   timeout, so the attempt fails cleanly on its own instead of being timed out by the server
//   while it keeps streaming (Temporal starts the next attempt at once, and the worker cancels the
//   old one only seconds later, so two attempts overlap and both bill). And it slows down, then
//   stops, retrying failures that happened after the provider had started responding: those are
//   the attempts that cost money, whereas a call that could not connect costs nothing and keeps
//   the retry policy's normal backoff.

import { ApplicationFailure, CancelledFailure, Context, type Info } from "@temporalio/activity";
import { TimeoutFailure, type Duration } from "@temporalio/common";
import { msToNumber } from "@temporalio/common/lib/time.js";
import type { StreamEventOf, TokenUsage } from "@temporalio/agent-kit/agent-protocol";

export type ModelInteractionStarted = StreamEventOf<"model_interaction_started">;
export type ModelInteractionEnded = StreamEventOf<"model_interaction_ended">;

/**
 * `ApplicationFailure.type` for a model call that `ModelCallAttempt` ended because the attempt was
 * about to reach its start-to-close timeout. Retryable.
 */
export const MODEL_CALL_TIMEOUT_ERROR_TYPE = "ModelCallTimeout";

/**
 * `ApplicationFailure.type` for a model call that failed after the provider had started responding
 * more times than `ModelCallRetryPolicy.costlyAttemptLimit` allows. Non-retryable.
 */
export const COSTLY_RETRIES_EXHAUSTED_ERROR_TYPE = "ModelCallCostlyRetriesExhausted";

const MAX_ERROR_CHARS = 500;
const REDACTIONS: readonly (readonly [RegExp, string])[] = [
  [/\b(key|api[_-]?key|token|access_token|secret)=([^&\s"']+)/gi, "$1=[redacted]"],
  [/\bbearer\s+[A-Za-z0-9._~+/=-]+/gi, "Bearer [redacted]"],
  [/\bAIza[0-9A-Za-z_-]{20,}/g, "[redacted]"],
  [/\bsk-[A-Za-z0-9_-]{16,}/g, "[redacted]"],
];
// Heartbeat-details key carrying the running count of costly failures across attempts. Temporal
// hands an attempt the details of the last heartbeat of the attempt before it.
const COSTLY_FAILURES = "costly_failures";

/** The current activity's context, or undefined outside an activity. */
function currentContext(): Context | undefined {
  try {
    return Context.current();
  } catch {
    return undefined;
  }
}

/** The error's type as Temporal names it when it fails an activity (`ensureApplicationFailure`). */
function errorType(error: unknown): string {
  if (error instanceof ApplicationFailure && error.type) return error.type;
  if (error !== null && typeof error === "object") {
    const name = error.constructor?.name ?? (error as { name?: unknown }).name;
    if (typeof name === "string" && name) return name;
  }
  return "Error";
}

function errorMessage(error: unknown): string {
  return error instanceof Error ? error.message : String(error);
}

/**
 * The error's type and message, shortened, with credential-like values redacted.
 *
 * Safe to put on the event stream: provider SDK errors can echo request URLs or headers.
 */
export function describeError(error: unknown): string {
  const name = errorType(error);
  const message = errorMessage(error);
  let text = message ? `${name}: ${message}` : name;
  for (const [pattern, replacement] of REDACTIONS) text = text.replace(pattern, replacement);
  const chars = Array.from(text);
  if (chars.length > MAX_ERROR_CHARS) text = chars.slice(0, MAX_ERROR_CHARS - 1).join("") + "…";
  return text;
}

/**
 * A `model_interaction_started` stamped with the activity attempt making the call.
 *
 * Outside an activity, `retry_key` and `attempt` are null.
 */
export function modelInteractionStarted(
  modelInteractionId: string,
  model: string | null,
): ModelInteractionStarted {
  const info = currentContext()?.info;
  if (info === undefined)
    return {
      type: "model_interaction_started",
      model_interaction_id: modelInteractionId,
      model,
      retry_key: null,
      attempt: null,
    };
  const run = info.workflowExecution?.runId;
  return {
    type: "model_interaction_started",
    model_interaction_id: modelInteractionId,
    model,
    retry_key: run ? `${run}/${info.activityId}` : info.activityId,
    attempt: info.attempt,
  };
}

export interface ModelInteractionEndedOptions {
  /**
   * The error the call is ending with (undefined on success), as the activity will throw it —
   * after any translation into an `ApplicationFailure` — since that decides whether Temporal
   * retries.
   */
  error?: unknown;
  /** Whether any provider response data arrived before the end; null if unknown. */
  responseStarted: boolean | null;
}

/** A `model_interaction_ended` saying how the call ended. */
export function modelInteractionEnded(
  modelInteractionId: string,
  model: string | null,
  usage: TokenUsage | null,
  { error, responseStarted }: ModelInteractionEndedOptions,
): ModelInteractionEnded {
  const base = {
    type: "model_interaction_ended",
    model_interaction_id: modelInteractionId,
    model,
    usage,
    response_started: responseStarted,
  } as const;
  if (error === undefined) return { ...base, outcome: "ok", error: null, will_retry: null };
  if (isCancellation(error))
    return { ...base, outcome: "cancelled", error: null, will_retry: null };
  return {
    ...base,
    outcome: isTimeout(error) ? "timeout" : "error",
    error: describeError(error),
    will_retry: willRetry(error),
  };
}

/**
 * Whether the call ended because it was cancelled: by the activity's cancellation (the worker
 * reports the attempt as cancelled, not failed), or with a cancellation error outside one.
 */
function isCancellation(error: unknown): boolean {
  if (currentContext()?.cancellationSignal.aborted) return true;
  return isCancellationError(error);
}

function isCancellationError(error: unknown): boolean {
  if (error instanceof CancelledFailure) return true;
  return error instanceof Error && error.name === "AbortError";
}

function isTimeout(error: unknown): boolean {
  if (error instanceof ApplicationFailure) return error.type === MODEL_CALL_TIMEOUT_ERROR_TYPE;
  if (error instanceof TimeoutFailure) return true;
  return error instanceof Error && error.name === "TimeoutError";
}

/**
 * Whether Temporal will run another attempt after the activity throws `error`.
 *
 * Null outside an activity. A schedule-to-close timeout can still end retries early.
 */
function willRetry(error: unknown): boolean | null {
  const info = currentContext()?.info;
  if (info === undefined) return null;
  if (error instanceof ApplicationFailure && error.nonRetryable) return false;
  const policy = info.retryPolicy;
  if (policy === undefined) return true;
  if ((policy.nonRetryableErrorTypes ?? []).includes(errorType(error))) return false;
  return !(policy.maximumAttempts && info.attempt >= policy.maximumAttempts);
}

/**
 * How `ModelCallAttempt` treats failures after the provider started responding.
 *
 * Those attempts may each have been billed for the input and whatever was generated, so retrying
 * them is slowed down and capped; failures before any response cost nothing and are left to the
 * activity's own retry policy.
 */
export interface ModelCallRetryPolicy {
  /**
   * How many attempts may fail after the provider started responding. The attempt that reaches
   * the limit fails the activity non-retryably. Default 3.
   */
  costlyAttemptLimit?: number;
  /** The wait before retrying the first costly failure; it doubles for each one after. 30s. */
  costlyRetryDelay?: Duration;
  /** The longest wait before retrying a costly failure. Default 5 minutes. */
  costlyRetryMaxDelay?: Duration;
}

const DEFAULT_COSTLY_ATTEMPT_LIMIT = 3;
const DEFAULT_COSTLY_RETRY_DELAY: Duration = "30 seconds";
const DEFAULT_COSTLY_RETRY_MAX_DELAY: Duration = "5 minutes";

/**
 * One attempt of a model call made directly inside an activity.
 *
 * Run the provider call, translated errors included, through `run`, passing the signal it hands
 * the work on to the provider SDK, and call `markResponseStarted` when the first response data
 * arrives. After `run` settles, `error` is the error the activity throws (undefined on success):
 * pass it, with `responseStarted`, to `modelInteractionEnded`.
 */
export class ModelCallAttempt {
  readonly costlyAttemptLimit: number;
  readonly costlyRetryDelayMs: number;
  readonly costlyRetryMaxDelayMs: number;
  responseStarted = false;
  error: unknown = undefined;
  #timeLimitMs: number | null = null;

  constructor(policy: ModelCallRetryPolicy = {}) {
    this.costlyAttemptLimit = policy.costlyAttemptLimit ?? DEFAULT_COSTLY_ATTEMPT_LIMIT;
    this.costlyRetryDelayMs = msToNumber(policy.costlyRetryDelay ?? DEFAULT_COSTLY_RETRY_DELAY);
    this.costlyRetryMaxDelayMs = msToNumber(
      policy.costlyRetryMaxDelay ?? DEFAULT_COSTLY_RETRY_MAX_DELAY,
    );
  }

  markResponseStarted(): void {
    this.responseStarted = true;
  }

  /**
   * Runs `work`, ending it with a retryable `ModelCallTimeout` failure shortly before the
   * attempt's start-to-close timeout, and as soon as the activity is cancelled. `signal` aborts
   * at either; pass it to the provider SDK so the abandoned request stops too. A failure is
   * rethrown as `#failure` describes, and recorded as `error`.
   */
  async run<T>(work: (signal: AbortSignal) => Promise<T>): Promise<T> {
    const context = currentContext();
    const timeLimitMs = timeLimit(context?.info);
    this.#timeLimitMs = timeLimitMs;
    const local = new AbortController();
    const cancellation = context?.cancellationSignal;
    const signal = cancellation ? AbortSignal.any([local.signal, cancellation]) : local.signal;
    let expired = false;
    let timer: ReturnType<typeof setTimeout> | undefined;
    let onCancel: (() => void) | undefined;
    // Settles only to end the attempt early: at the time limit, or on the activity's cancellation
    // (with its CancelledFailure, so the worker reports the attempt as cancelled).
    const interrupted = new Promise<never>((_, reject) => {
      if (timeLimitMs !== null)
        timer = setTimeout(() => {
          expired = true;
          const reason = new Error("The model call reached its time limit");
          reason.name = "TimeoutError";
          reject(reason);
          local.abort(reason);
        }, timeLimitMs);
      if (cancellation !== undefined) {
        onCancel = () => reject(cancellation.reason);
        cancellation.addEventListener("abort", onCancel, { once: true });
      }
    });
    const attempt = (async () => work(signal))();
    try {
      return await Promise.race([attempt, interrupted]);
    } catch (e) {
      const failure = this.#failure(e, expired, context);
      this.error = failure;
      throw failure;
    } finally {
      clearTimeout(timer);
      if (onCancel !== undefined) cancellation?.removeEventListener("abort", onCancel);
      // Interrupted, the abandoned work may still fail; its outcome no longer matters.
      attempt.catch(() => {});
    }
  }

  /** The error to end the attempt with, in place of `exc`. */
  #failure(exc: unknown, expired: boolean, context: Context | undefined): unknown {
    if (context?.cancellationSignal.aborted || (!expired && isCancellationError(exc))) return exc;
    let error: unknown = exc;
    if (expired)
      error = ApplicationFailure.create({
        message:
          `The model call did not finish within ${Math.round((this.#timeLimitMs ?? 0) / 1000)}s, ` +
          "the attempt's start-to-close timeout less a margin",
        type: MODEL_CALL_TIMEOUT_ERROR_TYPE,
      });
    if (error instanceof ApplicationFailure && error.nonRetryable) return error;
    if (!this.responseStarted || context === undefined) return error;
    const costly = priorCostlyFailures(context.info) + 1;
    // Carried to the next attempt in its info.heartbeatDetails.
    context.heartbeat({ [COSTLY_FAILURES]: costly });
    const cause = !expired && exc instanceof Error ? exc : undefined;
    if (costly >= this.costlyAttemptLimit)
      return ApplicationFailure.create({
        message:
          `${describeError(error)} (not retrying: ${costly} attempts failed after the model had ` +
          "started responding, and each may have been billed)",
        type: COSTLY_RETRIES_EXHAUSTED_ERROR_TYPE,
        nonRetryable: true,
        ...(cause === undefined ? {} : { cause }),
      });
    const delay = Math.min(
      this.costlyRetryDelayMs * 2 ** (costly - 1),
      this.costlyRetryMaxDelayMs,
    );
    // Same type, message and details as the original, so only the retry timing changes.
    return ApplicationFailure.create({
      message: errorMessage(error),
      type: errorType(error),
      nextRetryDelay: delay,
      ...(error instanceof ApplicationFailure && error.details
        ? { details: [...error.details] }
        : {}),
      ...(cause === undefined ? {} : { cause }),
    });
  }
}

/**
 * The attempt's start-to-close timeout less a margin, in milliseconds, or null without one.
 *
 * The margin leaves time to publish the ended event and report the failure before the server
 * times the attempt out.
 */
function timeLimit(info: Info | undefined): number | null {
  const total = info?.startToCloseTimeoutMs;
  if (!total || total <= 0) return null;
  const margin = Math.min(Math.max(total * 0.05, 1_000), 10_000, total / 2);
  return total - margin;
}

function priorCostlyFailures(info: Info): number {
  const details: unknown = info.heartbeatDetails;
  if (details !== null && typeof details === "object" && COSTLY_FAILURES in details) {
    const count = (details as Record<string, unknown>)[COSTLY_FAILURES];
    if (typeof count === "number" && Number.isInteger(count)) return count;
  }
  return 0;
}
