import { randomUUID } from "node:crypto";
import {
  Model,
  type BaseModelConfig,
  type Message,
  type ModelStreamEvent,
  type StreamOptions,
} from "@strands-agents/sdk";
import { OpenAIModel } from "@strands-agents/sdk/models/openai";
import { StrandsPlugin } from "../../../src/ai-sdks/strands-agents/index.ts";
import { lineageTests } from "../../lineage.ts";

class RollThenEchoModel extends Model<BaseModelConfig> {
  override updateConfig(_config: BaseModelConfig): void {}

  override getConfig(): BaseModelConfig {
    return { modelId: "dice" };
  }

  override async *stream(
    messages: Message[],
    options?: StreamOptions,
  ): AsyncIterable<ModelStreamEvent> {
    yield { type: "modelMessageStartEvent", role: "assistant" };

    const rolls = messages.at(-1)?.content.flatMap((block) =>
      block.type === "toolResultBlock"
        ? block.content.flatMap((part) => (part.type === "textBlock" ? [part.text] : []))
        : [],
    );
    if (rolls?.length) {
      const text = rolls.length === 1 ? rolls[0]! : `Rolls: ${rolls.join(", ")}`;
      yield { type: "modelContentBlockStartEvent" };
      yield { type: "modelContentBlockDeltaEvent", delta: { type: "textDelta", text } };
      yield { type: "modelContentBlockStopEvent" };
      yield { type: "modelMessageStopEvent", stopReason: "endTurn" };
      return;
    }

    for (const { name } of options?.toolSpecs ?? []) {
      yield {
        type: "modelContentBlockStartEvent",
        start: { type: "toolUseStart", name, toolUseId: randomUUID() },
      };
      yield {
        type: "modelContentBlockDeltaEvent",
        delta: { type: "toolUseInputDelta", input: "{}" },
      };
      yield { type: "modelContentBlockStopEvent" };
    }

    yield { type: "modelMessageStopEvent", stopReason: "toolUse" };
  }
}

lineageTests(
  import.meta.url,
  (live) =>
    new StrandsPlugin({
      models: {
        dice: () => (live ? new OpenAIModel({ modelId: "gpt-6-sol" }) : new RollThenEchoModel()),
      },
    }),
);
