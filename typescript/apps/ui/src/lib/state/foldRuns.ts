/**
 * A folded card's calls as the order they ran in. Calls that ran together (one batch, see
 * flowProjection's flowGroup) share a row per name; back-to-back rows of one name merge, and say
 * how many batches they hold. Tokens stay per row and per name: providers count them differently
 * (see cost/pricing.ts), so a card never adds them across names.
 */

export interface FoldCall {
  id: string;
  name: string;
  /** flowGroup: calls with one value started before any of them finished. */
  batch?: number;
  state: string;
  inputTokens?: number;
  outputTokens?: number;
  unreported?: boolean;
}

export interface FoldTokens {
  input: number;
  output: number;
  /** Calls whose usage never arrived, so the sums are a floor. */
  unreported: number;
}

export interface FoldRun {
  key: string;
  name: string;
  ids: string[];
  /** How many batches the row merged; equal to `ids.length` when they ran one at a time. */
  batches: number;
  /** The first batch the row holds, which is the row itself when batches are kept apart. */
  batch: number | undefined;
  state: string;
  tokens: FoldTokens | null;
  hidden: boolean;
}

export interface FoldLegendEntry {
  name: string;
  count: number;
  tokens: FoldTokens | null;
  hidden: boolean;
}

/* Most telling first: a row still working beats one that failed, which beats a finished one. */
function rowState(states: readonly string[]): string {
  return (
    states.find((state) => state === "running" || state === "streaming") ??
    states.find((state) => state === "requested" || state === "awaiting") ??
    states.find((state) => state === "failed" || state === "error") ??
    states.at(-1) ??
    "idle"
  );
}

function sumTokens(calls: readonly FoldCall[]): FoldTokens | null {
  if (!calls.some((call) => call.inputTokens != null || call.outputTokens != null)) return null;
  return {
    input: calls.reduce((sum, call) => sum + (call.inputTokens ?? 0), 0),
    output: calls.reduce((sum, call) => sum + (call.outputTokens ?? 0), 0),
    unreported: calls.filter((call) => call.unreported).length
  };
}

/** `merge: false` keeps each batch its own row, as a drilled-in run lists its batches. */
export function foldRuns(
  calls: readonly FoldCall[],
  hidden: ReadonlySet<string> = new Set(),
  { merge = true }: { merge?: boolean } = {}
): FoldRun[] {
  /* One row per name within each batch, in the order each name first appears in it. A call
     with no batch ran on its own. */
  const rows: { name: string; batchCount: number; calls: FoldCall[] }[] = [];
  let batchRows = new Map<string, FoldCall[]>();
  let currentBatch: number | undefined | null = null;
  const flush = () => {
    for (const [name, members] of batchRows) rows.push({ name, batchCount: 1, calls: members });
    batchRows = new Map();
  };
  for (const call of calls) {
    if (call.batch === undefined || call.batch !== currentBatch) flush();
    currentBatch = call.batch;
    const members = batchRows.get(call.name);
    if (members) members.push(call);
    else batchRows.set(call.name, [call]);
  }
  flush();

  const merged: typeof rows = [];
  for (const row of rows) {
    const last = merged.at(-1);
    if (merge && last && last.name === row.name) {
      last.calls.push(...row.calls);
      last.batchCount += 1;
    } else merged.push({ ...row, calls: [...row.calls] });
  }
  return merged.map((row) => ({
    key: row.calls[0]!.id,
    name: row.name,
    ids: row.calls.map((call) => call.id),
    batches: row.batchCount,
    batch: row.calls[0]!.batch,
    state: rowState(row.calls.map((call) => call.state)),
    tokens: sumTokens(row.calls),
    hidden: hidden.has(row.name)
  }));
}

export type FoldStatus = "running" | "waiting" | "failed" | "done";

/** How a call reads at a glance: still working, waiting to start or on a person, failed, or done. */
export function foldStatusOf(state: string): FoldStatus {
  if (state === "running" || state === "streaming") return "running";
  if (/requested|awaiting|approval|queued|pending/.test(state)) return "waiting";
  if (/fail|error|denied/.test(state)) return "failed";
  return "done";
}

/** A card's calls by status, most urgent first, only the statuses it has. */
export function foldStatusCounts(calls: readonly FoldCall[]): { status: FoldStatus; count: number }[] {
  const order: FoldStatus[] = ["failed", "waiting", "running", "done"];
  const counts = new Map<FoldStatus, number>();
  for (const call of calls) {
    const status = foldStatusOf(call.state);
    counts.set(status, (counts.get(status) ?? 0) + 1);
  }
  return order.flatMap((status) => (counts.get(status) ? [{ status, count: counts.get(status)! }] : []));
}

/** Every name on the card, most calls first and ties by name, each with its own tokens. */
export function foldLegend(calls: readonly FoldCall[], hidden: ReadonlySet<string> = new Set()): FoldLegendEntry[] {
  const byName = new Map<string, FoldCall[]>();
  for (const call of calls) {
    const members = byName.get(call.name);
    if (members) members.push(call);
    else byName.set(call.name, [call]);
  }
  return [...byName]
    .map(([name, members]) => ({ name, count: members.length, tokens: sumTokens(members), hidden: hidden.has(name) }))
    .sort((a, b) => b.count - a.count || a.name.localeCompare(b.name));
}

export interface HiddenRuns {
  key: string;
  hiddenCalls: number;
  names: string[];
}

