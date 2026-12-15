// Identifies the in-flight turn for code that publishes to the agent's stream from outside the
// workflow, e.g. an activity (Python's stream_context.py).

import { z } from "zod";

export const TurnStreamContextSchema = z.object({
  turn_id: z.string(),
  turn_number: z.number().int(),
  message_id: z.string().nullable().default(null),
  agent_id: z.string(),
  // Whether the activity publishes model text deltas: the caller's AgentConfig.stream_model_deltas,
  // else the agent's streamModelDeltasDefault. True by default so a payload written before this
  // field existed keeps streaming.
  stream_model_deltas: z.boolean().default(true),
});
export type TurnStreamContext = z.output<typeof TurnStreamContextSchema>;
