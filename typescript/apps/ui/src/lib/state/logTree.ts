/**
 * The Logs pane's rows as a tree, and which of them are signal.
 *
 * The tree is the chat trace's steps (`traceSteps`): a call's request, gate, run and result share a
 * `tool_id`, a model call is its start and end, a subagent is its id. A step of one event stays a
 * plain row; a step of several becomes a head with its events under it. Two relations nest one step
 * under another: a call a Code Mode script made goes under that script's host, and every event of a
 * subagent's workflow goes under the step that started it. Both come from the rows alone.
 */
import type { SubagentUnavailableCode } from "$lib/api/types";
import type { StatusKind } from "$lib/components/primitives/StatusChip.svelte";
import { formatTokens } from "$lib/cost/pricing";
import { codeModeHostsByRow } from "$lib/state/codeModeNesting";
import { labeledModel, sameModelNeedsTag } from "$lib/state/modelCallNumbers";
import type { ReplayLogRow, ReplayMarkerTone } from "$lib/state/replayLog";
import { traceSteps, type StepState, type TraceStep } from "$lib/state/replyStatus";

/* A step's glyph, in the chat trace and on a log head. */
export const STEP_GLYPHS: Record<StepState, StatusKind> = {
  requested: "tool",
  awaiting: "approval",
  running: "tool",
  done: "complete",
  failed: "error",
  rejected: "rejected"
};

/** What an awaiting call waits on: an evaluator deciding now, the attached client, or a person. */
function awaitingGlyph(rows: readonly ReplayLogRow[]): StatusKind {
  const evaluation = rows.findLast((row) => row.event.startsWith("auto_approval_evaluation_"));
  if (evaluation?.event === "auto_approval_evaluation_started") return "autoreview";
  if (rows.some((row) => row.event === "callback_requested")) return "callback";
  return "approval";
}

/**
 * Kind-aware glyph for a TraceStep so live model calls, thoughts, subagents, and tools
 * each display their distinct Ring v2 motion glyph while settled steps keep STEP_GLYPHS.
 */
export function stepGlyph(
  step: Pick<TraceStep, "kind" | "state"> & { rows?: readonly ReplayLogRow[]; glyph?: StatusKind }
): StatusKind {
  if (step.glyph) return step.glyph;
  if (step.state === "awaiting") return awaitingGlyph(step.rows ?? []);
  if (step.state === "running" || step.state === "requested") {
    if (step.kind === "model") return "model";
    if (step.kind === "subagent") return "delegating";
    if (step.kind === "thought") return "reasoning";
    return "tool";
  }
  return STEP_GLYPHS[step.state];
}

/**
 * Why a row is worth the reader's eye, strongest first. A row with none is routine and drawn dim.
 * Read from what the log already says about a row, never its words: its tone, its actor, and the
 * marker the scrubber flags it with.
 */
export type LogSignal = ReplayMarkerTone | "approved";
const SIGNAL_RANK: readonly LogSignal[] = ["error", "approval", "queue", "approved"];

export function logSignal(row: ReplayLogRow): LogSignal | null {
  if (row.tone === "error" || row.actor === "error") return "error";
  if (row.marker) return row.marker;
  if (row.tone === "approval") return "approval";
  if (row.actor === "approval" && row.tone === "done") return "approved";
  return null;
}

export type LogLine =
  | { kind: "row"; id: string; row: ReplayLogRow; depth: number; signal: LogSignal | null; underStep: boolean }
  | {
      kind: "step";
      id: string;
      step: TraceStep;
      depth: number;
      /** The strongest signal of anything under it, so a folded head still says it. */
      signal: LogSignal | null;
      collapsed: boolean;
      /** Every row under it, to find the playhead inside a folded head. */
      rowIds: ReadonlySet<string>;
    };

interface StepNode {
  step: TraceStep;
  ordinal: number;
  children: StepNode[];
  /** Synthetic container (e.g. a parallel model group) whose own `step.rows` belong to its children. */
  synthetic?: boolean;
}

function stepOrdinalRange(node: StepNode): { start: number; end: number } {
  const start = node.ordinal;
  if (
    node.step.state === "running" ||
    node.step.state === "awaiting" ||
    node.step.state === "requested"
  ) {
    return { start, end: Number.POSITIVE_INFINITY };
  }
  let end = start;
  for (const row of node.step.rows) {
    if (row.ordinal > end) end = row.ordinal;
  }
  return { start, end };
}