/** The rows a card draws: back-to-back hidden rows become one marker, so the order still reads. */
export function runRows(runs: readonly FoldRun[]): (FoldRun | HiddenRuns)[] {
  const rows: (FoldRun | HiddenRuns)[] = [];
  for (const run of runs) {
    const last = rows.at(-1);
    if (!run.hidden) rows.push(run);
    else if (last && "hiddenCalls" in last) {
      last.hiddenCalls += run.ids.length;
      if (!last.names.includes(run.name)) last.names.push(run.name);
    } else rows.push({ key: `hidden-${run.key}`, hiddenCalls: run.ids.length, names: [run.name] });
  }
  return rows;
}

export type FoldLevel = "fold" | "run" | "batch";

export interface FoldCrumb {
  label: string;
  /** The steps below the fold that reach this crumb: `run:<key>`, then `batch:<n>`. */
  steps: string[];
}

/* Batches in the order they first appear; a call with no batch is never grouped. */
function batchesOf(calls: readonly FoldCall[]): number[] {
  return [...new Set(calls.flatMap((call) => (call.batch === undefined ? [] : [call.batch])))];
}

function runLabel(run: FoldRun): string {
  const shape = runShape(run);
  return run.ids.length > 1 ? `${run.name} ×${run.ids.length}${shape ? ` · ${shape}` : ""}` : run.name;
}

/**
 * Where a drill path below a fold lands: the calls at that level and the crumbs that reach it.
 * Null when a step no longer resolves, as when the run it named has not arrived in this view.
 */
export function resolveFoldSteps(
  calls: readonly FoldCall[],
  steps: readonly string[]
): { calls: FoldCall[]; level: FoldLevel; trail: FoldCrumb[] } | null {
  let current = [...calls];
  let level: FoldLevel = "fold";
  const at: string[] = [];
  const trail: FoldCrumb[] = [];
  for (const step of steps) {
    if (step.startsWith("run:") && level === "fold") {
      const run = foldRuns(current).find((candidate) => candidate.key === step.slice("run:".length));
      if (!run) return null;
      const ids = new Set(run.ids);
      current = current.filter((call) => ids.has(call.id));
      level = "run";
      trail.push({ label: runLabel(run), steps: [...at, step] });
    } else if (step.startsWith("batch:") && level !== "batch") {
      const batch = Number(step.slice("batch:".length));
      const index = batchesOf(current).indexOf(batch);
      if (index < 0) return null;
      current = current.filter((call) => call.batch === batch);
      level = "batch";
      trail.push({ label: `Batch ${index + 1}`, steps: [...at, step] });
    } else return null;
    at.push(step);
  }
  return { calls: current, level, trail };
}

export type FoldItem =
  | { kind: "call"; call: FoldCall }
  /* `steps` reach the group from the level asked for, through any level it opened on its own. */
  | { kind: "group"; steps: string[]; calls: FoldCall[]; title: string; subtitle?: string; level: "run" | "batch" };

/**
 * What a level draws, in order: a group for each run or batch of several calls, a call of its own
 * otherwise. Hidden names are left out. On a drilled-in level (`open`), one group opens itself, so
 * a drill never lands on a canvas of one card.
 */
export function foldLevelItems(
  level: FoldLevel,
  calls: readonly FoldCall[],
  hidden: ReadonlySet<string> = new Set(),
  { open = true }: { open?: boolean } = {}
): FoldItem[] {
  const shown = calls.filter((call) => !hidden.has(call.name));
  const shownById = new Map(shown.map((call) => [call.id, call]));
  const items: FoldItem[] = [];
  if (level === "fold") {
    for (const run of foldRuns(calls)) {
      const members = run.ids.flatMap((id) => shownById.get(id) ?? []);
      if (members.length === 1) items.push({ kind: "call", call: members[0]! });
      else if (members.length > 1)
        items.push({ kind: "group", steps: [`run:${run.key}`], calls: members, title: run.name, subtitle: runShape(run) ?? undefined, level: "run" });
    }
  } else if (level === "run") {
    const batches = batchesOf(shown);
    if (batches.length <= 1) return shown.map((call) => ({ kind: "call", call }));
    const byBatch = new Map<number, FoldCall[]>();
    for (const call of shown) {
      if (call.batch === undefined) continue;
      const list = byBatch.get(call.batch);
      if (list) list.push(call);
      else byBatch.set(call.batch, [call]);
    }
    const placed = new Set<number>();
    const batchIndex = new Map(batches.map((batch, index) => [batch, index]));
    for (const call of shown) {
      if (call.batch === undefined) {
        items.push({ kind: "call", call });
        continue;
      }
      if (placed.has(call.batch)) continue;
      placed.add(call.batch);
      const members = byBatch.get(call.batch)!;
      if (members.length === 1) items.push({ kind: "call", call });
      else
        items.push({
          kind: "group",
          steps: [`batch:${call.batch}`],
          calls: members,
          title: `Batch ${batchIndex.get(call.batch)! + 1}`,
          subtitle: "parallel",
          level: "batch"
        });
    }
  } else {
    return shown.map((call) => ({ kind: "call", call }));
  }
  const only = items.length === 1 ? items[0]! : null;
  if (!open || only?.kind !== "group") return items;
  return foldLevelItems(only.level, only.calls, hidden).map((item) =>
    item.kind === "group" ? { ...item, steps: [...only.steps, ...item.steps] } : item
  );
}

/** How a row says it ran: together, one after another, or in several batches. */
export function runShape(run: Pick<FoldRun, "ids" | "batches">): string | null {
  if (run.ids.length < 2) return null;
  if (run.batches === 1) return "parallel";
  if (run.batches === run.ids.length) return "in sequence";
  return `${run.batches} batches`;
}
