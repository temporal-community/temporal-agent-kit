// Identifies the in-flight turn for code that publishes to the agent's stream from outside the
// workflow, e.g. an activity (Python's stream_context.py).

import { z } from "zod";

export const ToolRef = z.object({ tool_id: z.string() });
export type ToolRef = z.output<typeof ToolRef>;
export function isToolRef(ref: ToolRef | ModelInteractionRef | null): ref is ToolRef {
  return ToolRef.safeParse(ref).success;
}

export const ModelInteractionRef = z.object({ model_interaction_id: z.string() });
export type ModelInteractionRef = z.output<typeof ModelInteractionRef>;

export const ToolScopeSchema = z.object({
  parent: z.union([ToolRef, ModelInteractionRef]).nullable(),
  current: ToolRef.nullable(),
});
export type ToolScope = z.output<typeof ToolScopeSchema>;
export function isToolScope(scope: Scope | null): scope is ToolScope & { current: ToolRef } {
  if (scope === null || scope.current === null) return false;

  return ToolScopeSchema.safeParse(scope).success;
}

export const ModelInteractionScopeSchema = z.object({
  parent: ToolRef.nullable(),
  current: ModelInteractionRef.nullable(),
});
export type ModelInteractionScope = z.output<typeof ModelInteractionScopeSchema>;
export function isModelInteractionScope(
  scope: Scope | null,
): scope is ModelInteractionScope & { current: ModelInteractionRef } {
  if (scope === null || scope.current === null) return false;

  return ModelInteractionScopeSchema.safeParse(scope).success;
}

export const ScopeSchema = z.union([ModelInteractionScopeSchema, ToolScopeSchema]);
export type Scope = z.output<typeof ScopeSchema>;

export const TurnStreamContextSchema = z.object({
  turn_id: z.string(),
  turn_number: z.number().int(),
  message_id: z.string().nullable().default(null),
  agent_id: z.string(),
  // Whether the activity publishes model text deltas: the caller's AgentConfig.stream_model_deltas,
  // else the agent's streamModelDeltasDefault. True by default so a payload written before this
  // field existed keeps streaming.
  stream_model_deltas: z.boolean().default(true),
  scope: ScopeSchema.nullable(),
});
export type TurnStreamContext = z.output<typeof TurnStreamContextSchema>;
