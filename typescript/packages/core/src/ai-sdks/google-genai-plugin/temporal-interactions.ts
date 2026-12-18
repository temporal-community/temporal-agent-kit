// The workflow-side `interactions` module (Python's _temporal_interactions.py): `create` has the
// SDK's shape but runs the call in the `gemini_interactions_create_streamed` activity, which holds
// the worker's real client and publishes the call's turn events as it streams.

import type { Interactions } from "@google/genai";
import { proxyActivities, type ActivityOptions } from "@temporalio/workflow";
import type { TurnStreamContext } from "../../agent-protocol/index.ts";
import type { AgentWorkflowRunner } from "../../agent-workflow.ts";
import { modelInteraction } from "../../scopes.ts";
import type { InteractionResult } from "./interactions-models.ts";

export const GEMINI_INTERACTIONS_CREATE_STREAMED_ACTIVITY = "gemini_interactions_create_streamed";

/** The params of a streamed `interactions.create`, passed to the worker's client as they are. */
export type InteractionCreateParamsStreaming =
  Interactions.InteractionCreateParams.InteractionCreateParamsStreaming;

export type GeminiInteractionsActivity = (
  params: InteractionCreateParamsStreaming,
  streamContext: TurnStreamContext | null,
) => Promise<InteractionResult>;

/**
 * The events of one streamed call, already collected by the activity. Iterate it with
 * `for await`, as the SDK's stream; each iteration walks the same events again.
 */
export class TemporalAsyncInteractionStream implements AsyncIterable<Interactions.InteractionSSEEvent> {
  readonly #events: readonly Interactions.InteractionSSEEvent[];

  constructor(events: readonly Interactions.InteractionSSEEvent[]) {
    this.#events = events;
  }

  async *[Symbol.asyncIterator](): AsyncIterator<Interactions.InteractionSSEEvent> {
    yield* this.#events;
  }
}

/**
 * The client's `interactions`. Only the streaming `create` is supported; it runs in an activity
 * whose options default to a 3 minute start-to-close timeout.
 */
export function temporalAsyncInteractions(
  runner: AgentWorkflowRunner | null,
  activityConfig: ActivityOptions = { startToCloseTimeout: "3 minutes" },
) {
  async function create(params: InteractionCreateParamsStreaming) {
    if (params.stream !== true) throw new TypeError("interactions.create only supports stream: true");

    const activities = proxyActivities<
      Record<typeof GEMINI_INTERACTIONS_CREATE_STREAMED_ACTIVITY, GeminiInteractionsActivity>
    >({ summary: "interactions.create", ...activityConfig });
    const result = await activities[GEMINI_INTERACTIONS_CREATE_STREAMED_ACTIVITY](
      params,
      runner?.currentStreamContext ?? null,
    );

    return new TemporalAsyncInteractionStream(result.events);
  }

  return { create: runner ? modelInteraction(create) : create };
}
