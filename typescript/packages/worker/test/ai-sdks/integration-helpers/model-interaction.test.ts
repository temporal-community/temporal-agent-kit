// The model-interaction helpers (Python's integration_helpers/_model_interaction.py): the started
// event's retry stamp, the ended event's outcome, redacted error and will_retry, and
// ModelCallAttempt's local timeout and slowed, capped retries of failures after the response
// started.

import assert from "node:assert/strict";
import { describe, it } from "node:test";
import { ApplicationFailure, CancelledFailure, type Info } from "@temporalio/activity";
import { MockActivityEnvironment } from "@temporalio/testing";
import {
  COSTLY_RETRIES_EXHAUSTED_ERROR_TYPE,
  MODEL_CALL_TIMEOUT_ERROR_TYPE,
  ModelCallAttempt,
  describeError,
  modelInteractionEnded,
  modelInteractionStarted,
  type ModelCallRetryPolicy,
} from "../../../src/ai-sdks/integration-helpers/model-interaction.ts";

const RUN = { workflowId: "wf-1", runId: "run-1" };

/** An activity environment with `info`, recording the details of each heartbeat. */
function activityEnv(info: Partial<Info> = {}) {
  const env = new MockActivityEnvironment({
    activityId: "7",
    attempt: 1,
    workflowExecution: RUN,
    startToCloseTimeoutMs: 60_000,
    heartbeatDetails: undefined,
    retryPolicy: undefined,
    ...info,
  });
  const heartbeats: unknown[] = [];
  env.on("heartbeat", (details: unknown) => heartbeats.push(details));
  return { env, heartbeats };
}

/** `fn`'s result, run in `env` (whose `run` types its result `unknown`). */
const runIn = <T>(env: MockActivityEnvironment, fn: () => Promise<T>): Promise<T> =>
  env.run(fn) as Promise<T>;

/** Runs `work` through a fresh ModelCallAttempt in `env`, settling to the attempt and outcome. */
async function attemptIn(
  env: MockActivityEnvironment,
  work: (attempt: ModelCallAttempt, signal: AbortSignal) => Promise<unknown>,
  policy?: ModelCallRetryPolicy,
) {
  const attempt = new ModelCallAttempt(policy);
  return runIn(env, async () => {
    const thrown = await attempt.run((signal) => work(attempt, signal)).then(
      () => undefined,
      (e: unknown) => e,
    );
    const ended = modelInteractionEnded("mi-1", "m", null, {
      error: attempt.error,
      responseStarted: attempt.responseStarted,
    });
    return { attempt, thrown, ended };
  });
}

/** A failure after the first response data arrived. */
const failsMidStream = (error: unknown) => async (attempt: ModelCallAttempt) => {
  attempt.markResponseStarted();
  throw error;
};

describe("modelInteractionStarted", () => {
  it("leaves the retry stamp null outside an activity", () => {
    assert.deepStrictEqual(modelInteractionStarted("mi-1", "m"), {
      type: "model_interaction_started",
      model_interaction_id: "mi-1",
      model: "m",
      retry_key: null,
      attempt: null,
    });
  });

  it("stamps the workflow run and activity id, and the attempt, inside an activity", async () => {
    const { env } = activityEnv({ attempt: 3 });
    assert.deepStrictEqual(
      await runIn(env, async () => modelInteractionStarted("mi-1", null)),
      {
        type: "model_interaction_started",
        model_interaction_id: "mi-1",
        model: null,
        retry_key: "run-1/7",
        attempt: 3,
      },
    );
  });

  it("keys on the activity id alone without a workflow run", async () => {
    // (The mock worker needs a workflowExecution to log; an empty run id stands in for none.)
    const { env } = activityEnv({ workflowExecution: { workflowId: "", runId: "" } });
    const started = await runIn(env, async () => modelInteractionStarted("mi-1", null));
    assert.equal(started.retry_key, "7");
    assert.equal(started.attempt, 1);
  });
});

