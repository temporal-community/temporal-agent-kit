import { GoogleGenAI } from "@google/genai";
import {
  GoogleGenAIPlugin,
  type GeminiInteractionsClient,
} from "../../../src/ai-sdks/google-genai-plugin/index.ts";
import { lineageTests } from "../../lineage.ts";
import { call, completed, stream, text } from "./script.ts";

const gemini: GeminiInteractionsClient = {
  interactions: {
    async create(params) {
      const instructions = "system_instruction" in params ? params.system_instruction : "";
      const referee = instructions?.includes("Referee");
      const player = referee ? "Referee" : instructions?.includes("Red") ? "Red" : "Blue";
      if (!Array.isArray(params.input)) throw new Error("Expected conversation steps");

      if (params.input.at(-1)?.type === "user_input") {
        const names = referee ? ["roll_red", "roll_blue"] : ["roll_die"];
        return stream([
          ...names.flatMap((name, index) => call(index, `${player}-${name}`, name, "{}")),
          {
            event_type: "interaction.completed",
            interaction: { id: `${player}-calls`, status: "requires_action" },
          },
        ]);
      }

      const rolls: string[] = [];
      for (const step of params.input) {
        if (step.type === "function_result") rolls.push(String(step.result));
      }

      const reply = referee ? `Rolls: ${rolls.join(", ")}` : rolls[0]!;
      return stream([...text(0, reply), completed(`${player}-reply`)]);
    },
  },
};

lineageTests(import.meta.url, (live) => new GoogleGenAIPlugin(live ? new GoogleGenAI({}) : gemini));
