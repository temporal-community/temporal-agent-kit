import { WorkflowStreamClient } from "@temporalio/workflow-streams/client";
import type { Duration } from "@temporalio/common";
import {
  TURN_EVENTS_TOPIC,
  isModelInteractionScope,
  type AgentEvent,
  type AgentStreamItem,
  type JsonValue,
  type ModelInteractionRef,
  type TokenUsage,
  type ToolRef,
  type TurnStreamContext,
} from "@temporalio/agent-kit/agent-protocol";

export const DEFAULT_PUBLISH_BATCH_INTERVAL: Duration = "50 milliseconds";

const MODEL_DELTA_TYPES: ReadonlySet<AgentStreamItem["type"]> = new Set([
  "reply_delta",
  "thought_summary",
  "text_annotation",
]);

export function publisherFromActivity(
  context: TurnStreamContext,
  { batchInterval }: { batchInterval?: Duration | null } = {},
) {
  const client = WorkflowStreamClient.fromWithinActivity({
    batchInterval: batchInterval ?? DEFAULT_PUBLISH_BATCH_INTERVAL,
  });
  const topic = client.topic<AgentEvent>(TURN_EVENTS_TOPIC);

  return {
    publish(event: AgentStreamItem) {
      if (context.stream_model_deltas === false && MODEL_DELTA_TYPES.has(event.type)) return;

      topic.publish({
        agent_id: context.agent_id,
        turn_id: context.turn_id,
        turn_number: context.turn_number,
        message_id: context.message_id,
        timestamp: Date.now() / 1000,
        event,
      });
    },
    flush: () => client.flush(),
    [Symbol.asyncDispose]: () => client[Symbol.asyncDispose](),
  };
}

export interface ModelInteractionPublisherOptions {
  model?: string | null;
  batchInterval?: Duration | null;
}

export async function withModelInteractionPublisher(
  context: TurnStreamContext,
  options: ModelInteractionPublisherOptions,
  cb: (publisher: ModelInteractionPublisher) => void | Promise<void>,
): Promise<void> {
  await using publisher = new ModelInteractionPublisher(context, options);

  publisher.start();
  await cb(publisher);
  publisher.end();
}

export type { ModelInteractionPublisher };

class ModelInteractionPublisher implements AsyncDisposable {
  private readonly stream: ReturnType<typeof publisherFromActivity>;
  private readonly interaction: ModelInteractionRef;
  private readonly parent: ToolRef | null;
  private readonly model: string | null;
  private usage: TokenUsage | null = null;

  constructor(
    context: TurnStreamContext,
    { model = null, batchInterval }: ModelInteractionPublisherOptions,
  ) {
    const scope = context.scope;
    if (!isModelInteractionScope(scope))
      throw new Error("withModelInteractionPublisher requires a prepared model interaction scope");

    this.stream = publisherFromActivity(context, { batchInterval });
    this.interaction = scope.current;
    this.parent = scope.parent;
    this.model = model;
  }

  get modelInteractionId(): string {
    return this.interaction.model_interaction_id;
  }

  start(): void {
    this.stream.publish({
      type: "model_interaction_started",
      model_interaction_id: this.modelInteractionId,
      model: this.model,
      parent: this.parent,
    });
  }

  end(): void {
    this.stream.publish({
      type: "model_interaction_ended",
      model_interaction_id: this.modelInteractionId,
      model: this.model,
      usage: this.usage,
    });
  }

  setUsage(value: TokenUsage): void {
    this.usage = value;
  }

  replyDelta(text: string): void {
    this.stream.publish({
      type: "reply_delta",
      model_interaction_id: this.modelInteractionId,
      text,
    });
  }

  thoughtSummaryDelta(delta: Record<string, unknown>): void {
    this.stream.publish({
      type: "thought_summary",
      model_interaction_id: this.modelInteractionId,
      delta,
    });
  }

  textAnnotationDelta(delta: Record<string, unknown>): void {
    this.stream.publish({
      type: "text_annotation",
      model_interaction_id: this.modelInteractionId,
      delta,
    });
  }

  requestTool(tool_id: string, tool_name: string, tool_input: Record<string, unknown>): void {
    this.stream.publish({
      type: "tool_requested",
      tool_id,
      tool_name,
      tool_input,
      parent: this.interaction,
    });
  }

  // Some integrations run built-in tools during the model interaction.
  startTool(tool_id: string, tool_name: string, tool_input: Record<string, unknown>): void {
    this.stream.publish({
      type: "tool_start",
      tool_id,
      tool_name,
      tool_input,
      parent: this.interaction,
    });
  }

  endTool(tool_id: string, tool_name: string, tool_output: JsonValue): void {
    this.stream.publish({ type: "tool_end", tool_id, tool_name, tool_output });
  }

  [Symbol.asyncDispose](): Promise<void> {
    return this.stream[Symbol.asyncDispose]();
  }
}