describe("modelInteractionEnded", () => {
  const ended = (error: unknown, responseStarted: boolean | null = true) =>
    modelInteractionEnded("mi-1", "m", null, { error, responseStarted });

  it("reports a completed call as ok", () => {
    assert.deepStrictEqual(ended(undefined), {
      type: "model_interaction_ended",
      model_interaction_id: "mi-1",
      model: "m",
      usage: null,
      outcome: "ok",
      error: null,
      will_retry: null,
      response_started: true,
    });
  });

  it("classifies failures as error, timeout or cancelled", () => {
    assert.deepStrictEqual(
      { ...ended(new Error("boom"), false) },
      {
        type: "model_interaction_ended",
        model_interaction_id: "mi-1",
        model: "m",
        usage: null,
        outcome: "error",
        error: "Error: boom",
        // Outside an activity there is no retry policy to consult.
        will_retry: null,
        response_started: false,
      },
    );
    const timeout = ApplicationFailure.retryable("too slow", MODEL_CALL_TIMEOUT_ERROR_TYPE);
    assert.equal(ended(timeout).outcome, "timeout");
    assert.equal(ended(timeout).error, "ModelCallTimeout: too slow");
    assert.equal(ended(new DOMException("timed out", "TimeoutError")).outcome, "timeout");
    // Another ApplicationFailure is an error, whatever its message says.
    assert.equal(ended(ApplicationFailure.retryable("timeout!", "Other")).outcome, "error");
    for (const cancel of [new CancelledFailure("CANCELLED"), new DOMException("x", "AbortError")])
      assert.deepStrictEqual(
        [ended(cancel).outcome, ended(cancel).error, ended(cancel).will_retry],
        ["cancelled", null, null],
      );
  });

  it("reports any failure of a cancelled activity as cancelled", async () => {
    const { env } = activityEnv();
    const result = await runIn(env, async () => {
      env.cancel();
      return ended(new Error("socket closed"));
    });
    assert.equal(result.outcome, "cancelled");
    assert.equal(result.will_retry, null);
  });

  it("predicts whether Temporal retries from the error and the retry policy", async () => {
    const willRetry = (error: unknown, info: Partial<Info>) =>
      runIn(activityEnv(info).env, async () => ended(error).will_retry);
    const error = new TypeError("bad");
    assert.equal(await willRetry(error, {}), true, "no retry policy: retried");
    assert.equal(
      await willRetry(ApplicationFailure.nonRetryable("no", "Bad"), {}),
      false,
      "non-retryable",
    );
    assert.equal(await willRetry(error, { attempt: 2, retryPolicy: { maximumAttempts: 3 } }), true);
    assert.equal(
      await willRetry(error, { attempt: 3, retryPolicy: { maximumAttempts: 3 } }),
      false,
      "last allowed attempt",
    );
    assert.equal(await willRetry(error, { attempt: 9, retryPolicy: { maximumAttempts: 0 } }), true);
    assert.equal(
      await willRetry(error, { retryPolicy: { nonRetryableErrorTypes: ["TypeError"] } }),
      false,
      "an error type the policy does not retry",
    );
    assert.equal(
      await willRetry(ApplicationFailure.retryable("no", "Bad"), {
        retryPolicy: { nonRetryableErrorTypes: ["Bad"] },
      }),
      false,
    );
  });
});