function groupParallelSiblings(
  siblings: StepNode[],
  kind: "model" | "tool" | "subagent"
): { nodes: StepNode[]; members: Set<StepNode> } {
  const members = new Set<StepNode>();
  const candidates = siblings
    .filter((node) => !node.synthetic && node.step.kind === kind)
    .sort((a, b) => a.ordinal - b.ordinal);
  if (candidates.length < 2) return { nodes: siblings, members };

  /* Steps ran together when each started before any of them ended; State Flow groups model calls
     by the same rule. Joining while any member still ran chained a pipeline that keeps two calls
     going into one group of hundreds. */
  const clusters: StepNode[][] = [];
  let current: StepNode[] = [];
  let firstEnd = -1;
  for (const node of candidates) {
    const { start, end } = stepOrdinalRange(node);
    if (current.length === 0) {
      current = [node];
      firstEnd = end;
      continue;
    }
    if (start < firstEnd) {
      current.push(node);
      if (end < firstEnd) firstEnd = end;
    } else {
      if (current.length >= 2) clusters.push(current);
      current = [node];
      firstEnd = end;
    }
  }
  if (current.length >= 2) clusters.push(current);
  if (clusters.length === 0) return { nodes: siblings, members };

  const groupByFirst = new Map<StepNode, StepNode>();
  const grouped = new Set<StepNode>();
  for (const cluster of clusters) {
    for (const member of cluster) {
      members.add(member);
      grouped.add(member);
    }
    const needsTag =
      kind === "model" ? sameModelNeedsTag(cluster.map((member) => member.step.name)) : [];

    let totalTokens = 0;
    let minStart = Number.POSITIVE_INFINITY;
    let maxTime = 0;
    const allRows: ReplayLogRow[] = [];
    for (const [index, member] of cluster.entries()) {
      if (needsTag[index]) {
        const interactionId =
          member.step.rows.find((row) => row.modelInteractionId)?.modelInteractionId ?? null;
        member.step = {
          ...member.step,
          name: labeledModel(member.step.name, interactionId, true)
        };
      }
      for (const row of member.step.rows) {
        allRows.push(row);
        if (kind === "model" && row.usage?.total) totalTokens += row.usage.total;
        if (Number.isFinite(row.timestamp) && row.timestamp > 0) {
          if (row.timestamp < minStart) minStart = row.timestamp;
          if (row.timestamp > maxTime) maxTime = row.timestamp;
        }
      }
    }
    allRows.sort((a, b) => a.ordinal - b.ordinal);
    const anyAwaiting = cluster.some((member) => member.step.state === "awaiting");
    const anyRunning = cluster.some((member) => member.step.state === "running" || member.step.state === "requested");
    const anyFailed = cluster.some((member) => member.step.state === "failed" || member.step.state === "rejected");
    const state: StepState = anyAwaiting ? "awaiting" : anyRunning ? "running" : anyFailed ? "failed" : "done";
    const startedAt = Number.isFinite(minStart) ? minStart : cluster[0]!.step.startedAt;
    const durationMs = maxTime > startedAt ? Math.round((maxTime - startedAt) * 1000) : null;
    const groupLabel =
      kind === "subagent"
        ? `${cluster.length} parallel subagents`
        : `${cluster.length} parallel ${kind} calls`;
    const groupStep: TraceStep = {
      id: `parallel-${kind}s-${cluster[0]!.step.id}`,
      kind,
      name: groupLabel,
      state,
      /* While it runs its ring fills by members finished and each member says its own state, so
         a member's failure is not the group's word until the group is done. */
      status: anyAwaiting ? "awaiting" : !anyRunning && anyFailed ? "failed" : "",
      note: kind === "model" && totalTokens > 0 ? `${formatTokens(totalTokens)} tok` : "",
      nested: false,
      startedAt,
      durationMs,
      rows: allRows
    };
    groupByFirst.set(cluster[0]!, {
      step: groupStep,
      ordinal: cluster[0]!.ordinal,
      children: cluster,
      synthetic: true
    });
  }

  const out: StepNode[] = [];
  for (const node of siblings) {
    const group = groupByFirst.get(node);
    if (group) {
      out.push(group);
      continue;
    }
    if (grouped.has(node)) continue;
    out.push(node);
  }
  return { nodes: out, members };
}

