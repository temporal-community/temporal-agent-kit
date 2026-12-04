/**
 * Parallel same-model calls, told apart by their model_interaction_id. A model called once in
 * the group needs no tag. Every pane uses this, so a call reads the same in State Flow, Logs
 * and Chat — opaque #N start-order numbers did not help a developer find the call on the wire.
 * The full id stays in the label; layout fades or wraps when space is short, as elsewhere.
 */

/** True for each entry whose model name appears more than once in the group. */
export function sameModelNeedsTag(models: readonly string[]): boolean[] {
  const totals = new Map<string, number>();
  for (const model of models) totals.set(model, (totals.get(model) ?? 0) + 1);
  return models.map((model) => (totals.get(model) ?? 0) >= 2);
}

/** `gpt-5.4-mini · mi-hotels` when tagged; plain model name otherwise. */
export function labeledModel(
  model: string,
  interactionId: string | null | undefined,
  needsTag: boolean
): string {
  if (!needsTag || interactionId == null || interactionId === "") return model;
  return `${model} · ${interactionId}`;
}