describe("describeError", () => {
  it("names the type and message, the ApplicationFailure's type when it has one", () => {
    assert.equal(describeError(new TypeError("bad input")), "TypeError: bad input");
    assert.equal(describeError(new Error("")), "Error");
    assert.equal(
      describeError(ApplicationFailure.create({ type: "RateLimit", message: "slow down" })),
      "RateLimit: slow down",
    );
    assert.equal(describeError("plain string"), "Error: plain string");
  });

  it("redacts credential-like values", () => {
    const text = describeError(
      new Error(
        "GET https://host/v1?key=AIzaSyA1234567890abcdefghij&alt=sse failed; " +
          "Authorization: bearer abc.def-ghi; api_key=s3cret token=tok " +
          "x-goog-api-key: AIzaSyB1234567890abcdefghij openai: sk-proj-abcdefghijklmnop",
      ),
    );
    assert.equal(
      text,
      "Error: GET https://host/v1?key=[redacted]&alt=sse failed; " +
        "Authorization: Bearer [redacted]; api_key=[redacted] token=[redacted] " +
        "x-goog-api-key: [redacted] openai: [redacted]",
    );
  });

  it("shortens a long message to 500 characters", () => {
    const text = describeError(new Error("é".repeat(1000)));
    assert.equal(Array.from(text).length, 500);
    assert.ok(text.endsWith("é…"));
  });
});

