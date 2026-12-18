// The worker-side activity for the Interactions API (Python's _interactions_activity.py).
//
// `gemini_interactions_create_streamed` holds the worker's real client, calls
// `interactions.create`, and returns every SSE event of the stream in order, so the workflow
// iterates them as it would the SDK's stream. Given the turn's stream context, it also translates
// the events into harness events as they arrive and publishes them to the turn from the activity.
//
// A step is one unit of the model's work in a turn (emit text, think, call a function, call or
// answer file_search), streamed as step.start (carrying the `Step`), any number of step.delta
// (carrying a `Delta`, the step's content) and step.stop (carrying only the index). A step's
// content arrives on its deltas, not on the step.start that opens it, so the translation matches
// the deltas. file_search is the exception: its call and result steps and deltas are empty
// markers, and what it retrieved surfaces as text_annotation deltas on the reply.

import type { GoogleGenAIRequestOptions, Interactions } from "@google/genai";
import { toolOutputJson } from "@temporalio/agent-kit";
import type {
  GeminiInteractionsActivity,
  InteractionCreateParamsStreaming,
} from "@temporalio/agent-kit/ai-sdks/google-genai-plugin";
import type { TokenUsage } from "@temporalio/agent-kit/agent-protocol";
import { withModelInteractionPublisher, type ModelInteractionPublisher } from "../../publishers.ts";
import { translateGeminiErrors } from "./errors.ts";

type InteractionSSEEvent = Interactions.InteractionSSEEvent;

/** The slice of `GoogleGenAI` the activity calls; a `GoogleGenAI` is one. */
export interface GeminiInteractionsClient {
  readonly interactions: {
    create(
      params: InteractionCreateParamsStreaming,
      options?: GoogleGenAIRequestOptions,
    ): Promise<AsyncIterable<InteractionSSEEvent>>;
  };
}

// The Interactions client retries 408, 409, 429 and 5xx inside each attempt; Temporal's retry
// policy owns retries instead.
const NO_SDK_RETRIES: GoogleGenAIRequestOptions = { retries: { strategy: "none" } };

/** The activity that runs one streamed `interactions.create` against `client`. */
export function makeGeminiInteractionsCreateStreamed(
  client: GeminiInteractionsClient,
): GeminiInteractionsActivity {
  return async function gemini_interactions_create_streamed(params, streamContext) {
    const events: InteractionSSEEvent[] = [];
    const model = "model" in params && typeof params.model === "string" ? params.model : null;
    // A Gemini client error (4xx other than 408/429) fails the activity non-retryably, including
    // one raised mid-stream; every other failure stays retryable.
    await translateGeminiErrors(async () => {
      const stream = createStream(client, params);
      if (streamContext === null) {
        for await (const event of stream) events.push(event);
        return;
      }

      await withModelInteractionPublisher(streamContext, { model }, async (publisher) => {
        const translator = new InteractionsEventTranslator(publisher);
        for await (const event of stream) {
          events.push(event);
          translator.onEvent(event);
        }
      });
    });
    return { events };
  };
}

// Lazy, so the publisher's model_interaction_started is published before the API call is made.
async function* createStream(
  client: GeminiInteractionsClient,
  params: InteractionCreateParamsStreaming,
): AsyncGenerator<InteractionSSEEvent> {
  yield* await client.interactions.create({ ...params, stream: true }, NO_SDK_RETRIES);
}

/**
 * Gemini's usage as the harness's provider-agnostic TokenUsage: the cross-provider totals only.
 * The per-modality breakdowns and grounding-tool counts stay on the interaction.completed event.
 */
export function toTokenUsage(usage: Interactions.Usage | undefined): TokenUsage | null {
  if (usage === undefined) return null;
  return {
    input_tokens: usage.total_input_tokens ?? null,
    output_tokens: usage.total_output_tokens ?? null,
    thought_tokens: usage.total_thought_tokens ?? null,
    cached_tokens: usage.total_cached_tokens ?? null,
    tool_use_tokens: usage.total_tool_use_tokens ?? null,
    total_tokens: usage.total_tokens ?? null,
  };
}

