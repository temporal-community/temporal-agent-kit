/**
 * Model calls that ran together, told apart by the order they started. A model called once in
 * the group gets no number, so only calls that would read alike are numbered:
 * `["gpt", "claude", "gpt"]` → `[1, null, 2]`. Every pane numbers a group with this, so a call
 * reads the same in State Flow, Logs and Chat.
 */
export function sameModelNumbers(models: readonly string[]): (number | null)[] {
  const totals = new Map<string, number>();
  for (const model of models) totals.set(model, (totals.get(model) ?? 0) + 1);
  const seen = new Map<string, number>();
  return models.map((model) => {
    if ((totals.get(model) ?? 0) < 2) return null;
    const number = (seen.get(model) ?? 0) + 1;
    seen.set(model, number);
    return number;
  });
}

/** A call's name with its number, when it has one: "gpt-5.4-mini #2". */
export const numberedModel = (model: string, number: number | null): string => (number == null ? model : `${model} #${number}`);