describe("ModelCallAttempt", () => {
  it("returns the work's result and records no error", async () => {
    const attempt = new ModelCallAttempt();
    let signal: AbortSignal | undefined;
    assert.equal(
      await attempt.run(async (s) => {
        signal = s;
        return 42;
      }),
      42,
    );
    assert.equal(attempt.error, undefined);
    assert.equal(signal?.aborted, false);
  });

  it("passes a failure before any response through unchanged", async () => {
    const { env, heartbeats } = activityEnv();
    const refused = new Error("connect ECONNREFUSED");
    const { thrown, attempt, ended } = await attemptIn(env, async () => {
      throw refused;
    });
    assert.equal(thrown, refused);
    assert.equal(attempt.error, refused);
    assert.deepStrictEqual(heartbeats, []);
    assert.deepStrictEqual(
      [ended.outcome, ended.error, ended.will_retry, ended.response_started],
      ["error", "Error: connect ECONNREFUSED", true, false],
    );
  });

  it("delays the retry of a failure after the response started, counting it in the heartbeat", async () => {
    const { env, heartbeats } = activityEnv();
    const { thrown, ended } = await attemptIn(env, failsMidStream(new Error("stream reset")));
    assert.ok(thrown instanceof ApplicationFailure);
    // Same type and message as the original: only the retry timing changes.
    assert.equal(thrown.type, "Error");
    assert.equal(thrown.message, "stream reset");
    assert.equal(thrown.nonRetryable, false);
    assert.equal(thrown.nextRetryDelay, 30_000);
    assert.deepStrictEqual(heartbeats, [{ costly_failures: 1 }]);
    assert.deepStrictEqual(
      [ended.outcome, ended.error, ended.will_retry, ended.response_started],
      ["error", "Error: stream reset", true, true],
    );
  });

  it("doubles the delay for each earlier costly failure, up to the maximum", async () => {
    const delayAfter = async (prior: number, policy?: ModelCallRetryPolicy) => {
      const { env, heartbeats } = activityEnv({ heartbeatDetails: { costly_failures: prior } });
      const { thrown } = await attemptIn(env, failsMidStream(new Error("reset")), policy);
      assert.deepStrictEqual(heartbeats, [{ costly_failures: prior + 1 }]);
      return (thrown as ApplicationFailure).nextRetryDelay;
    };
    assert.equal(await delayAfter(1), 60_000);
    assert.equal(await delayAfter(6, { costlyAttemptLimit: 10 }), 300_000);
    assert.equal(
      await delayAfter(0, { costlyRetryDelay: "1 second", costlyRetryMaxDelay: "1 minute" }),
      1_000,
    );
  });

  it("keeps a classified failure's type and details", async () => {
    const { env } = activityEnv();
    const original = ApplicationFailure.create({
      type: "ModelInvocationError.ServerError",
      message: "Model invocation failed: 503",
      details: [{ status: 503 }],
    });
    const { thrown } = await attemptIn(env, failsMidStream(original));
    assert.ok(thrown instanceof ApplicationFailure);
    assert.equal(thrown.type, "ModelInvocationError.ServerError");
    assert.equal(thrown.message, "Model invocation failed: 503");
    assert.deepStrictEqual(thrown.details, [{ status: 503 }]);
    assert.equal(thrown.nextRetryDelay, 30_000);
  });

  it("stops retrying once the costly attempt limit is reached", async () => {
    const { env, heartbeats } = activityEnv({ heartbeatDetails: { costly_failures: 2 } });
    const { thrown, ended } = await attemptIn(env, failsMidStream(new Error("reset")));
    assert.ok(thrown instanceof ApplicationFailure);
    assert.equal(thrown.type, COSTLY_RETRIES_EXHAUSTED_ERROR_TYPE);
    assert.equal(thrown.nonRetryable, true);
    assert.match(thrown.message, /^Error: reset \(not retrying: 3 attempts failed after the model/);
    assert.deepStrictEqual(heartbeats, [{ costly_failures: 3 }]);
    assert.equal(ended.will_retry, false);
  });

  it("passes a non-retryable failure through, even after the response started", async () => {
    const { env, heartbeats } = activityEnv();
    const rejected = ApplicationFailure.nonRetryable("bad request", "BadRequestError");
    const { thrown, ended } = await attemptIn(env, failsMidStream(rejected));
    assert.equal(thrown, rejected);
    assert.deepStrictEqual(heartbeats, []);
    assert.equal(ended.will_retry, false);
  });

  it("ends the attempt before its start-to-close timeout, aborting the work", async () => {
    // 1.5s less a margin of max(5%, 1s) capped at half: 750ms.
    const { env, heartbeats } = activityEnv({ startToCloseTimeoutMs: 1_500 });
    let aborted = false;
    const started = Date.now();
    const { thrown, ended } = await attemptIn(
      env,
      (_attempt, signal) =>
        new Promise((_, reject) =>
          signal.addEventListener("abort", () => {
            aborted = true;
            reject(new DOMException("aborted", "AbortError"));
          }),
        ),
    );
    const elapsed = Date.now() - started;
    // Not before the time limit (nothing else ends it here: the mock never times the attempt out).
    assert.ok(elapsed >= 700, `ended after ${elapsed}ms`);
    assert.ok(aborted);
    assert.ok(thrown instanceof ApplicationFailure);
    assert.equal(thrown.type, MODEL_CALL_TIMEOUT_ERROR_TYPE);
    assert.equal(thrown.nonRetryable, false);
    assert.match(thrown.message, /did not finish within 1s/);
    assert.deepStrictEqual(heartbeats, []);
    assert.deepStrictEqual(
      [ended.outcome, ended.error?.startsWith("ModelCallTimeout: "), ended.will_retry],
      ["timeout", true, true],
    );
  });

  it("ends the attempt at its time limit even when the work ignores the signal", async () => {
    const { env, heartbeats } = activityEnv({ startToCloseTimeoutMs: 1_500 });
    const { thrown } = await attemptIn(env, async (attempt) => {
      attempt.markResponseStarted();
      await new Promise(() => {});
    });
    // A timeout after the response started may have been billed: delayed like any costly failure.
    assert.ok(thrown instanceof ApplicationFailure);
    assert.equal(thrown.type, MODEL_CALL_TIMEOUT_ERROR_TYPE);
    assert.equal(thrown.nextRetryDelay, 30_000);
    assert.deepStrictEqual(heartbeats, [{ costly_failures: 1 }]);
  });

  it("passes the activity's cancellation through", async () => {
    const { env, heartbeats } = activityEnv();
    setTimeout(() => env.cancel(), 20);
    const { thrown, ended } = await attemptIn(env, async (attempt) => {
      attempt.markResponseStarted();
      await new Promise(() => {});
    });
    assert.ok(thrown instanceof CancelledFailure, String(thrown));
    assert.deepStrictEqual(heartbeats, []);
    assert.deepStrictEqual(
      [ended.outcome, ended.error, ended.will_retry, ended.response_started],
      ["cancelled", null, null, true],
    );
  });
});