function stepTree(
  rows: readonly ReplayLogRow[],
  { nestCodeMode = true, groupTools = true }: { nestCodeMode?: boolean; groupTools?: boolean } = {}
): StepNode[] {
  const hosts = nestCodeMode ? codeModeHostsByRow(rows) : new Map<string, string>();
  const nodes = traceSteps(rows).map((step) => ({ step, ordinal: step.rows[0]!.ordinal, children: [] as StepNode[] }));
  const tools = new Map<string, StepNode>();
  const subagents = new Map<string, StepNode>();
  for (const node of nodes) {
    const first = node.step.rows[0]!;
    if (nestCodeMode && node.step.kind === "tool" && first.toolId) tools.set(`${first.workflowId ?? ""}:${first.toolId}`, node);
    if (node.step.kind !== "subagent") continue;
    for (const row of node.step.rows) {
      if (row.childWorkflowId && row.childWorkflowId !== row.workflowId) subagents.set(row.childWorkflowId, node);
    }
  }
  const roots: StepNode[] = [];
  for (const node of nodes) {
    const first = node.step.rows[0]!;
    const host = hosts.get(first.id);
    const parent =
      (host != null ? tools.get(`${first.workflowId ?? ""}:${host}`) : undefined) ??
      (first.workflowId != null ? subagents.get(first.workflowId) : undefined);
    /* Only under something that came first, which is also what keeps the tree acyclic. */
    if (parent && parent.ordinal < node.ordinal) parent.children.push(node);
    else roots.push(node);
  }

  const foldParallel = (siblings: StepNode[]): StepNode[] => {
    const { nodes: afterModels, members: parallelModels } = groupParallelSiblings(siblings, "model");
    let remaining = afterModels;
    if (parallelModels.size > 0) {
      const parallelByInteraction = new Map<string, StepNode>();
      for (const modelNode of parallelModels) {
        const first = modelNode.step.rows[0]!;
        if (first.modelInteractionId) {
          parallelByInteraction.set(`${first.workflowId ?? ""}:${first.modelInteractionId}`, modelNode);
        }
      }
      remaining = [];
      for (const node of afterModels) {
        if (!node.synthetic && (node.step.kind === "thought" || node.step.kind === "tool")) {
          const first = node.step.rows[0]!;
          const miId = first.modelInteractionId;
          const owner = miId ? parallelByInteraction.get(`${first.workflowId ?? ""}:${miId}`) : undefined;
          if (owner && owner.ordinal < node.ordinal) {
            owner.children.push(node);
            continue;
          }
        }
        remaining.push(node);
      }
    }
    const { nodes: afterTools } = groupTools ? groupParallelSiblings(remaining, "tool") : { nodes: remaining };
    const { nodes: afterSubagents } = groupParallelSiblings(afterTools, "subagent");
    for (const node of afterSubagents) {
      if (node.children.length > 0) {
        node.children = node.synthetic
          ? node.children.map((child) => (child.children.length > 0 ? { ...child, children: foldParallel(child.children) } : child))
          : foldParallel(node.children);
      }
    }
    return afterSubagents;
  };

  const tree = foldParallel(roots);
  for (const root of tree) readLive(root);
  return tree;
}

const isLive = (step: TraceStep) => step.state === "running" || step.state === "requested" || step.state === "awaiting";
const isSettled = (step: TraceStep) => step.state === "done" || step.state === "failed" || step.state === "rejected";

/** Every real (non-group) step under a node, at any depth. */
function descendants(node: StepNode): StepNode[] {
  return node.children.flatMap((child) => [...(child.synthetic ? [] : [child]), ...descendants(child)]);
}

/* Why a subagent's stream could not be read, as the ring for it. No code names no cause. */
const UNAVAILABLE_GLYPHS: Record<SubagentUnavailableCode, StatusKind> = {
  stalled: "stuck",
  ended_mid_turn: "interrupted",
  read_failed: "unknown",
  closed_not_replayable: "closed"
};

/** The ring for a `subagent_stream_unavailable` row, by the cause it names. */
function unavailableGlyph(row: Pick<ReplayLogRow, "reasonCode">): StatusKind {
  return row.reasonCode ? UNAVAILABLE_GLYPHS[row.reasonCode] : "unknown";
}

/** Whether this subagent holds a message from the parent it has not yet replied to. */
function handlingMessage(rows: readonly ReplayLogRow[]): boolean {
  const last = rows.findLast((row) => row.event === "subagent_message_sent" || row.event === "subagent_reply_received");
  return last?.event === "subagent_message_sent";
}

/**
 * What a head can say from its rows and the steps under it, read once the tree is built. A live
 * parallel group fills by the share of its members finished, and a finished one that ended mixed
 * splits its ring by outcome. A running subagent takes the glyph of its own newest live step (one
 * waiting on someone first), else is busy with a message the parent sent it, else is idle; one
 * whose stream could not be read says why. A model call whose own tool is still running is
 * waiting on that result, not streaming. Each comes from the rows, never a guess.
 */
