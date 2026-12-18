// A tool call streams as a `toolUseStart` block start (its toolUseId and name), input fragments
// in `toolUseInputDelta`s, and the block's stop, where it becomes ONE `tool_requested` keyed by
// the toolUseId: the id `asStrandsTool` hands to `tool.invoke`, so `tool_requested` and the call's
// `tool_start` / `tool_end` share a `tool_id`.

import type { ModelStreamEvent } from "@strands-agents/sdk";
import { ApplicationFailure, type Duration } from "@temporalio/common";
import { z } from "zod";
import { TurnStreamContextSchema } from "@temporalio/agent-kit/agent-protocol";
import type { KitStreamToken } from "@temporalio/agent-kit/ai-sdks/strands-agents";
import {
  withModelInteractionPublisher,
  type ModelInteractionPublisher,
} from "../../publishers.ts";

/**
 * Translates one streamed Strands model call into harness turn events, live. One instance per
 * call, so its per-call state (the open tool-use block, captured usage) never mixes across
 * concurrent calls on a worker.
 */
class StrandsEventTranslator {
  private readonly publisher: ModelInteractionPublisher;

  // The open tool-use block: its toolUseId, name and the input fragments streamed so far.
  private toolUse: { id: string; name: string; input: string } | null = null;

  constructor(publisher: ModelInteractionPublisher) {
    this.publisher = publisher;
  }

  onEvent(event: ModelStreamEvent): void {
    switch (event.type) {
      case "modelContentBlockStartEvent":
        if (event.start?.type === "toolUseStart")
          this.toolUse = { id: event.start.toolUseId, name: event.start.name, input: "" };
        return;
      case "modelContentBlockDeltaEvent": {
        const { delta } = event;
        if (delta.type === "textDelta") {
          if (delta.text) this.publisher.replyDelta(delta.text);
        } else if (delta.type === "reasoningContentDelta") {
          const thought: Record<string, unknown> = {};
          if (delta.text) thought.text = delta.text;
          if (delta.signature) thought.signature = delta.signature;
          if (Object.keys(thought).length > 0) this.publisher.thoughtSummaryDelta(thought);
        } else if (delta.type === "toolUseInputDelta" && this.toolUse !== null) {
          this.toolUse.input += delta.input;
        }
        return;
      }
      case "modelContentBlockStopEvent": {
        const toolUse = this.toolUse;
        if (toolUse === null) return;
        this.toolUse = null;
        this.publisher.requestTool(toolUse.id, toolUse.name, parseToolInput(toolUse.input));
        return;
      }
      case "modelMetadataEvent":
        if (event.usage)
          this.publisher.setUsage({
            input_tokens: event.usage.inputTokens,
            output_tokens: event.usage.outputTokens,
            total_tokens: event.usage.totalTokens,
            thought_tokens: null,
            cached_tokens: event.usage.cacheReadInputTokens ?? null,
            tool_use_tokens: null,
          });
        return;
      default:
        return;
    }
  }
}

const HarnessStreamTokenSchema = z.object({
  context: TurnStreamContextSchema,
  model: z.string().nullable(),
});

export async function publishStrandsStream(
  token: unknown,
  stream: AsyncIterable<ModelStreamEvent>,
  batchInterval?: Duration,
): Promise<ModelStreamEvent[]> {
  const parsed = HarnessStreamTokenSchema.safeParse(token);
  if (!parsed.success)
    throw ApplicationFailure.create({
      type: "KitStreamRouteMissing",
      nonRetryable: true,
      message:
        "The streamed model call's routing token is not an Agent Kit stream route. Build the agent " +
        "with kitStrandsAgent() from @temporalio/agent-kit/ai-sdks/strands-agents.",
    });

  const { context, model }: KitStreamToken = parsed.data;
  const events: ModelStreamEvent[] = [];
  await withModelInteractionPublisher(context, { model, batchInterval }, async (publisher) => {
    const translator = new StrandsEventTranslator(publisher);
    for await (const event of stream) {
      events.push(event);
      translator.onEvent(event);
    }
  });

  return events;
}

/**
 * Best-effort parse of a tool call's streamed JSON input, for display and approval only: a
 * malformed or non-object payload yields `{}` rather than failing the model activity.
 */
function parseToolInput(raw: string): Record<string, unknown> {
  if (!raw) return {};
  try {
    const parsed: unknown = JSON.parse(raw);
    return parsed !== null && typeof parsed === "object" && !Array.isArray(parsed)
      ? (parsed as Record<string, unknown>)
      : {};
  } catch {
    return {};
  }
}