/**
 * Translates one interaction stream's events into turn events. Stateful across the stream, since a
 * tool call spans several events:
 *
 * - tool_requested, once per custom function call, when its step stops, with the arguments
 *   streamed over its arguments_delta fragments consolidated. The workflow's `tool.invoke` owns the
 *   call's execution lifecycle (tool_start, tool_end, tool_error), so none is published here.
 *
 * step.stop carries only its index, so each call and result step is recorded by index when it
 * starts, to match the stop back to what it closes.
 */
class InteractionsEventTranslator {
  private readonly publisher: ModelInteractionPublisher;

  private readonly tools = new Map<number, Interactions.StepStart["step"] & { argumentsJson?: string }>();

  constructor(publisher: ModelInteractionPublisher) {
    this.publisher = publisher;
  }

  onEvent(event: InteractionSSEEvent): void {
    switch (event.event_type) {
      case "step.start":
        return this.onStepStart(event);
      case "step.delta":
        return this.onStepDelta(event);
      case "step.stop":
        return this.onStepStop(event);
      case "interaction.completed": {
        const usage = toTokenUsage(event.interaction.usage);
        if (usage !== null) this.publisher.setUsage(usage);
        return;
      }
    }
  }

  private onStepStart({ index, step }: Interactions.StepStart): void {
    switch (step.type) {
      case "file_search_call":
      case "file_search_result":
      case "code_execution_call":
      case "code_execution_result":
      case "url_context_call":
      case "url_context_result":
      case "google_maps_call":
      case "google_maps_result":
      case "google_search_call":
      case "google_search_result":
      case "mcp_server_tool_call":
      case "mcp_server_tool_result":
      case "function_call":
        this.tools.set(index, { ...step });
        break;
      // Function results come back through tool.invoke, and content steps (model_output, thought)
      // carry their content on their deltas.
    }
  }

  private onStepDelta({ index, delta }: Interactions.StepDelta): void {
    switch (delta.type) {
      case "text":
        if (delta.text) this.publisher.replyDelta(delta.text);
        break;
      case "thought_summary":
        this.publisher.thoughtSummaryDelta({ ...delta });
        break;
      case "text_annotation_delta":
        // A FileCitation's start_index and end_index are UTF-8 byte offsets into the assembled
        // reply text, not string indices.
        this.publisher.textAnnotationDelta({ ...delta });
        break;
      default: {
        const step = this.tools.get(index);
        if (!step) return;

        if (delta.type === "arguments_delta" && delta.arguments && step.type === "function_call")
          step.argumentsJson = (step.argumentsJson ?? "") + delta.arguments;
        else if (step.type === delta.type) Object.assign(step, delta);
      }
    }
  }

  private onStepStop({ index }: Interactions.StepStop): void {
    const step = this.tools.get(index);
    if (!step) return;

    this.tools.delete(index);
    if (step.type === "function_call") {
      this.publisher.requestTool(step.id, step.name, this.consolidatedArgs(step));
    } else if ("call_id" in step) {
      const { call_id, type, ...output } = step;
      if (!call_id) throw new Error("Missing Gemini tool result call_id");

      if ("signature" in output) delete output.signature;
      const name = type.replace(/_result$/, "");
      this.publisher.endTool(
        call_id,
        name,
        Object.keys(output).length ? toolOutputJson(name, output) : null,
      );
    } else if ("id" in step) {
      if (!step.id) throw new Error("Missing Gemini tool call id");

      const name = step.type.replace(/_call$/, "");
      const input = "arguments" in step ? { ...step.arguments } : {};
      this.publisher.requestTool(step.id, name, input);
      this.publisher.startTool(step.id, name, input);
    }
  }

  /**
   * A function call's arguments: the streamed fragments when there are any, else the arguments on
   * the call step itself. Best effort, for display and approval: a malformed buffer yields {}
   * rather than failing the activity (the workflow parses its own copy of the stream).
   */
  private consolidatedArgs(call: Interactions.FunctionCallStep & { argumentsJson?: string }): Record<string, unknown> {
    const raw = call.argumentsJson;
    if (!raw) return { ...call.arguments };
    try {
      const parsed: unknown = JSON.parse(raw);
      return parsed !== null && typeof parsed === "object" && !Array.isArray(parsed)
        ? (parsed as Record<string, unknown>)
        : {};
    } catch {
      return {};
    }
  }
}
