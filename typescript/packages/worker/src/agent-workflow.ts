import { Context, ApplicationFailure } from "@temporalio/activity";
import { toolExecution, type KitTool } from "@temporalio/agent-kit";
import { validate, type TurnStreamContext } from "@temporalio/agent-kit/agent-protocol";
import { publisherFromActivity } from "./publishers.ts";

export * from "./publishers.ts";

/**
 * Heartbeat the current activity every 5 seconds until the returned function is called, so a
 * model call that waits on a silent provider still shows its worker is alive (the activity SDK
 * throttles the RPCs; the integrations' heartbeat timeout is a minute).
 */
export function heartbeatEvery5s(): () => void {
  const ctx = Context.current();
  const timer = setInterval(() => ctx.heartbeat(), 5_000);
  return () => clearInterval(timer);
}

type ActivityToolTypes<T> = T extends {
  readonly __activity?: { input: infer I; output: infer O; injected: infer J };
}
  ? { input: I; output: O; injected: J }
  : never;

/** An `activityTool` tool's activity body, registered under the tool's name. */
export interface ToolActivity {
  readonly kind: "tool-activity";
  readonly name: string;
  readonly activity: (
    input: unknown,
    injected: unknown,
    ctx: TurnStreamContext,
  ) => Promise<unknown>;
}

/**
 * The activity body of an `activityTool` tool, for `AgentKitPlugin({ tools })`. Publishes
 * tool_start and then tool_end from the activity itself, on every attempt, so tool_start marks
 * when an attempt actually began executing on a worker. The workflow publishes the call's
 * tool_error or tool_cancelled once, as Python's does.
 */
export function toolActivity<
  T extends KitTool<never, unknown> & { readonly __activity?: unknown },
>(
  tool: T,
  impl: (
    input: ActivityToolTypes<T>["input"],
    injected: ActivityToolTypes<T>["injected"],
    ctx: TurnStreamContext,
  ) => Promise<ActivityToolTypes<T>["output"]>,
): ToolActivity {
  if (tool.kind !== "activity")
    throw new TypeError(
      `${tool.name} is not an activityTool tool, so it has no activity to register`,
    );
  return {
    kind: "tool-activity",
    name: tool.name,
    async activity(input: unknown, injected: unknown, ctx: TurnStreamContext) {
      const parsed = validate(tool.inputSchema, input);
      if (!parsed.ok)
        throw ApplicationFailure.create({
          type: "InvalidToolInput",
          nonRetryable: true,
          message: `Payload for tool '${tool.name}' does not match its schema: ${parsed.message}`,
        });

      await using stream = publisherFromActivity(ctx);
      const execution = toolExecution(ctx.scope, tool.name, input as Record<string, unknown>);
      stream.publish(execution.start());

      const activity = Context.current();
      const result = await heartbeating(() =>
        Promise.race([
          impl(
            parsed.value as ActivityToolTypes<T>["input"],
            (injected ?? {}) as ActivityToolTypes<T>["injected"],
            ctx,
          ),
          activity.cancelled,
        ]),
      );
      stream.publish(execution.end(result));
      return result;
    },
  };
}

/**
 * Run `work`, heartbeating at half the activity's heartbeat timeout, so a worker that dies is
 * noticed then rather than at the start-to-close timeout, and a cancellation reaches the activity.
 */
export async function heartbeating<T>(work: () => Promise<T>): Promise<T> {
  const ctx = Context.current();
  const timeout = ctx.info.heartbeatTimeoutMs;
  const beat = timeout ? setInterval(() => ctx.heartbeat(), timeout / 2) : undefined;
  try {
    return await work();
  } finally {
    clearInterval(beat);
  }
}

/** A failure a tool body throws when retrying cannot help: a bad input, a missing key, a policy refusal. */
export function nonRetryable(type: string, message: string): ApplicationFailure {
  return ApplicationFailure.create({ type, message, nonRetryable: true });
}