function readLive(node: StepNode): void {
  for (const child of node.children) readLive(child);
  const { step } = node;
  if (node.synthetic) {
    if (isLive(step)) {
      if (step.state !== "awaiting") {
        step.progress = Math.round((node.children.filter((child) => isSettled(child.step)).length / node.children.length) * 100);
      }
      return;
    }
    const failed = node.children.filter((child) => child.step.state === "failed" || child.step.state === "rejected").length;
    if (failed > 0 && failed < node.children.length) step.rollup = { done: node.children.length - failed, failed };
    return;
  }
  if (step.kind === "subagent") {
    const unavailable = step.rows.findLast((row) => row.event === "subagent_stream_unavailable");
    if (unavailable) {
      step.glyph = unavailableGlyph(unavailable);
      return;
    }
    if (step.state !== "running") return;
    const live = descendants(node).filter((child) => isLive(child.step));
    const newest = live.find((child) => child.step.state === "awaiting") ?? live.sort((a, b) => b.ordinal - a.ordinal)[0];
    step.glyph = newest ? stepGlyph(newest.step) : handlingMessage(step.rows) ? "thinking" : "idle";
    return;
  }
  if (step.kind === "model" && isLive(step) && node.children.some((child) => child.step.kind === "tool" && isLive(child.step))) {
    step.glyph = "toolwait";
  }
}

/**
 * The chat work summary's hierarchical step tree: groups parallel model interactions
 * (nesting each interaction's thoughts and tools under it), parallel tools, and parallel
 * subagents (recursively nesting each subagent's own work), while keeping Code Mode
 * host calls as flat indented siblings matching the chat trace layout.
 */
export function chatStepTree(rows: readonly ReplayLogRow[]): TraceStep[] {
  const toStep = (node: StepNode): TraceStep => ({
    ...node.step,
    ...(node.synthetic ? { synthetic: true } : {}),
    ...(node.children.length > 0 ? { children: node.children.map(toStep) } : {})
  });
  return stepTree(rows, { nestCodeMode: false, groupTools: false }).map(toStep);
}

const strongest = (signals: Iterable<LogSignal | null>): LogSignal | null => {
  let best: LogSignal | null = null;
  for (const signal of signals) {
    if (signal && (best == null || SIGNAL_RANK.indexOf(signal) < SIGNAL_RANK.indexOf(best))) best = signal;
  }
  return best;
};

/**
 * The tree drawn as lines. A head folds when the reader folds it, or, by default, when nothing
 * under it is signal: its routine events are one click away instead of a screen long. A parallel
 * group or a subagent is never folded by default, filter or not, so its work reads the same either
 * way. `expandAll` overrides the default (a search or a filter must show what it matched) but not
 * the reader.
 */
export function logLines(
  rows: readonly ReplayLogRow[],
  collapsed: Readonly<Record<string, boolean>> = {},
  expandAll = false
): LogLine[] {
  const rowLine = (row: ReplayLogRow, depth: number, underStep: boolean): LogLine => ({
    kind: "row",
    id: row.id,
    row,
    depth,
    signal: logSignal(row),
    underStep
  });
  const visit = (node: StepNode, depth: number, underStep: boolean): LogLine[] => {
    const { step } = node;
    if (!node.synthetic && step.rows.length === 1 && node.children.length === 0) {
      return [rowLine(step.rows[0]!, depth, underStep)];
    }
    const ownRows = node.synthetic ? [] : step.rows.map((row) => ({ ordinal: row.ordinal, row, node: null }));
    const under = [
      ...ownRows,
      ...node.children.map((child) => ({ ordinal: child.ordinal, row: null, node: child }))
    ]
      .sort((a, b) => a.ordinal - b.ordinal)
      .flatMap((item) => (item.row ? [rowLine(item.row, depth + 1, true)] : visit(item.node!, depth + 1, true)));
    const signal = strongest(under.map((line) => line.signal));
    /* A group or a subagent holds whole steps, not one call's events, so it opens whatever the
       filter: the routine-call fold is for the calls inside it. */
    const container = node.synthetic || step.kind === "subagent";
    const folded = collapsed[step.id] ?? (container ? false : !expandAll && signal == null);
    const head: LogLine = {
      kind: "step",
      id: `step-${step.id}`,
      step,
      depth,
      signal,
      collapsed: folded,
      rowIds: new Set(under.flatMap((line) => (line.kind === "row" ? [line.row.id] : [...line.rowIds])))
    };
    return folded ? [head] : [head, ...under];
  };
  /* A subagent's event whose starter is not in this list (filtered out, or not yet arrived) still
     steps in once, as it always has. */
  return stepTree(rows).flatMap((root) => visit(root, root.step.rows[0]!.parentTurnNumber != null ? 1 : 0, false));
}
