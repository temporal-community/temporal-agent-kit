import type { Edge, Node, NodeHandle, Position } from "@xyflow/svelte";
import type {
  AgentInterfaceFunction,
  AgentSseFrame,
  MessageId,
  SubagentUnavailableCode,
  ToolId
} from "$lib/api/types";
import { kindFromState } from "$lib/components/flow/AgentStateNode.svelte";
import type { Metric } from "$lib/components/primitives/metrics";
import { STATUS_TONES } from "$lib/components/primitives/StatusChip.svelte";
import {
  costLedger,
  formatTokens,
  mergeCostSummaries,
  tokenFigure,
  UNREPORTED_TIP,
  type CostSummary
} from "$lib/cost/pricing";
import { renderUserMessage } from "$lib/state/inboundMessageText";
import { handlerReply, outputSchemaTracker, streamingIsData, stripJsonFence } from "$lib/state/handlerReply";
import { UNKNOWN_TOOL_INPUT } from "$lib/state/logValue";
import {
  foldLegend,
  foldLevelItems,
  foldRuns,
  foldStatusCounts,
  resolveFoldSteps,
  runRows,
  type FoldCall,
  type FoldLegendEntry,
  type FoldStatus,
  type FoldRun
} from "$lib/state/foldRuns";
import { sameModelNeedsTag } from "$lib/state/modelCallNumbers";
import { formatDuration, modelInteractionIdOf } from "$lib/state/replayLog";
import { NO_THOUGHT_SUMMARY, thoughtDeltaText } from "$lib/state/thoughtSummary";
import { toolOutputText } from "$lib/state/toolOutput";

export type AgentNodeTone =
  | "neutral"
  | "agent"
  | "model"
  | "reasoning"
  | "tool"
  | "approval"
  | "done"
  | "error"
  | "queue";

export interface AgentNodeData {
  [key: string]: unknown;
  tone: AgentNodeTone;
  title: string;
  state: string;
  subtitle?: string;
  detail?: string;
  /** A runtime boundary's one line on why its detail is missing. */
  reason?: string;
  /** The header height the layout reserved around `reason`, which its text may not fill. */
  headerHeight?: number;
  /** `detail` is a prose reply, drawn as markdown; decided by handlerReply's rule. */
  markdown?: boolean;
  active?: boolean;
  size?: "default" | "large" | "container";
  /** A card's visual kind: prompt (user message), model (Cpu), tool (Wrench), or subagent (Bot). */
  variant?: "prompt" | "model" | "tool" | "subagent";
  runtimeRole?: "parent" | "subagent";
  workflowId?: string;
  statusTone?: AgentNodeTone;
  /** Lit ports by handle id, each in a CSS color; set by markEdgeCues. */
  ports?: Record<string, string>;
  approvalPort?: boolean;
  approvalDecisionPort?: boolean;
  nodeWidth?: number;
  nodeHeight?: number;
  /** Overrides the result body's height, in px. See codeModeScriptHeight. */
  resultHeight?: number;
  flowGroup?: number;
  metrics?: Metric[];
  /** Collapsible thought summary attached directly to a Model interaction card. */
  thought?: { label: string; text: string; streaming?: boolean };
  /** Compact icon+count summary for collapsed subagent cards. */
  summaryCounts?: { models: number; tools: number; subagents: number };
  /**
   * A folded card's calls (like Subagent activity): every name it holds, and the order they ran
   * in as runs (see foldRuns), drawn as a strip whose segments open their run.
   */
  legend?: readonly FoldLegendEntry[];
  runs?: readonly FoldRun[];
  /** The fold path a folded card opens onto the canvas (see AgentGraphOptions.foldPath). */
  drillPath?: readonly string[];
  /** A settled fold: its status line and strip only, its names one hover or drill away. */
  compact?: boolean;
  /** What a strip segment of this card opens: its run, or its batch. */
  rowDrill?: "run" | "batch";
  /** A folded card's calls by status (see foldStatusCounts), in place of a bare total. */
  statusCounts?: readonly { status: FoldStatus; count: number }[];
  interfaces?: AgentInterfaceSummary[];
  /** Never empty — see contextFor(). The inspector renders these in order. */
  context?: AgentNodeContext[];
}

export interface AgentInterfaceSummary {
  name: string;
  description?: string;
}

/**
 * One readable body for the node inspector.
 *
 * A node card shows a bounded preview and says so; this is where the rest of it
 * lives. Built here rather than in the inspector because the inspector only ever
 * receives node DATA — it has no frames to reach back into, which is exactly why
 * it used to apologise for having nothing to show over a model interaction that
 * had streamed 3,515 characters: `detail` was the only field it read, and
 * nodeDataFor has never set one for that kind.
 */
export interface AgentNodeContext {
  label: string;
  text: string;
  /** `markdown` is prose a model or person wrote, drawn by MarkdownMessage. */
  kind: "text" | "code" | "json" | "markdown";
}

export interface FoldTrailCrumb {
  label: string;
  path: string[];
}

export interface CallName {
  kind: "model" | "tool";
  name: string;
  count: number;
}

export interface AgentGraph {
  nodes: Node<AgentNodeData>[];
  edges: Edge[];
  activeTurn: number | null;
  status: "idle" | "running" | "replied" | "error";
  /** The latest turn's handler ended in an error. Kept past turn_end, which sets `status`
      back to idle. */
  failed: boolean;
  usage: CostSummary;
  /** Every model and tool name the graph holds, with its call count: what the name filter offers. */
  callNames: readonly CallName[];
  /** Where a drilled-in fold path landed, one crumb per level; absent at the agent itself. */
  foldTrail?: readonly FoldTrailCrumb[];
  /** Set on a subagent whose stream the merge gave up on: what the UI knows of it instead. */
  unreadable?: UnreadableChildState;
}

/**
 * What a subagent whose stream could not be read is doing, from what the UI knows without
 * that stream: the parent's reply, whether the parent stopped it, and Temporal's status. Never
 * from the free-text reason, and a missing stream alone is never an error.
 */
export type UnreadableChildState = "complete" | "error" | "closed" | "delegating" | "idle";

export interface UnreadableChildFacts {
  /** The parent's subagent_reply_received outcome for the child's latest turn. */
  reply?: "ok" | "error";
  stoppedByParent: boolean;
  /** Temporal's execution status, e.g. RUNNING or FAILED, when it has been asked. */
  executionStatus?: string;
  /** Closed as far as this console knows, which may be without a status. */
  closed: boolean;
}

export function unreadableChildState(facts: UnreadableChildFacts): UnreadableChildState {
  if (facts.reply === "ok") return "complete";
  if (facts.reply === "error") return "error";
  switch (facts.executionStatus) {
    case "FAILED":
    case "TIMED_OUT":
    case "TERMINATED":
      return "error";
    case "CANCELED":
    case "COMPLETED":
      return "closed";
  }
  if (facts.stoppedByParent || facts.closed) return "closed";
  return facts.executionStatus === "RUNNING" ? "delegating" : "idle";
}

const unreadableLooks: Record<UnreadableChildState, AgentNodeTone> = {
  complete: "done",
  error: "error",
  closed: "neutral",
  delegating: "agent",
  idle: "neutral"
};

/** The one line a boundary says about why its detail is missing. */
export function unreadableReasonLine(code: SubagentUnavailableCode | undefined, reason: string): string {
  if (code === undefined) return reason.trim() || "Its detail could not be read";
  switch (code) {
    case "closed_not_replayable":
      return "Finished before its detail could be replayed";
    case "read_failed":
      return "Its detail could not be read";
    case "ended_mid_turn":
      return "Ended mid-turn, before its detail was delivered";
    case "stalled":
      return "Stalled without delivering its turn";
    default: {
      const unhandled: never = code;
      throw new Error(`No reason line for ${String(unhandled)}`);
    }
  }
}

/** The inspector's account of a missing detail: the line, the merge's own words, and the facts. */
function unreadableContext(record: DelegationRecord, executionStatus: string | undefined): AgentNodeContext {
  const line = unreadableReasonLine(record.reasonCode, record.reason);
  const reported = record.reason.trim();
  return {
    label: "Why the detail is missing",
    text: [
      line,
      reported && reported !== line ? `Reported: ${reported}` : "",
      `Parent reply: ${record.reply ?? "none yet"}`,
      record.stoppedByParent ? "Stopped by its parent" : "",
      /* Asked once, on the marker, which lands before the parent's reply and any stop. */
      `Temporal status when last asked: ${executionStatus ?? "not known"}`
    ]
      .filter(Boolean)
      .join("\n"),
    kind: "text"
  };
}

export interface AgentGraphSource {
  workflowId: string;
  role: "parent" | "subagent";
  label: string;
  frames: AgentSseFrame[];
  parentWorkflowId?: string;
  subagentId?: string;
  agentKey?: string;
  agentInterface?: AgentInterfaceFunction[];
  stopped?: boolean;
  /** Temporal's execution status for this workflow, once something has asked. */
  executionStatus?: string;
}

/* Scalar fields only, here and in EvaluationRuntime: a checkpoint copies each record with a
   spread, so a nested array or object would be shared with the save and corrupt a restore. */
interface ToolRuntime {
  id: ToolId;
  name: string;
  status: AgentNodeData["state"];
  tone: AgentNodeTone;
  statusTone?: AgentNodeTone;
  detail?: string;
  /* Kept apart from `detail`, which the card overwrites with whatever happened
     last. The inspector wants both halves of the call, and the arguments the
     model chose were being thrown away the moment the tool answered. */
  input?: string;
  output?: string;
  isCodeMode?: boolean;
  script?: string;
  parentToolId?: ToolId;
  flowGroup?: number;
  /** True when a `tool_requested` frame preceded execution; false for direct `runner.run_tool` calls. */
  wasRequested?: boolean;
  /** The `model_interaction_id` on `tool_requested`, when the model requested this tool. */
  requestedByModelId?: string;
  /** Consecutive identical failures stacked onto this node, itself first. Absent = not stacked. */
  stackedIds?: ToolId[];
  /** The stacked failures share one flow group: a parallel batch that failed, not retries. */
  stackedTogether?: boolean;
}

/** One model interaction tracked by `model_interaction_id`. Scalar fields only for checkpoint copies. */
interface ModelInteractionRuntime {
  id: string;
  model: string;
  state: "running" | "finished" | "idle";
  reasoningState: "idle" | "waiting" | "running" | "captured";
  reasoningDetail: string;
  reasoningStartTs: number | null;
  reasoningEndTs: number | null;
  replyText: string;
  inputTokens: number;
  outputTokens: number;
  unreportedTokens: boolean;
  flowGroup: number;
}

/* The stream says when a thought starts but not when it ends; a call writing its reply has stopped
   thinking. Still "running", the card kept it open and sized for it, and squeezed the reply out. */
function endThoughtOnReply(mi: ModelInteractionRuntime): void {
  if (mi.reasoningState === "running") mi.reasoningState = "captured";
}

/**
 * A message handler that joined the open turn: its own input, model work and reply, apart
 * from the opener's, which keeps the fold's top-level fields. Scalar fields only, for the
 * same reason as ToolRuntime.
 */
interface LaneState {
  messageId: MessageId;
  handler: string;
  message: string;
  envelope: string;
  handlerState: "joined" | "running" | "replied" | "error";
  currentModel: string;
  modelState: string;
  reasoningState: string;
  reasoningDetail: string;
  replyText: string;
  replyIsData: boolean;
  replyState: string;
  outputSeen: boolean;
}

interface SteerRuntime {
  id: string;
  text: string;
  status: "queued" | "claimed" | "dropped";
  /** The outer call whose result carried it, once claimed; null for a claim without one. */
  toolId: ToolId | null;
  /** The lane of the participant that claimed it; null for the opener's. */
  claimLane: MessageId | null;
}

/** One run of an auto approval evaluator over one gated tool call. */
interface EvaluationRuntime {
  id: string;
  toolId: ToolId;
  toolName: string;
  evaluator: string;
  /* The card's status word. Past tense on purpose: AgentStateNode's kindFromState picks a
     chip by matching substrings like "approved" / "denied", so the raw verdicts "approve"
     and "deny" would both miss every rule and fall through to the neutral idle chip — a
     refused call rendering as if nothing had happened. */
  status: "evaluating" | "approved" | "denied" | "escalated" | "cancelled" | "failed";
  /* The verdict as the PROTOCOL spells it, kept apart from the display word above. The
     inspector is an audit surface and must show what the evaluator actually returned; the
     card's status word is chosen for the chip. Absent until it reaches one, and on a
     cancellation it usually never does. */
  verdict?: "approve" | "deny" | "escalate";
  tone: AgentNodeTone;
  statusTone?: AgentNodeTone;
  /** The evaluator's one-line reason, or the failure message. */
  detail?: string;
  /** Its structured reasoning, as JSON — the audit record the inspector renders. */
  reasoning?: string;
}

interface AgentGraphOptions {
  inputPlacement?: "external" | "runtime";
  showSubagentDispatch?: boolean;
  outputPlacement?: "external" | "runtime";
  agentInterface?: AgentInterfaceFunction[];
  embeddedToolGraphs?: AgentGraph[];
  /**
   * Draw the turn as it stands rather than as it happened: a settled tool leaves
   * the canvas. Off by default, so a caller that asks for nothing gets the
   * accumulated graph this file has always built.
   */
  focus?: boolean;
  /**
   * Tools that have settled but should still be drawn, so a call that finishes
   * says so before it goes rather than blinking out unacknowledged.
   *
   * Held here rather than computed from a clock, because this projection is also
   * what a scrub and a page-load replay run through: a tool that finished an hour
   * ago must not linger just because its frame is being read now. The caller owns
   * the timing and only ever puts a live settle in this set.
   */
  linger?: ReadonlySet<ToolId>;
  /** No edge is `animated`, so an open step's edge keeps its dash standing still. */
  reducedMotion?: boolean;
  /** Model and tool names the reader hid: their cards leave, and folded cards mark their rows. */
  hiddenNames?: ReadonlySet<string>;
  /**
   * Drill into a folded card, like drilling into a subagent: a fold id, then `run:<key>`, then
   * `batch:<n>`. The runtime then draws that level's runs, batches or calls in order, and
   * nothing else.
   */
  foldPath?: readonly string[];
}

type RuntimeNodeId =
  | "input"
  | "model"
  | "reasoning"
  | "mi-summary"
  | "mi-parallel"
  | "tool-parallel"
  | "tool-finished"
  | "tool-container"
  | "subagent"
  | "output"
  | ModelInteractionNodeId
  | ModelInteractionReasoningNodeId
  | ToolRuntimeNodeId
  | FoldGroupNodeId
  | ApprovalEvaluationNodeId
  | LaneScopedNodeId
  | SteerNodeId;

type ModelInteractionNodeId = `mi:${string}`;
/** A run or batch of calls, drawn as its own folded card on a drilled-in level. */
type FoldGroupNodeId = `group:${string}`;
type ModelInteractionReasoningNodeId = `mi-reasoning:${string}`;
type ToolRuntimeNodeId = `tool:${ToolId}`;

/* A joined message handler's own cards. The opener's keep the bare ids above, so a turn
   with one handler builds exactly the nodes it always has. */
type LaneScopedKind = "input" | "output" | "model" | "reasoning";
type LaneScopedNodeId = `${LaneScopedKind}:${MessageId}`;

/* One piece of steering, keyed by its steering_id: a handler that steers twice gets two. */
type SteerNodeId = `steer:${string}`;

/* An automatic approval evaluator judging one gated call. A node of its OWN, not a state
   of the tool's node: the evaluator is separate work, running somewhere else, and folding
   it into the tool card meant clicking it showed the tool's input and output — the one
   thing it is not about. Keyed by evaluation_id, so a chain of evaluators over a single
   gated call draws as a chain. */
type ApprovalEvaluationNodeId = `approval:${string}`;

type LocalNodeId = RuntimeNodeId;

type EdgeKind =
  | "main"
  | "reasoning"
  | "approval"
  | "output"
  | "steer";

interface NodeDimensions {
  width: number;
  height: number;
}

interface RuntimeLayout {
  positions: Map<RuntimeNodeId, { x: number; y: number }>;
  boundaryWidth: number;
  boundaryHeight: number;
  /** The height of the card grid alone, from its first row's top. */
  contentHeight: number;
}

/** Which of a lane's cards are its model and the thought card hung under it. */
interface ModelPair {
  model: RuntimeNodeId;
  reasoning: RuntimeNodeId;
}

const openerModelPair: ModelPair = { model: "model", reasoning: "reasoning" };

interface GraphBounds {
  minX: number;
  minY: number;
  width: number;
  height: number;
}

interface EmbeddedToolPlacement {
  graph: AgentGraph;
  x: number;
  y: number;
}

interface EmbeddedToolLayout {
  dimensions: NodeDimensions;
  placements: EmbeddedToolPlacement[];
}

const stateNodeWidth = 230;
const largeStateNodeWidth = 255;
const stateNodeHeight = 130;
const largeStateNodeHeight = 150;
/**
 * What a card measures once it carries a Result region, which AgentStateNode
 * holds at a fixed height on purpose. Reserved here rather than measured,
 * because these positions are computed from data and never from the DOM — a
 * card taller than its reservation overlaps the runtime boundary it sits in.
 *
 * One number for every kind of result, including scripts: the region is one
 * fixed height whatever it holds, which is what replaced the old special case
 * that reserved 210px for nodes whose detail happened to parse as a script.
 */
const resultNodeHeight = 231;
const toolResultNodeHeight = 156;
const runtimeColumnGap = 45;
const runtimeRowGap = 45;
const modelReasoningGap = 24;
const embeddedToolPadding = 18;
const embeddedToolHeaderHeight = 84;
const embeddedToolGap = 32;
const codeModePadding = 18;
/**
 * A Code Mode host draws its own head and its script above the host calls laid
 * out inside it, so the header has to reserve room for both.
 *
 * The script used to get whatever was left of a flat 126px, which was 26px — one
 * clipped line of Python behind a scrollbar, on the card whose whole point is the
 * script it ran. It gets a normal card's result body instead, and the node data
 * carries that number to the CSS so the two cannot drift apart.
 */
const codeModeHeadHeight = 100;
const codeModeScriptHeight = 132;
const codeModeHeaderHeight = codeModeHeadHeight + codeModeScriptHeight;
/* Gap between the card that owns a gated call and the approval satellites hanging under
   it: directly below, so the single edge between them reads as a drop rather than as
   another step in the left-to-right runtime flow. */
const approvalEvaluationGapY = 48;
/* Side by side when one card has several gated calls in flight — a Code Mode host can. */
const approvalEvaluationGapX = 32;

const codeModeColumns = 2;
const codeModeColumnGap = 32;
const codeModeRowGap = 26;
const layout = {
  input: { x: 0, y: 245 },
  runtime: { x: 300, y: 20 },
  gridStartX: 340,
  gridStartY: 140,
  columns: 3,
  runtimePaddingX: 40,
  outputGap: 30
};

/**
 * A message handler's lane inside the runtime box, outlined only while two or more handlers
 * share the turn.
 *
 * Every number here fits inside the space a single-handler runtime already leaves around its
 * cards: the label row and its gap take 31 of the 32px between the box's 88px header and the
 * first card row, and the outline's foot sits in the 40px under the last one. So the opener's
 * cards inside the box stay where they are when outlines appear.
 */
const laneBox = {
  insetX: 16,
  /** The label's row; AgentLaneNode's `.lane-head` is held at this height. */
  labelRow: 28,
  /** Between the label row and the lane's first cards: all the room left under the box's header band. */
  labelGap: 3,
  padBottom: 16,
  /** Under the label row of a lane with nothing in it, which shrinks to that row. */
  emptyPadBottom: 8,
  gap: 16
};

function runtimeRows(count: number): number {
  return Math.max(1, Math.ceil(count / layout.columns));
}

function runtimeColumns(count: number): number {
  return Math.max(1, Math.min(layout.columns, count));
}

function runtimeBoundaryWidth(count: number): number {
  const columns = runtimeColumns(count);
  return (
    layout.runtimePaddingX * 2 +
    columns * stateNodeWidth +
    (columns - 1) * runtimeColumnGap
  );
}

function runtimeBoundaryHeight(count: number): number {
  const rows = runtimeRows(count);
  return (
    layout.gridStartY -
    layout.runtime.y +
    rows * stateNodeHeight +
    (rows - 1) * runtimeRowGap +
    40
  );
}

/**
 * What `.workflow-head` occupies in AgentWorkflowNode, mirrored here for the same
 * reason embeddedToolHeaderHeight is: this file computes geometry from data and
 * never measures the DOM. Measured at 88px in a browser — its `min-height`, which
 * binds even in the variant that fills it most (title, subtitle and an ACCEPTS
 * row), and the 120px above the first card is this plus 32px of breathing room.
 *
 * It is also the whole height of a boundary with nothing inside it, because the
 * insets on either side of the card grid have no grid to sit around.
 */
const runtimeHeaderHeight = 88;
/** What `.workflow-reason` adds to that header: its 6px gap and two clamped lines of 11px at 1.35. */
const runtimeReasonHeight = 36;

function outputPosition(boundaryWidth: number): { x: number; y: number } {
  return {
    x: layout.runtime.x + boundaryWidth + layout.outputGap,
    y: layout.input.y
  };
}

function summarizeAgentInterface(
  agentInterface: AgentInterfaceFunction[] | undefined
): AgentInterfaceSummary[] {
  return (agentInterface ?? [])
    .map((item) => ({
      name: item.name.trim(),
      description: item.description.replace(/\s+/g, " ").trim()
    }))
    .filter((item) => item.name);
}

/** What a card is called aloud. A model card's peer tag is its interaction id, so it is part of the name. */
const nodeName = (data: AgentNodeData): string =>
  data.variant === "model" && data.subtitle ? `${data.title} · ${data.subtitle}` : data.title;

function node(
  id: string,
  position: { x: number; y: number },
  data: AgentNodeData,
  type = "agentState"
): Node<AgentNodeData> {
  return {
    id,
    type,
    position,
    data,
    /* The whole title, which the card may have to clip, and the state it is in. */
    ariaLabel: `${nodeName(data)}, ${data.state}`,
    draggable: false,
    selectable: type !== "agentWorkflow",
    zIndex: type === "agentWorkflow" ? 0 : 10
  };
}

/* xyflow's default bezier, colored by its kind (the variables live in
   AgentStateFlow), with no marker: where it meets a card is drawn by that
   card's port, and which way it runs by the left-to-right layout. A wrap onto
   the next row is xyflow's square smoothstep instead, so it drops straight
   into the port rather than sweeping in sideways. What state the edge is in is
   added by markEdgeCues. */
function edge(
  id: string,
  source: string,
  target: string,
  options: {
    sourceHandle?: string;
    targetHandle?: string;
    kind?: EdgeKind;
    wrap?: boolean;
    /** Where a wrap's bend sits between its ends, as xyflow's smoothstep takes it (0.5, midway). */
    stepPosition?: number;
  } = {}
): Edge {
  const kind = options.kind ?? "main";
  return {
    id,
    source,
    target,
    sourceHandle: options.sourceHandle ?? "source-right",
    targetHandle: options.targetHandle ?? "target-left",
    class: `edge-${kind}`,
    zIndex: 1,
    /* In `data`, not `pathOptions`: xyflow's Svelte edge wrapper never passes the latter on
       (see AgentStateFlow's WrapEdge). */
    ...(options.wrap
      ? {
          type: "smoothstep",
          data: { pathOptions: { borderRadius: 0, ...(options.stepPosition != null ? { stepPosition: options.stepPosition } : {}) } }
        }
      : {})
  };
}

type EdgeState = "delivered" | "flowing" | "waiting" | "unreached" | "failed";

/* Pattern says what kind of flow it is, color says whether it needs attention.
   No color keeps the edge's own kind color, on the stroke and the target port.
   An animated edge is still open, as the timeline's open spans are: it takes
   xyflow's `animated` class, which AgentStateFlow draws as the timeline's
   marching dash, and under reduced motion keeps that dash standing still. */
const edgeLooks: Record<EdgeState, { color?: string; pattern?: string; animated?: true }> = {
  delivered: {},
  flowing: { animated: true },
  waiting: { color: "var(--live)", animated: true },
  unreached: { color: "var(--text-4)", pattern: "stroke-dasharray: 1 4; stroke-linecap: round" },
  failed: { color: "var(--error)" }
};

/* Read through the card's own kindFromState and STATUS_TONES, so an edge can
   only say what the card it points at says: red into a red card, amber into an
   amber one, moving only into a card that is still working or waiting. */
function edgeStateOf(data: AgentNodeData): EdgeState {
  const tone = STATUS_TONES[kindFromState(data.state, data.statusTone ?? data.tone)];
  if (tone === "error") return "failed";
  if (tone === "live") return "waiting";
  if (/streaming|running|delegating/i.test(data.state)) return "flowing";
  return tone === "success" ? "delivered" : "unreached";
}

/* Each edge takes the state of the step it leads into. A step the run has
   already gone past counts as delivered whatever it now says: the model card
   reads "idle" again once a turn ends, and the edge into it was still used. */
function markEdgeCues(
  nodes: Node<AgentNodeData>[],
  edges: Edge[],
  reducedMotion: boolean
): Pick<AgentGraph, "nodes" | "edges"> {
  const hasRuntimeActivity = nodes.some(
    (item) => item.type !== "agentWorkflow" && item.id !== "input"
  );
  const states = new Map(
    nodes.map((item) => {
      if (item.type === "agentWorkflow") {
        const tone = STATUS_TONES[kindFromState(item.data.state, item.data.statusTone ?? item.data.tone)];
        if (tone === "error") return [item.id, "failed" as EdgeState];
        return [item.id, (item.data.state !== "idle" || hasRuntimeActivity ? "delivered" : "unreached") as EdgeState];
      }
      return [item.id, edgeStateOf(item.data)];
    })
  );
  /* Repeated until nothing changes, so a pass costs edges × chain length. */
  for (let changed = true; changed; ) {
    changed = false;
    for (const item of edges) {
      const next = states.get(item.target);
      if (states.get(item.source) === "unreached" && next && next !== "unreached") {
        states.set(item.source, "delivered");
        changed = true;
      }
    }
  }
  /* Each card's lit ports, by handle id: a target port in its incoming edge's
     color, a source port in its outgoing flow color. */
  const ports = new Map<string, Record<string, string>>();
  const light = (nodeId: string, handle: string | null | undefined, color: string) => {
    if (!handle) return;
    const lit = ports.get(nodeId) ?? {};
    lit[handle] = color;
    ports.set(nodeId, lit);
  };
  const marked = edges.map((item): Edge => {
    const state = states.get(item.target) ?? "delivered";
    const look = edgeLooks[state];
    const still = look.animated && reducedMotion;
    const color = look.color ?? `var(--${item.class})`;
    light(item.source, item.sourceHandle, `var(--${item.class})`);
    light(item.target, item.targetHandle, color);
    return {
      ...item,
      animated: Boolean(look.animated) && !reducedMotion,
      style:
        [look.color && `stroke: ${color}`, still ? "stroke-dasharray: 3 3" : look.pattern]
          .filter(Boolean)
          .join("; ") || undefined
    };
  });
  return {
    nodes: nodes.map((item) =>
      ports.has(item.id) || item.data.ports
        ? { ...item, data: { ...item.data, ports: ports.get(item.id) } }
        : item
    ),
    edges: marked
  };
}

function scopedId(workflowId: string, localId: string): string {
  return `${workflowId}::${localId}`;
}

const noHiddenNames: ReadonlySet<string> = new Set();

/**
 * One entry per kind and name, counts summed: models, then tools, each alphabetical. The filter
 * menu is for finding a name, as the console's other checklist filters are; the cards' legends
 * order by count, to show where the calls went.
 */
function mergeCallNames(names: readonly CallName[]): CallName[] {
  const byKey = new Map<string, CallName>();
  for (const entry of names) {
    const key = `${entry.kind}:${entry.name}`;
    const seen = byKey.get(key);
    byKey.set(key, seen ? { ...seen, count: seen.count + entry.count } : { ...entry });
  }
  return [...byKey.values()].sort((a, b) =>
    a.kind === b.kind ? a.name.localeCompare(b.name) : a.kind === "model" ? -1 : 1
  );
}
const foldLegendLineHeight = 26;
/* The most calls a one-run fold draws as a segment each. */
const foldPerCallMax = 32;
/* The run strip under the status line: its labeled bar, its margin and the gap above it. */
const foldStripHeight = 30;

/* Wrapped legend lines, by length rather than by measuring: no card observes its own size. */
function legendLines(legend: readonly FoldLegendEntry[]): number {
  /* Measured on the card: a chip is about 5.6px a character plus 27px of padding, border and gap,
     in a 229px row. A little over, so a card is never shorter than its legend. */
  const room = largeStateNodeWidth - 26;
  let lines = 1;
  let used = 0;
  for (const entry of legend) {
    const width = Math.min(room, Math.ceil((entry.name.length + String(entry.count).length) * 5.8 + 28));
    if (used > 0 && used + width > room) {
      lines += 1;
      used = 0;
    }
    used += width + 4;
  }
  return lines;
}

/**
 * What every folded card carries. One name titles the card; mixed names take the kind, and a
 * legend lists every name, each a toggle for the graph's name filter. Rows keep the order.
 */
function foldCard(
  id: RuntimeNodeId,
  calls: readonly FoldCall[],
  kind: string,
  options: AgentGraphOptions,
  merge = true,
  settled = false
): Pick<AgentNodeData, "title" | "legend" | "runs" | "nodeHeight" | "compact"> {
  const hidden = options.hiddenNames ?? noHiddenNames;
  const legend = foldLegend(calls, hidden);
  const runs = foldRuns(calls, hidden, { merge });
  return {
    title: legend.length === 1 ? legend[0]!.name : kind,
    legend,
    runs,
    compact: settled,
    /* The header, the status line and the body's padding; measured on the card. Short of the
       card, the ports drew below where the edges end: they sit at half the rendered height. */
    nodeHeight:
      73 +
      /* A chip line and the gap under it, plus the body's wider gap above the first line. */
      (!settled && legend.length > 1 ? legendLines(legend) * foldLegendLineHeight + 4 : 0) +
      (runRows(runs).length > 1 ? foldStripHeight : 0)
  };
}

type TopFoldId = "mi-summary" | "mi-parallel" | "tool-parallel" | "tool-finished";

function isTopFoldId(id: string): id is TopFoldId {
  return id === "mi-summary" || id === "mi-parallel" || id === "tool-parallel" || id === "tool-finished";
}

function foldVariant(id: TopFoldId): "model" | "tool" {
  return id.startsWith("mi-") ? "model" : "tool";
}

function foldKind(id: TopFoldId): string {
  return id === "tool-finished" ? "Finished tool calls" : id === "tool-parallel" ? "Tool calls" : "Model calls";
}

function isFoldGroupNodeId(id: string): id is FoldGroupNodeId {
  return id.startsWith("group:");
}

function toolRuntimeNodeId(toolId: ToolId): ToolRuntimeNodeId {
  return `tool:${toolId}`;
}

function approvalEvaluationNodeId(evaluationId: string): ApprovalEvaluationNodeId {
  return `approval:${evaluationId}`;
}

function isApprovalEvaluationNodeId(id: string): id is ApprovalEvaluationNodeId {
  return id.startsWith("approval:");
}

function isToolRuntimeNodeId(id: string): id is ToolRuntimeNodeId {
  return id.startsWith("tool:");
}

function laneScopedNodeId(kind: LaneScopedKind, messageId: MessageId): LaneScopedNodeId {
  return `${kind}:${messageId}`;
}

const laneScopedPattern = /^(input|output|model|reasoning):(.+)$/;

function parseLaneScopedNodeId(id: string): { kind: LaneScopedKind; messageId: MessageId } | null {
  const match = laneScopedPattern.exec(id);
  return match ? { kind: match[1] as LaneScopedKind, messageId: match[2]! } : null;
}

function steerNodeId(steeringId: string): SteerNodeId {
  return `steer:${steeringId}`;
}

function isSteerNodeId(id: string): id is SteerNodeId {
  return id.startsWith("steer:");
}

function modelInteractionNodeId(id: string): ModelInteractionNodeId {
  return `mi:${id}`;
}

function modelInteractionReasoningNodeId(id: string): ModelInteractionReasoningNodeId {
  return `mi-reasoning:${id}`;
}

function isModelInteractionNodeId(id: string): id is ModelInteractionNodeId {
  return id.startsWith("mi:");
}

function isModelInteractionReasoningNodeId(id: string): id is ModelInteractionReasoningNodeId {
  return id.startsWith("mi-reasoning:");
}

function modelPairFor(messageId: MessageId | null): ModelPair {
  return messageId == null
    ? openerModelPair
    : { model: laneScopedNodeId("model", messageId), reasoning: laneScopedNodeId("reasoning", messageId) };
}

function modelPairsFor(order: RuntimeNodeId[], messageId: MessageId | null): ModelPair[] {
  const pairs: ModelPair[] = [modelPairFor(messageId)];
  for (const id of order) {
    if (isModelInteractionNodeId(id)) {
      pairs.push({
        model: id,
        reasoning: modelInteractionReasoningNodeId(id.slice("mi:".length))
      });
    }
  }
  return pairs;
}

/* The opener's lane has no message id of its own in the fold (a frame without one still
   opens a turn), so its outline takes a fixed id. */
function laneNodeId(messageId: MessageId | null): string {
  return messageId == null ? "lane:opener" : `lane:${messageId}`;
}

function sameFailedRetry(a: ToolRuntime | undefined, b: ToolRuntime | undefined): boolean {
  return Boolean(
    a &&
      b &&
      a.name === b.name &&
      a.status === "failed" &&
      b.status === "failed" &&
      a.detail === b.detail
  );
}

/**
 * Consecutive identical failures (same tool name + same error) become one card
 * with a count. Successful / distinct tools stay in order — not a focus-view fold.
 * Calls of one flow group ran together, so they stack as a failed batch and never
 * mix with retries, which ran one after another.
 *
 * Restacked runtimes are written back to `tools` as copies: the ones in it may belong to a
 * fold that draws the same turn again.
 */
function collapseConsecutiveFailedRetries(
  order: RuntimeNodeId[],
  tools: Map<ToolId, ToolRuntime>
): Map<RuntimeNodeId, RuntimeNodeId> {
  const redirect = new Map<RuntimeNodeId, RuntimeNodeId>();
  const kept: RuntimeNodeId[] = [];
  for (const id of order) {
    const prev = kept.at(-1);
    const head = prev && isToolRuntimeNodeId(prev) ? tools.get(toolIdFromRuntimeNodeId(prev)) : undefined;
    const next = isToolRuntimeNodeId(id) ? tools.get(toolIdFromRuntimeNodeId(id)) : undefined;
    const together = head?.flowGroup != null && head.flowGroup === next?.flowGroup;
    if (head && next && sameFailedRetry(head, next) && (!head.stackedIds || head.stackedTogether === together)) {
      tools.set(head.id, {
        ...head,
        stackedIds: [...(head.stackedIds ?? [head.id]), next.id],
        stackedTogether: together,
        detail: next.detail,
        output: next.output
      });
      redirect.set(id, prev!);
      continue;
    }
    kept.push(id);
  }
  order.splice(0, order.length, ...kept);
  return redirect;
}

function toolIdFromRuntimeNodeId(id: ToolRuntimeNodeId): ToolId {
  return id.slice("tool:".length);
}

/**
 * Focus view: a tool that settled without failing leaves the canvas. The runtime's header
 * still counts it, and the timeline and logs still list it. A failure keeps its card: it is
 * what a reader looks for, as with the filter off. Accumulated view is this not running.
 *
 * `linger` holds back the ones that just finished, so a call leaves having been
 * seen to finish rather than blinking out mid-turn. See AgentGraphOptions.linger.
 *
 * Same contract as the retry fold above: `order` is spliced in place.
 *
 * In-flight is read off the set the flow-group bookkeeping already maintains
 * rather than tested for on `status`. A status predicate has to enumerate
 * `requested`, `running`, `awaiting` and `approved` correctly to avoid hiding a
 * card, and hiding the one sitting at a human approval gate is the worst thing
 * this fold could do.
 */
function dropSettledTools(
  order: RuntimeNodeId[],
  inFlight: Set<ToolId>,
  linger: ReadonlySet<ToolId>,
  tools: ReadonlyMap<ToolId, ToolRuntime>
): void {
  const kept = order.filter((id) => {
    if (!isToolRuntimeNodeId(id)) return true;
    const toolId = toolIdFromRuntimeNodeId(id);
    return inFlight.has(toolId) || linger.has(toolId) || tools.get(toolId)?.status === "failed";
  });
  order.splice(0, order.length, ...kept);
}

function codeModeScriptFromToolInput(input: unknown): string | null {
  if (typeof input !== "object" || input == null || Array.isArray(input)) return null;
  const script = (input as Record<string, unknown>).script;
  return typeof script === "string" && script.trim() ? script : null;
}

function numericData(
  data: AgentNodeData,
  key: string,
  fallback: number
): number {
  const value = data[key];
  return typeof value === "number" ? value : fallback;
}

function dimensionsForData(data: AgentNodeData): NodeDimensions {
  const fallbackWidth = data.size === "large" ? largeStateNodeWidth : stateNodeWidth;
  const fallbackHeight = data.size === "large" ? largeStateNodeHeight : stateNodeHeight;
  return {
    width: numericData(data, "nodeWidth", fallbackWidth),
    height: numericData(data, "nodeHeight", fallbackHeight)
  };
}

/**
 * Where each row of a grid starts: under the tallest box in the row above it,
 * not under a nominal one.
 */
function rowTops(heights: readonly number[], columns: number, gap: number): number[] {
  const tops: number[] = [];
  let y = 0;
  for (let start = 0; start < heights.length; start += columns) {
    tops.push(y);
    y += Math.max(...heights.slice(start, start + columns)) + gap;
  }
  return tops;
}

/**
 * Where each column of a grid starts: past the widest box in the columns to its
 * left, not past a nominal one. One width per column across every row, so the
 * columns stay aligned and a wrap edge still drops straight down.
 */
function columnLefts(widths: readonly number[], columns: number, gap: number): number[] {
  const columnWidths: number[] = [];
  widths.forEach((width, index) => {
    const col = index % columns;
    columnWidths[col] = Math.max(columnWidths[col] ?? 0, width);
  });
  const lefts: number[] = [];
  let x = 0;
  for (const width of columnWidths) {
    lefts.push(x);
    x += width + gap;
  }
  return lefts;
}

const maxAdaptiveCardWidth = 360;

/**
 * Width a non-container card needs so its title (or peer-id subtitle) and status
 * chip fit on one line without ellipsis. Clamped to keep extreme names from
 * blowing up the canvas.
 */
function preferredCardWidth(data: AgentNodeData): number {
  const base = dimensionsForData(data).width;
  if (data.size === "container" || typeof data.nodeWidth === "number") {
    return base;
  }
  const labelLen = Math.max(data.title.length, data.variant === "model" ? (data.subtitle?.length ?? 0) : 0);
  /* A folded card's header also holds its open button (AgentStateNode's head-button). */
  const headButtons = data.drillPath ? 1 : 0;
  const estimated = Math.ceil(labelLen * 8.2 + data.state.length * 7.2 + 78 + headButtons * 32);
  return Math.max(base, Math.min(maxAdaptiveCardWidth, estimated));
}

function runtimeLayoutFor(
  order: RuntimeNodeId[],
  dataById: Map<RuntimeNodeId, AgentNodeData>,
  pairs: ModelPair[] = [openerModelPair],
  tools?: ReadonlyMap<ToolId, ToolRuntime>,
  /* A drilled-in fold level reads in order, so it never takes the per-model swimlanes. */
  plainGrid = false,
  /* Cards an open approval evaluation hangs under: their row holds it, or the next row's cards
     sit on top of it. */
  satelliteOwners: ReadonlySet<RuntimeNodeId> = new Set()
): RuntimeLayout {
  const attachedByModel = new Map<RuntimeNodeId, RuntimeNodeId>();
  const attachedReasonings = new Set<RuntimeNodeId>();
  for (const pair of pairs) {
    if (order.includes(pair.model) && order.includes(pair.reasoning)) {
      attachedByModel.set(pair.model, pair.reasoning);
      attachedReasonings.add(pair.reasoning);
    }
  }

  /* Model-first rows: down is time, across is cause. Every model card (a call, a fold of calls,
     the opener's) starts a row, and what it caused follows to its right: its thought, the tools it
     asked for, the folded card of those tools. Column one is only ever a model, the column a
     reader scans for what the agent decided. A tool nobody asked for (the agent's own code) never
     reads as a model's step: it keeps a row of its own, in time order. */
  const modelNodes = order.filter((id) => isModelFlowNode(id) && !attachedReasonings.has(id));
  /* One model call reads fine as one compact row (input, model, its tools, output); rows only
     pay for themselves once there is an order to show: several model cards, a fold, or tools
     the agent's code ran beside a model. */
  const codeRunBesideModel = order.some((id) => {
    const tool = isToolRuntimeNodeId(id) ? tools?.get(id.slice("tool:".length)) : undefined;
    return tool != null && !tool.wasRequested && !tool.parentToolId;
  });
  const hasFold = order.some((id) => isTopFoldId(id) || isFoldGroupNodeId(id));
  if (!plainGrid && modelNodes.length > 0 && (modelNodes.length >= 2 || hasFold || codeRunBesideModel)) {
    const positions = new Map<RuntimeNodeId, { x: number; y: number }>();
    const dimsOf = (id: RuntimeNodeId): NodeDimensions => {
      const data = dataById.get(id);
      return data ? dimensionsForData(data) : { width: stateNodeWidth, height: stateNodeHeight };
    };
    const modelSet = new Set<RuntimeNodeId>(modelNodes);
    const toolOf = (id: RuntimeNodeId) => (isToolRuntimeNodeId(id) ? tools?.get(id.slice("tool:".length)) : undefined);
    const memberTools = (id: RuntimeNodeId) =>
      (dataById.get(id)?.runs ?? []).flatMap((run) => run.ids).map((memberId) => tools?.get(memberId));
    /* A folded model card stands for the calls it holds, so a tool one of them asked for is that
       card's. */
    const foldOfModel = new Map<string, RuntimeNodeId>();
    for (const fold of ["mi-summary", "mi-parallel"] as const) {
      if (!modelSet.has(fold)) continue;
      for (const run of dataById.get(fold)?.runs ?? []) for (const id of run.ids) foldOfModel.set(id, fold);
    }
    const requestedModel = (modelId: string | undefined): RuntimeNodeId | null => {
      if (!modelId) return null;
      const id = modelInteractionNodeId(modelId);
      return modelSet.has(id) ? id : foldOfModel.get(modelId) ?? null;
    };

    /* Who owns what: the model the stream names (model_interaction_id on tool_requested), or the
       fold holding it. Order decides only for the opener's model card, which carries no id: a
       turn without ids has that one model, so its requested calls are its own. Anything else the
       stream does not attribute keeps a row of its own rather than a guessed owner. */
    const owner = new Map<RuntimeNodeId, RuntimeNodeId>();
    for (const model of modelNodes) {
      const reasoningId = attachedByModel.get(model);
      if (reasoningId) owner.set(reasoningId, model);
    }
    for (const id of order) {
      const byId = requestedModel(toolOf(id)?.requestedByModelId);
      if (byId) owner.set(id, byId);
    }
    /* A folded card of tool calls: the open fold, or a finished run of its own. */
    const toolFolds = new Set(
      order.filter(
        (id) => id === "tool-parallel" || (isFoldGroupNodeId(id) && dataById.get(id)?.variant === "tool")
      )
    );
    for (const fold of toolFolds) {
      const members = memberTools(fold);
      const hits = new Map<RuntimeNodeId, number>();
      for (const member of members) {
        const byId = requestedModel(member?.requestedByModelId);
        if (byId) hits.set(byId, (hits.get(byId) ?? 0) + 1);
      }
      const best = [...hits].sort((a, b) => b[1] - a[1])[0]?.[0];
      if (best) owner.set(fold, best);
    }
    /* Asked for at all: a tool with tool_requested, or a fold whose every call had one. */
    const requested = (id: RuntimeNodeId): boolean => {
      if (toolFolds.has(id)) {
        return memberTools(id).every((member) => member?.wasRequested === true);
      }
      const tool = toolOf(id);
      return tool?.wasRequested === true && !tool.parentToolId;
    };
    let current: RuntimeNodeId | null = null;
    for (const id of order) {
      if (modelSet.has(id)) current = isModelInteractionNodeId(id) || isTopFoldId(id) ? null : id;
      else if (current && !owner.has(id) && requested(id)) owner.set(id, current);
    }

    /* Every model starts a row, so a long row wraps under itself across the full width: leaving
       column one empty below the model doubled the height of a model with many runs. */
    const wrapRows = (ids: RuntimeNodeId[]): RuntimeNodeId[][] => {
      const wrapped: RuntimeNodeId[][] = [];
      for (let i = 0; i < ids.length; i += layout.columns) wrapped.push(ids.slice(i, i + layout.columns));
      return wrapped;
    };

    const owned = new Map<RuntimeNodeId, RuntimeNodeId[]>();
    for (const id of order) {
      const model = owner.get(id);
      if (!model) continue;
      const list = owned.get(model);
      if (list) list.push(id);
      else owned.set(model, [id]);
    }
    const rows: RuntimeNodeId[][] = [];
    let loose: RuntimeNodeId[] = [];
    for (const id of order) {
      if (modelSet.has(id)) {
        rows.push(...wrapRows(loose));
        loose = [];
        rows.push(...wrapRows([id, ...(owned.get(id) ?? [])]));
      } else if (!owner.has(id)) {
        loose.push(id);
      }
    }
    rows.push(...wrapRows(loose));

    /* Align peer cards in each column to the widest non-container peer in that
       column so titles do not truncate while rows stay crisp and aligned. */
    const columnWidths: number[] = [];
    for (const row of rows) {
      row.forEach((id, col) => {
        const data = dataById.get(id);
        if (!data || data.size === "container") return;
        columnWidths[col] = Math.max(columnWidths[col] ?? 0, preferredCardWidth(data));
      });
    }
    for (const row of rows) {
      row.forEach((id, col) => {
        const data = dataById.get(id);
        const colWidth = columnWidths[col];
        if (data && data.size !== "container" && colWidth != null) data.nodeWidth = colWidth;
      });
    }

    let cursorY = layout.gridStartY;
    let contentWidth = stateNodeWidth;
    let contentHeight = stateNodeHeight;
    for (const row of rows) {
      let cursorX = layout.gridStartX;
      let rowHeight = 0;
      row.forEach((id) => {
        const dims = dimsOf(id);
        positions.set(id, { x: cursorX, y: cursorY });
        cursorX += dims.width + runtimeColumnGap;
        const satellite = satelliteOwners.has(id) ? approvalEvaluationGapY + stateNodeHeight : 0;
        rowHeight = Math.max(rowHeight, dims.height + satellite);
      });
      const rowWidth = Math.max(stateNodeWidth, cursorX - layout.gridStartX - runtimeColumnGap);
      contentWidth = Math.max(contentWidth, rowWidth);
      contentHeight = Math.max(contentHeight, cursorY - layout.gridStartY + rowHeight);
      cursorY += rowHeight + runtimeRowGap;
    }

    return {
      positions,
      boundaryWidth: layout.runtimePaddingX + contentWidth + layout.runtimePaddingX,
      boundaryHeight: layout.gridStartY - layout.runtime.y + contentHeight + 40,
      contentHeight
    };
  }

  const filteredOrder = attachedReasonings.size > 0
    ? order.filter((id) => !attachedReasonings.has(id))
    : order;
  /* Tools the code ran before any model call keep a row of their own, and the first model card
     starts the next one beside the steps it led to; wrapped in after them, it read as their peer.
     A null is an empty grid cell. */
  const firstModelSlot = filteredOrder.findIndex((id) => isModelFlowNode(id));
  const ledByCodeRunTools =
    firstModelSlot > 0 &&
    filteredOrder.slice(0, firstModelSlot).every((id) => {
      const tool = isToolRuntimeNodeId(id) ? tools?.get(id.slice("tool:".length)) : undefined;
      return tool != null && !tool.wasRequested && !tool.parentToolId;
    });
  const padCells = ledByCodeRunTools ? (layout.columns - (firstModelSlot % layout.columns)) % layout.columns : 0;
  const flowOrder: (RuntimeNodeId | null)[] = padCells
    ? [...filteredOrder.slice(0, firstModelSlot), ...Array<null>(padCells).fill(null), ...filteredOrder.slice(firstModelSlot)]
    : filteredOrder;
  const gridColWidths: number[] = [];
  for (let slot = 0; slot < flowOrder.length; slot += 1) {
    const id = flowOrder[slot];
    const data = id == null ? undefined : dataById.get(id);
    if (!data || data.size === "container") continue;
    const col = slot % layout.columns;
    gridColWidths[col] = Math.max(gridColWidths[col] ?? 0, preferredCardWidth(data));
  }
  for (let slot = 0; slot < flowOrder.length; slot += 1) {
    const id = flowOrder[slot];
    const data = id == null ? undefined : dataById.get(id);
    const col = slot % layout.columns;
    const colWidth = gridColWidths[col];
    if (data && data.size !== "container" && colWidth != null) {
      data.nodeWidth = colWidth;
    }
  }
  const positions = new Map<RuntimeNodeId, { x: number; y: number }>();
  const sizes = flowOrder.map((id) => {
    if (id == null) return { width: 0, height: 0 };
    const data = dataById.get(id);
    const dimensions = data
      ? dimensionsForData(data)
      : { width: stateNodeWidth, height: stateNodeHeight };
    const reasoningId = attachedByModel.get(id);
    if (!reasoningId) return dimensions;
    const reasoningData = dataById.get(reasoningId);
    const reasoningDimensions = reasoningData
      ? dimensionsForData(reasoningData)
      : dimensions;
    return {
      width: Math.max(dimensions.width, reasoningDimensions.width),
      height: dimensions.height + modelReasoningGap + reasoningDimensions.height
    };
  });
  const tops = rowTops(
    sizes.map((size) => size.height),
    layout.columns,
    runtimeRowGap
  );
  const lefts = columnLefts(
    sizes.map((size) => size.width),
    layout.columns,
    runtimeColumnGap
  );
  let contentWidth = stateNodeWidth;
  let contentHeight = stateNodeHeight;

  for (let slot = 0; slot < flowOrder.length; slot += 1) {
    const id = flowOrder[slot];
    if (id == null) continue;
    const dimensions = sizes[slot];
    const col = slot % layout.columns;
    const row = Math.floor(slot / layout.columns);
    const x = layout.gridStartX + lefts[col];
    const y = layout.gridStartY + tops[row];
    positions.set(id, { x, y });
    contentWidth = Math.max(contentWidth, x - layout.gridStartX + dimensions.width);
    contentHeight = Math.max(contentHeight, y - layout.gridStartY + dimensions.height);
  }
  for (const [modelId, reasoningId] of attachedByModel) {
    const modelPosition = positions.get(modelId);
    const modelData = dataById.get(modelId);
    if (modelPosition && modelData) {
      positions.set(reasoningId, {
        x: modelPosition.x,
        y: modelPosition.y + dimensionsForData(modelData).height + modelReasoningGap
      });
    }
  }

  return {
    positions,
    boundaryWidth: layout.runtimePaddingX + contentWidth + layout.runtimePaddingX,
    boundaryHeight: layout.gridStartY - layout.runtime.y + contentHeight + 40,
    contentHeight
  };
}

function nodeDimensions(item: Node<AgentNodeData>): NodeDimensions {
  return item.type === "agentWorkflow"
    ? {
        width: numericData(item.data, "boundaryWidth", runtimeBoundaryWidth(1)),
        height: numericData(item.data, "boundaryHeight", runtimeBoundaryHeight(1))
      }
    : dimensionsForData(item.data);
}

/* xyflow reads a handle's box from the DOM; these are the same boxes, from the
   handle rules in AgentStateNode and AgentWorkflowNode. A card's handles sit in
   its 1px border, pulled out by half of it; a boundary's sit on the node box,
   pulled out by 1px. */
function port(id: string, type: NodeHandle["type"], position: string, x: number, y: number): NodeHandle {
  return { id, type, position: position as Position, x, y, width: 0, height: 0 };
}

function handlesFor(
  type: string | undefined,
  { width, height }: NodeDimensions,
  data?: AgentNodeData
): NodeHandle[] {
  if (type === "agentLane") {
    const portY = data ? numericData(data, "portY", height / 2) : height / 2;
    return [
      port("target-left", "target", "left", -1, portY),
      port("source-right", "source", "right", width + 1, portY),
      port("target-bottom", "target", "bottom", width / 2 - 1, height + 1)
    ];
  }
  if (type === "agentWorkflow") {
    const portY = data ? numericData(data, "portY", height / 2) : height / 2;
    return [
      port("target-top", "target", "top", width / 2 - 1, -1),
      port("target-left", "target", "left", -1, portY),
      port("source-right", "source", "right", width + 1, portY),
      port("source-bottom", "source", "bottom", width / 2 - 1, height + 1)
    ];
  }
  const midX = width / 2 - 0.5;
  const midY = height / 2 - 0.5;
  return [
    port("target-left", "target", "left", 0.5, midY),
    port("target-top", "target", "top", midX, 0.5),
    port("target-bottom", "target", "bottom", midX, height - 0.5),
    port("source-right", "source", "right", width - 0.5, midY),
    port("source-top", "source", "top", midX, 0.5),
    port("source-bottom", "source", "bottom", midX, height - 0.5)
  ];
}

/**
 * Every node carries the size it was laid out at, and its ports.
 *
 * Without them xyflow hides each new node object until it has measured it in the
 * DOM, and draws no edge into it until it has found its handles there. Every
 * frame rebuilds every node, so that was every card, hidden and re-measured, on
 * every frame. The cards fill exactly this box (AgentStateNode, AgentWorkflowNode).
 */
function withKnownSizes(nodes: Node<AgentNodeData>[]): Node<AgentNodeData>[] {
  return nodes.map((item) => {
    const dimensions = nodeDimensions(item);
    return { ...item, ...dimensions, handles: handlesFor(item.type, dimensions, item.data) };
  });
}

function graphBounds(graph: AgentGraph): GraphBounds {
  if (graph.nodes.length === 0) {
    return { minX: 0, minY: 0, width: 0, height: 0 };
  }
  let minX = Number.POSITIVE_INFINITY;
  let minY = Number.POSITIVE_INFINITY;
  let maxX = Number.NEGATIVE_INFINITY;
  let maxY = Number.NEGATIVE_INFINITY;
  for (const item of graph.nodes) {
    const dimensions = nodeDimensions(item);
    minX = Math.min(minX, item.position.x);
    minY = Math.min(minY, item.position.y);
    maxX = Math.max(maxX, item.position.x + dimensions.width);
    maxY = Math.max(maxY, item.position.y + dimensions.height);
  }
  return {
    minX,
    minY,
    width: maxX - minX,
    height: maxY - minY
  };
}

interface EmbeddedToolGrid {
  columns: number;
  columnLefts: number[];
  columnWidths: number[];
  rowTops: number[];
  width: number;
  height: number;
}

function embeddedToolGrid(bounds: readonly GraphBounds[], columns: number): EmbeddedToolGrid {
  const columnWidths: number[] = [];
  const rowHeights: number[] = [];
  bounds.forEach((item, index) => {
    const column = index % columns;
    const row = Math.floor(index / columns);
    columnWidths[column] = Math.max(columnWidths[column] ?? 0, item.width);
    rowHeights[row] = Math.max(rowHeights[row] ?? 0, item.height);
  });
  const offsets = (sizes: number[]) => {
    let next = 0;
    return sizes.map((size) => {
      const at = next;
      next += size + embeddedToolGap;
      return at;
    });
  };
  const sum = (sizes: number[]) => sizes.reduce((total, size) => total + size, 0) + (sizes.length - 1) * embeddedToolGap;
  return {
    columns,
    columnLefts: offsets(columnWidths),
    columnWidths,
    rowTops: offsets(rowHeights),
    width: sum(columnWidths),
    height: sum(rowHeights)
  };
}

/**
 * Children in reading order on a grid, each column as wide as its widest child. The column
 * count is whichever lets a 16:10 frame show the grid largest, so two children still stack
 * and sixty make a block the canvas can fit rather than a column it cannot. Tried for every
 * count, which is quadratic in the number of children; a few hundred is still nothing.
 *
 * A child that drew nothing stretches its header across its column instead of truncating
 * its name in a narrow card beside wide siblings.
 */
function layoutEmbeddedToolGraphs(graphs: AgentGraph[]): EmbeddedToolLayout | null {
  if (graphs.length === 0) return null;
  const bounds = graphs.map(graphBounds);
  const fitScale = (grid: EmbeddedToolGrid) => Math.min(16 / grid.width, 10 / grid.height);
  let grid = embeddedToolGrid(bounds, 1);
  for (let columns = 2; columns <= graphs.length; columns += 1) {
    const candidate = embeddedToolGrid(bounds, columns);
    if (fitScale(candidate) > fitScale(grid)) grid = candidate;
  }
  const placements = graphs.map((graph, index): EmbeddedToolPlacement => {
    const column = index % grid.columns;
    const row = Math.floor(index / grid.columns);
    return {
      graph:
        graph.nodes.length === 1
          ? {
              ...graph,
              nodes: graph.nodes.map((item) => ({
                ...item,
                data: { ...item.data, boundaryWidth: grid.columnWidths[column] }
              }))
            }
          : graph,
      x: embeddedToolPadding + grid.columnLefts[column]! - bounds[index]!.minX,
      y: embeddedToolHeaderHeight + grid.rowTops[row]! - bounds[index]!.minY
    };
  });
  return {
    dimensions: {
      width: Math.max(stateNodeWidth, grid.width + embeddedToolPadding * 2),
      height: embeddedToolHeaderHeight + grid.height + embeddedToolPadding
    },
    placements
  };
}

function codeModeContainerDimensions(childCount: number): NodeDimensions {
  const count = Math.max(1, childCount);
  const columns = Math.min(codeModeColumns, count);
  const rows = Math.ceil(count / columns);
  return {
    width:
      codeModePadding * 2 +
      columns * stateNodeWidth +
      Math.max(0, columns - 1) * codeModeColumnGap,
    height:
      codeModeHeaderHeight +
      rows * toolResultNodeHeight +
      Math.max(0, rows - 1) * codeModeRowGap +
      codeModePadding
  };
}

function codeModeChildPosition(index: number): { x: number; y: number } {
  const column = index % codeModeColumns;
  const row = Math.floor(index / codeModeColumns);
  return {
    x: codeModePadding + column * (stateNodeWidth + codeModeColumnGap),
    y: codeModeHeaderHeight + row * (toolResultNodeHeight + codeModeRowGap)
  };
}

/**
 * One graph paints as a ladder: boundary 0, its own flow edges 1, its cards 10,
 * a Code Mode host's children 14. A graph embedded in a card climbs that ladder
 * whole, nodes and edges alike.
 *
 * The Subagent activity container is a card at 10 with an opaque fill, so the
 * embedded graph has to start above it: lifted by 11, its boundary lands at 11,
 * its edges at 12 and its cards at 21. Lifted by less, the boundary — and with
 * it the subagent's name and state — painted under the container, and a child
 * with no cards of its own showed as an empty box.
 */
const nestedZIndexBoost = 11;

function offsetGraph(
  graph: AgentGraph,
  xOffset: number,
  yOffset: number,
  zIndexBoost = 0
): AgentGraph {
  return {
    ...graph,
    nodes: graph.nodes.map((item) => ({
      ...item,
      position: {
        x: item.position.x + xOffset,
        y: item.position.y + yOffset
      },
      zIndex: (item.zIndex ?? 0) + zIndexBoost
    })),
    edges: graph.edges.map((item) => ({
      ...item,
      zIndex: (item.zIndex ?? 0) + zIndexBoost
    }))
  };
}

interface RuntimePositionIndex {
  ysByX: Map<number, number[]>;
  xsByY: Map<number, number[]>;
}

function buildRuntimePositionIndex(positions: ReadonlyMap<RuntimeNodeId, { x: number; y: number }>): RuntimePositionIndex {
  const ysByX = new Map<number, number[]>();
  const xsByY = new Map<number, number[]>();
  for (const pos of positions.values()) {
    let ys = ysByX.get(pos.x);
    if (!ys) {
      ys = [];
      ysByX.set(pos.x, ys);
    }
    ys.push(pos.y);

    let xs = xsByY.get(pos.y);
    if (!xs) {
      xs = [];
      xsByY.set(pos.y, xs);
    }
    xs.push(pos.x);
  }
  for (const ys of ysByX.values()) ys.sort((a, b) => a - b);
  for (const xs of xsByY.values()) xs.sort((a, b) => a - b);
  return { ysByX, xsByY };
}

function hasValueStrictlyBetween(sorted: readonly number[] | undefined, low: number, high: number): boolean {
  if (!sorted || sorted.length === 0 || low >= high) return false;
  let lo = 0;
  let hi = sorted.length;
  while (lo < hi) {
    const mid = (lo + hi) >>> 1;
    if (sorted[mid] <= low) lo = mid + 1;
    else hi = mid;
  }
  return lo < sorted.length && sorted[lo] < high;
}

function runtimeEdgeOptions(
  source: string,
  target: string,
  runtimeLayout: RuntimeLayout,
  positionIndex: RuntimePositionIndex,
  sourceHeight: number
): Parameters<typeof edge>[3] {
  const sourcePosition = runtimeLayout.positions.get(source as RuntimeNodeId);
  const targetPosition = runtimeLayout.positions.get(target as RuntimeNodeId);
  /* A subagent keeps its Output inside the runtime, so its last leg is built here rather
     than with the parent's external Output edges. It is the same leg, so the same kind. */
  const kind = target === "output" ? "output" : "main";
  if (!sourcePosition || !targetPosition) return { kind };

  if (sourcePosition.y !== targetPosition.y) {
    const blockedBelow = hasValueStrictlyBetween(
      positionIndex.ysByX.get(sourcePosition.x),
      sourcePosition.y,
      targetPosition.y
    );
    /* Midway, a drop past a row crossed between that row's cards, reading as a link to one of
       them. It turns in the middle of the gap above the target's row instead, which is midway for
       the next row. xyflow places the bend between the 20px stubs at each end, not the whole drop. */
    const drop = targetPosition.y - (sourcePosition.y + sourceHeight);
    const stub = 20;
    return {
      sourceHandle: blockedBelow ? "source-right" : "source-bottom",
      targetHandle: "target-top",
      kind,
      wrap: true,
      stepPosition:
        !blockedBelow && drop > runtimeRowGap ? (drop - runtimeRowGap / 2 - stub) / (drop - 2 * stub) : undefined
    };
  }

  const minX = Math.min(sourcePosition.x, targetPosition.x);
  const maxX = Math.max(sourcePosition.x, targetPosition.x);
  const blockedBetween = hasValueStrictlyBetween(
    positionIndex.xsByY.get(sourcePosition.y),
    minX,
    maxX
  );
  return blockedBetween
    ? { sourceHandle: "source-top", targetHandle: "target-top", kind, wrap: true }
    : { kind };
}

function isModelFlowNode(id: string): boolean {
  return (
    id === "model" ||
    id === "mi-summary" ||
    id === "mi-parallel" ||
    isModelInteractionNodeId(id) ||
    parseLaneScopedNodeId(id as LocalNodeId)?.kind === "model"
  );
}

function runtimeFlowSegments(
  order: RuntimeNodeId[],
  dataById: Map<RuntimeNodeId, AgentNodeData>
): Array<{ kind: "single"; ids: [RuntimeNodeId] } | { kind: "parallel"; ids: RuntimeNodeId[] }> {
  const segments: Array<
    { kind: "single"; ids: [RuntimeNodeId] } | { kind: "parallel"; ids: RuntimeNodeId[] }
  > = [];
  let index = 0;
  while (index < order.length) {
    const id = order[index];
    const groupKind = isToolRuntimeNodeId(id)
      ? "tool"
      : isModelInteractionNodeId(id)
        ? "model"
        : null;
    if (!groupKind) {
      segments.push({ kind: "single", ids: [id] });
      index += 1;
      continue;
    }

    const flowGroup = dataById.get(id)?.flowGroup;
    if (typeof flowGroup !== "number") {
      segments.push({ kind: "single", ids: [id] });
      index += 1;
      continue;
    }

    const ids: RuntimeNodeId[] = [id];
    index += 1;
    while (
      index < order.length &&
      (groupKind === "tool"
        ? isToolRuntimeNodeId(order[index])
        : isModelInteractionNodeId(order[index])) &&
      dataById.get(order[index])?.flowGroup === flowGroup
    ) {
      ids.push(order[index]);
      index += 1;
    }
    segments.push(ids.length > 1 ? { kind: "parallel", ids } : { kind: "single", ids: [id] });
  }
  return segments;
}

/**
 * `orderless` cards take only the model that asked for them, never a link by order, and the flow
 * passes over them: the open calls' fold, which sits beside the live model rather than where its
 * calls ran, and in focus a failure, whose neighbors in order were dropped around it.
 */
function addRuntimeFlowEdges(
  edges: Edge[],
  order: RuntimeNodeId[],
  dataById: Map<RuntimeNodeId, AgentNodeData>,
  runtimeLayout: RuntimeLayout,
  tools: ReadonlyMap<ToolId, ToolRuntime>,
  orderless: ReadonlySet<string>
): void {
  const orderSet = new Set<string>(order);
  const seenEdgeIds = new Set<string>();
  const positionIndex = buildRuntimePositionIndex(runtimeLayout.positions);
  const incoming = new Map<string, string[]>();
  const pushEdge = (source: string, target: string) => {
    const id = `flow-${source}-${target}`;
    if (seenEdgeIds.has(id)) return;
    seenEdgeIds.add(id);
    incoming.set(target, [...(incoming.get(target) ?? []), source]);
    const sourceData = dataById.get(source as RuntimeNodeId);
    const sourceHeight = sourceData ? dimensionsForData(sourceData).height : stateNodeHeight;
    edges.push(edge(id, source, target, runtimeEdgeOptions(source, target, runtimeLayout, positionIndex, sourceHeight)));
  };
  /* A tool hands its result back to the call that asked for it. While that call is still running,
     a model call started beside it was fed by what fed the asker, not by the tool. */
  const runningAsker = (source: string): string | undefined => {
    if (!isToolRuntimeNodeId(source)) return undefined;
    const modelId = tools.get(source.slice("tool:".length))?.requestedByModelId;
    const asker = modelId ? modelInteractionNodeId(modelId) : undefined;
    return asker && dataById.get(asker)?.state === "running" ? asker : undefined;
  };
  /* Calls that carry a model_interaction_id own a tool only when the stream says so: being next in
     order says nothing about who asked for it. The id-less opener's model card keeps the order. */
  const attributedModel = (id: string): boolean =>
    isModelInteractionNodeId(id) ||
    id === "mi-parallel" ||
    (isFoldGroupNodeId(id) && dataById.get(id as RuntimeNodeId)?.variant === "model");
  const toolFlowNode = (id: string): boolean =>
    isToolRuntimeNodeId(id) ||
    id === "tool-parallel" ||
    (isFoldGroupNodeId(id) && dataById.get(id as RuntimeNodeId)?.variant === "tool");
  /* The card that asked for a tool, as the swimlanes place it: the call's own card, or the fold
     holding it. A model call ends before its tools start, so a running tool's asker has often
     folded into the finished calls already. */
  const foldOfModel = new Map<string, string>();
  for (const fold of ["mi-summary", "mi-parallel"] as const) {
    if (!orderSet.has(fold)) continue;
    for (const run of dataById.get(fold)?.runs ?? []) for (const id of run.ids) foldOfModel.set(id, fold);
  }
  const askerOf = (modelId: string | undefined): string | undefined => {
    if (!modelId) return undefined;
    const id = modelInteractionNodeId(modelId);
    return orderSet.has(id) ? id : foldOfModel.get(modelId);
  };

  /* The finished calls' fold totals the turn so far, not a step in it: linked by order, it reads
     as feeding whatever runs next. The flow passes over it; it links only to what its calls asked for. */
  const linked = order.filter((id) => id !== "mi-summary");
  let sources: string[] = [];
  for (const segment of runtimeFlowSegments(linked, dataById)) {
    for (const target of segment.ids) {
      if (target === "tool-parallel" || isFoldGroupNodeId(target)) {
        const memberIds = dataById.get(target)?.runs?.flatMap((run) => run.ids) ?? [];
        let linked = false;
        for (const memberId of memberIds) {
          const asker = askerOf(tools.get(memberId)?.requestedByModelId);
          if (!asker) continue;
          pushEdge(asker, target);
          linked = true;
        }
        if (linked || orderless.has(target)) continue;
      }
      if (isToolRuntimeNodeId(target)) {
        const tool = tools.get(target.slice("tool:".length));
        const asker = askerOf(tool?.requestedByModelId);
        if (asker) {
          pushEdge(asker, target);
          continue;
        }
        if (orderless.has(target)) {
          for (const source of sources) if (tool?.wasRequested && isModelFlowNode(source) && !attributedModel(source)) pushEdge(source, target);
          continue;
        }
        if (tool && !tool.wasRequested) {
          for (const source of sources) {
            if (isModelFlowNode(source)) continue;
            pushEdge(source, target);
          }
          continue;
        }
      }
      for (const source of sources) {
        /* A model call is linked to the tools it asked for, never to ones the agent's code ran on
           its own: nothing on the stream says that tool fed this call. */
        if (isModelFlowNode(target) && isToolRuntimeNodeId(source) && !tools.get(source.slice("tool:".length))?.wasRequested) continue;
        if (toolFlowNode(target) && attributedModel(source)) continue;
        const toolFoldSource = isFoldGroupNodeId(source) && dataById.get(source as RuntimeNodeId)?.variant === "tool";
        if (isModelFlowNode(target) && toolFoldSource) continue;
        const asker = isModelFlowNode(target) ? runningAsker(source) : undefined;
        if (asker) {
          for (const askerSource of incoming.get(asker) ?? []) pushEdge(askerSource, target);
          continue;
        }
        pushEdge(source, target);
      }
    }
    const next = segment.ids.filter((id) => !orderless.has(id));
    if (next.length > 0) sources = next;
  }
}

function terminalRuntimeSources(
  order: RuntimeNodeId[],
  dataById: Map<RuntimeNodeId, AgentNodeData>
): RuntimeNodeId[] {
  const segments = runtimeFlowSegments(order, dataById);
  return segments.at(-1)?.ids ?? [];
}

/**
 * What a handler returned, as sent, for when its reply has no text to show: a steering handler
 * returns `{"text": ""}`, and that is still its result, not the absence of one.
 */
function returnedOutput(output: unknown): string | null {
  return output === undefined || output === null ? null : JSON.stringify(output, null, 2);
}

function textSection(
  label: string,
  text: string | undefined,
  kind: AgentNodeContext["kind"] = "text"
): AgentNodeContext | null {
  return typeof text === "string" && text.trim() ? { label, text, kind } : null;
}

/** Pretty-printed if it parses as JSON, kept verbatim if it does not. */
function maybeJsonSection(label: string, text: string | undefined): AgentNodeContext | null {
  if (typeof text !== "string" || !text.trim()) return null;
  try {
    return { label, text: JSON.stringify(JSON.parse(text), null, 2), kind: "json" };
  } catch {
    return { label, text, kind: "text" };
  }
}

const noLingeringTools: ReadonlySet<ToolId> = new Set();

/**
 * The tool this frame just settled, if it settled one.
 *
 * The same three cases that call markToolSettled inside the builder — a tool that
 * ended, one that failed, and an approval that was refused — and pointedly not a
 * granted approval, which tones the card "done" while the call has yet to run.
 *
 * Exported because the caller timing the linger has to answer exactly this
 * question, and two spellings of "has this finished" would drift apart. Hiding a
 * card that is still going, or holding one that is not, both start here.
 */
export function settledToolIdFromFrame(frame: AgentSseFrame): ToolId | null {
  if (!("type" in frame.data) || !("tool_id" in frame.data)) return null;
  if (frame.event === "tool_end" || frame.event === "tool_error") return frame.data.tool_id;
  if (frame.event === "tool_approval_resolved" && !frame.data.approved) {
    return frame.data.tool_id;
  }
  return null;
}

/**
 * Everything this frame puts on hold for a beat: the tool it settled, and each steer it
 * claimed (as its `steer:<steering_id>` node id). A claimed steer is drawn lit, with its edge
 * to the call that carried it, only while held; after the beat it dims and the edge goes, since
 * the model carries on from there and the claim has been shown.
 */
export function heldIdsFromFrame(frame: AgentSseFrame): string[] {
  if (frame.event === "steering_claimed") return frame.data.steering_ids.map(steerNodeId);
  const toolId = settledToolIdFromFrame(frame);
  return toolId == null ? [] : [toolId];
}

/**
 * How many steps of the cursor a finished tool stays drawn while a run is being
 * read back. One: the frame that finished it draws it done, and the next frame
 * dismisses it.
 *
 * One rather than a few, so the card answers for the event the reader is standing
 * on and nothing else. A tool held two steps is still on the canvas after the run
 * has moved on to the next thing, which puts a finished call next to a live one
 * and makes the reader work out which event they are looking at — the confusion
 * this whole fold exists to remove, reintroduced a step later.
 *
 * Since each settle is its own frame, this also means at most one card is held at
 * a time: what just finished, singular.
 *
 * At the live edge the beat is measured on the clock instead, because there the
 * run sets the pace and frames can arrive faster than they can be read.
 */
export const cursorHoldSteps = 1;

/**
 * The tool that settled, or the steers claimed, on the frame the cursor is parked on.
 *
 * The read-back half of the hold. Scrubbing rebuilds the graph from the frames up
 * to the cursor, so a tool that finished one step ago is simply absent from focus
 * view — which is the same card blinking out unacknowledged that the hold exists
 * to stop, and it is what a reader stepping through a finished run sees for every
 * call in it.
 *
 * Pure and derived from the cursor alone, so it needs no timer and a given cursor
 * always draws the same graph: stepping back and forward again lands on what it
 * landed on before.
 */
export function settledNearCursor(
  timeline: readonly { frame: AgentSseFrame }[],
  steps: number = cursorHoldSteps
): ReadonlySet<ToolId> {
  const held = new Set<ToolId>();
  for (let at = Math.max(0, timeline.length - steps); at < timeline.length; at += 1) {
    for (const id of heldIdsFromFrame(timeline[at].frame)) held.add(id);
  }
  return held;
}

function valueSection(label: string, value: unknown): AgentNodeContext | null {
  if (value == null) return null;
  return { label, text: JSON.stringify(value, null, 2), kind: "json" };
}

/**
 * A token count, or a muted placeholder while the interaction that adds to it streams. Usage is
 * only reported when the interaction ends, so until then the settled figure is the finished
 * interactions' total, and a bare 0 would read as "this reply cost nothing".
 */
function tokenMetric(label: string, settled: number, streaming: boolean, unreportedCalls = 0): Metric {
  if (!streaming) {
    return unreportedCalls > 0
      ? { label, value: tokenFigure(settled, unreportedCalls), note: UNREPORTED_TIP }
      : { label, value: formatTokens(settled) };
  }
  return {
    label,
    value: settled > 0 ? `${formatTokens(settled)} + streaming\u2026` : "streaming\u2026",
    tone: "pending",
    note: "Usage is reported when the model interaction ends"
  };
}

export function buildAgentGraph(
  frames: readonly AgentSseFrame[],
  options: AgentGraphOptions = {}
): AgentGraph {
  return agentGraphBuilder()(frames, options);
}

/**
 * One agent's graph, folded forward and kept between calls, the way stepTimelineBuilder
 * keeps the step timeline.
 *
 * Rebuilding it per commit was a pass over every frame the agent ever sent, which at
 * 100,000 frames cost most of a live append. While the last frame folded is still at
 * its index, only the new frames are folded in. A shorter input, or one that is not an
 * extension, folds on from the last checkpoint it still holds, or starts over if it holds
 * none; one folded with other placements or another interface starts over.
 * Drawing the graph reads only the turn in hand, so it runs on every call.
 */
export function agentGraphBuilder(): (
  frames: readonly AgentSseFrame[],
  options?: AgentGraphOptions
) => AgentGraph {
  const keep = agentFoldKeeper();
  return (frames, options = {}) => keep(frames, options).render(options);
}

/* How many frames apart the keeper saves the fold, and how many saves it keeps. A step back
   folds on from the last save at or before the cursor, so it reads at most this many frames
   rather than the whole run. Past the cap the spacing doubles and every other save goes. */
const CHECKPOINT_EVERY = 2000;
const MAX_CHECKPOINTS = 64;

function agentFoldKeeper(every = CHECKPOINT_EVERY): (
  frames: readonly AgentSseFrame[],
  options: AgentGraphOptions
) => AgentGraphFold {
  let fold: AgentGraphFold | undefined;
  let foldedWith: AgentGraphOptions = {};
  let seen = 0;
  let last: AgentSseFrame | undefined;
  /* checkpoints[k] puts the fold back at its first (k + 1) * stride frames, the last of which
     was `frame`; `empty` puts it back at none. Starting over by restoring `empty` rather than
     with a new fold keeps the later saves, so a jump to the start and back is cheap too. */
  let checkpoints: { frame: AgentSseFrame; restore: () => void }[] = [];
  let empty = () => {};
  let stride = every;

  function save(count: number, frame: AgentSseFrame, at: AgentGraphFold): void {
    const k = count / stride - 1;
    if (k > checkpoints.length || checkpoints[k]?.frame === frame) return;
    /* A save from another history, and every save after it, no longer describe these frames. */
    checkpoints.length = k;
    checkpoints.push({ frame, restore: at.checkpoint() });
    if (checkpoints.length > MAX_CHECKPOINTS) {
      checkpoints = checkpoints.filter((_, index) => index % 2 === 1);
      stride *= 2;
    }
  }

  return (frames, options) => {
    if (!fold || !sameFold(foldedWith, options)) {
      fold = agentGraphFold(options);
      foldedWith = options;
      seen = 0;
      checkpoints = [];
      empty = fold.checkpoint();
      stride = every;
    }
    const grows = frames.length >= seen && (seen === 0 || frames[seen - 1] === last);
    /* The last save these frames still hold. One they no longer hold, and those after it,
       came from frames they replaced. */
    const reach = Math.min(checkpoints.length, Math.floor(frames.length / stride));
    let held = reach;
    while (held > 0 && checkpoints[held - 1].frame !== frames[held * stride - 1]) held -= 1;
    if (held < reach) checkpoints.length = held;
    if (!grows || seen < held * stride) {
      (held > 0 ? checkpoints[held - 1].restore : empty)();
      seen = held * stride;
    }
    for (let index = seen; index < frames.length; index += 1) {
      fold.add(frames[index]);
      if ((index + 1) % stride === 0) save(index + 1, frames[index], fold);
    }
    seen = frames.length;
    last = frames[seen - 1];
    return fold;
  };
}

/* An empty interface and a missing one fold alike, and callers hand over a fresh `[]` each time. */
function sameFold(a: AgentGraphOptions, b: AgentGraphOptions): boolean {
  return (
    a.inputPlacement === b.inputPlacement &&
    a.outputPlacement === b.outputPlacement &&
    a.showSubagentDispatch === b.showSubagentDispatch &&
    (a.agentInterface === b.agentInterface ||
      (!a.agentInterface?.length && !b.agentInterface?.length))
  );
}

interface AgentGraphFold {
  add(frame: AgentSseFrame): void;
  summaryCounts(nestedSubagents: number): AgentNodeData["summaryCounts"];
  /** The subagent lifecycle frames folded so far, in order, whether or not this graph draws them. */
  readonly delegations: readonly AgentSseFrame[];
  usage(): CostSummary;
  /** Saves where the fold is; calling what it returns puts the fold back there, any number of times. */
  checkpoint(): () => void;
  /** Reads the fold without changing it, so it can draw the same frames any number of times. */
  render(options: AgentGraphOptions): AgentGraph;
}

/** Everything add() changes, but for the ledger, the schema tracker and the two logs,
    which checkpoint() keeps by other means. */
interface AgentFoldState {
  activeTurn: number | null;
  status: AgentGraph["status"];
  failed: boolean;
  currentUserMessage: string;
  queuedMessage: string;
  /* The envelope the rendered text came from — `{type, payload}` as the message was sent —
     so the inspector can show the raw message next to the readable one. */
  currentUserEnvelope: string;
  /** The opener's handler name and how it stands, for its lane's label. */
  currentHandler: string;
  handlerState: LaneState["handlerState"];
  inputState: string;
  currentModel: string;
  modelState: string;
  reasoningState: string;
  reasoningDetail: string;
  /* When the model call that is doing the thinking opened, and when the last thought
     fragment landed — the two ends of "Thought for 4s". Both are frame timestamps the
     stream already stamps; nothing new is measured here. */
  reasoningStartTs: number | null;
  reasoningEndTs: number | null;
  replyText: string;
  replyIsData: boolean;
  replyState: string;
  queued: number;
  queuedByTurn: Map<number, [message: string, envelope: string, handler: string]>;
  /* The turn's joined handlers in arrival order, keyed by message_id. Cleared at turn_started. */
  lanes: Map<MessageId, LaneState>;
  steers: Map<string, SteerRuntime>;
  /* The joined lane each runtime node was first marked in. A node absent here is the opener's. */
  nodeLane: Map<RuntimeNodeId, MessageId>;
  /* The lane of the frame being folded, so markRuntimeNode files a new node under it. */
  currentLaneId: MessageId | null;
  subagentState: string;
  subagentSubtitle: string;
  subagentDetail: string;
  tools: Map<ToolId, ToolRuntime>;
  modelInteractions: Map<string, ModelInteractionRuntime>;
  seenModelIds: Set<string>;
  anonymousModelCalls: number;
  seenToolIds: Set<string>;
  activeModelInteractionIds: Set<string>;
  modelInteractionFlowGroup: number;
  replyDeltasByInteraction: Map<string, string>;
  codeModeChildren: Map<ToolId, ToolId[]>;
  /* Keyed by evaluation_id, not tool_id: an agent may chain evaluators over one call. */
  evaluations: Map<string, EvaluationRuntime>;
  /* Gates that have been decided. An evaluation card is about a gate; once the gate is
     resolved the card has no subject left, and leaving it up next to a now-running tool
     reads as though approval were still outstanding. */
  resolvedApprovalToolIds: Set<ToolId>;
  /* Decided by REFUSAL specifically — the calls whose gate also ended the call. Tracked
     apart from the set above because the linger rule below may only ever apply to these;
     see the note there. */
  deniedApprovalToolIds: Set<ToolId>;
  /* Children are not in `runtimeNodeOrder` and so are not reached by the fold that
     drops settled tools. They get their own set, filled from the same call sites, so
     both halves of the graph answer "has this finished" the same way. */
  settledChildToolIds: Set<ToolId>;
  activeCodeModeToolIds: ToolId[];
  activeRuntimeToolIds: Set<ToolId>;
  runtimeToolFlowGroup: number;
  runtimeNodeOrder: RuntimeNodeId[];
  /* What the fold has put in runtimeNodeOrder: a turn of hundreds of tools made its
     `includes` the fold's hottest line. */
  runtimeNodes: Set<RuntimeNodeId>;
  inputSeen: boolean;
  outputSeen: boolean;
  latestNodeId: LocalNodeId | null;
  /**
   * The last frame that touched each node, so no node can be reduced to an
   * apology. Every node in this graph exists BECAUSE a frame put it there, and
   * that frame is a better answer than a sentence saying there is nothing to
   * read — it is the ground truth the rest of the card is derived from.
   */
  lastFrameByNode: Map<LocalNodeId, AgentSseFrame["data"]>;
  currentFrame: AgentSseFrame | null;
}

function initialState(): AgentFoldState {
  return {
    activeTurn: null,
    status: "idle",
    failed: false,
    currentUserMessage: "No message received",
    queuedMessage: "",
    currentUserEnvelope: "",
    currentHandler: "",
    handlerState: "joined",
    inputState: "waiting",
    currentModel: "model idle",
    modelState: "idle",
    reasoningState: "idle",
    reasoningDetail: "",
    reasoningStartTs: null,
    reasoningEndTs: null,
    replyText: "",
    replyIsData: false,
    replyState: "waiting",
    queued: 0,
    queuedByTurn: new Map<number, [message: string, envelope: string, handler: string]>(),
    lanes: new Map<MessageId, LaneState>(),
    steers: new Map<string, SteerRuntime>(),
    nodeLane: new Map<RuntimeNodeId, MessageId>(),
    currentLaneId: null,
    subagentState: "idle",
    subagentSubtitle: "",
    subagentDetail: "",
    tools: new Map<ToolId, ToolRuntime>(),
    modelInteractions: new Map<string, ModelInteractionRuntime>(),
    seenModelIds: new Set<string>(),
    anonymousModelCalls: 0,
    seenToolIds: new Set<string>(),
    activeModelInteractionIds: new Set<string>(),
    modelInteractionFlowGroup: 0,
    replyDeltasByInteraction: new Map<string, string>(),
    codeModeChildren: new Map<ToolId, ToolId[]>(),
    evaluations: new Map<string, EvaluationRuntime>(),
    resolvedApprovalToolIds: new Set<ToolId>(),
    deniedApprovalToolIds: new Set<ToolId>(),
    settledChildToolIds: new Set<ToolId>(),
    activeCodeModeToolIds: [],
    activeRuntimeToolIds: new Set<ToolId>(),
    runtimeToolFlowGroup: 0,
    runtimeNodeOrder: [],
    runtimeNodes: new Set<RuntimeNodeId>(),
    inputSeen: false,
    outputSeen: false,
    latestNodeId: null,
    lastFrameByNode: new Map<LocalNodeId, AgentSseFrame["data"]>(),
    currentFrame: null
  };
}

function agentGraphFold(foldOptions: AgentGraphOptions): AgentGraphFold {
  const inputPlacement = foldOptions.inputPlacement ?? "external";
  const showSubagentDispatch = foldOptions.showSubagentDispatch ?? true;
  const outputPlacement = foldOptions.outputPlacement ?? "external";
  const agentInterface = summarizeAgentInterface(foldOptions.agentInterface);
  let schemaOf = outputSchemaTracker();
  /* What schemaOf has been told, so a checkpoint can tell a fresh one the same: it only
     learns from these. Like `delegations`, only ever pushed to, so a checkpoint keeps the
     array and its length rather than a copy. */
  let accepted: AgentSseFrame[] = [];
  let ledger = costLedger();
  let delegations: AgentSseFrame[] = [];
  let s = initialState();

  function remember(id: LocalNodeId): void {
    if (s.currentFrame) s.lastFrameByNode.set(id, s.currentFrame.data);
  }

  function markInput(): void {
    s.inputSeen = true;
    if (inputPlacement === "runtime") {
      markRuntimeNode("input");
    } else {
      s.latestNodeId = "input";
      remember("input");
    }
  }

  function markRuntimeNode(id: RuntimeNodeId): void {
    if (!s.runtimeNodes.has(id)) {
      s.runtimeNodes.add(id);
      s.runtimeNodeOrder.push(id);
      if (s.currentLaneId != null) s.nodeLane.set(id, s.currentLaneId);
    }
    s.latestNodeId = id;
    remember(id);
  }

  /* A lane's Input and Output follow the graph's placement, as the opener's do: cards outside
     the runtime box for a top-level agent, cards in the lane for an embedded subagent. */
  function markLaneEnd(kind: "input" | "output", messageId: MessageId, placement: AgentGraphOptions["inputPlacement"]): void {
    const id = laneScopedNodeId(kind, messageId);
    if (placement === "runtime") {
      markRuntimeNode(id);
    } else {
      s.latestNodeId = id;
      remember(id);
    }
  }

  function joinLane(frame: Extract<AgentSseFrame, { event: "message_accepted" }>, messageId: MessageId): void {
    const message = renderUserMessage(frame.data.handler, frame.data.payload);
    s.lanes.set(messageId, {
      messageId,
      handler: frame.data.handler,
      message,
      envelope: JSON.stringify({ type: frame.data.handler, payload: frame.data.payload }),
      handlerState: "joined",
      currentModel: "model idle",
      modelState: "idle",
      reasoningState: "idle",
      reasoningDetail: "",
      replyText: "",
      replyIsData: false,
      replyState: "waiting",
      outputSeen: false
    });
    s.currentLaneId = messageId;
    markLaneEnd("input", messageId, inputPlacement);
  }

  function markLaneOutput(laneState: LaneState): void {
    laneState.outputSeen = true;
    markLaneEnd("output", laneState.messageId, outputPlacement);
  }

  /**
   * A joined handler's own lifecycle, model work and reply. Returns false for everything
   * else, which the shared code below folds and files under the lane through currentLaneId:
   * tools, approvals, callbacks and steering are drawn the same in any lane.
   */
  function addLaneFrame(laneState: LaneState, frame: AgentSseFrame, outputSchema: unknown): boolean {
    const pair = modelPairFor(laneState.messageId);
    const interactionId = modelInteractionIdOf(frame.data);
    switch (frame.event) {
      case "message_handler_start":
        laneState.handlerState = "running";
        return true;
      case "model_interaction_started":
        if (interactionId) {
          const mi = modelInteractionRuntime(interactionId, frame.data.model);
          mi.state = "running";
          mi.reasoningState = "waiting";
          mi.reasoningStartTs = frame.data.timestamp;
          markRuntimeNode(modelInteractionNodeId(interactionId));
        } else {
          markRuntimeNode(pair.model);
        }
        laneState.currentModel = frame.data.model ?? "unknown model";
        laneState.modelState = "running";
        laneState.reasoningState = "waiting";
        return true;
      case "model_interaction_ended":
        if (interactionId) {
          const mi = modelInteractionRuntime(interactionId, frame.data.model);
          mi.state = "finished";
          s.activeModelInteractionIds.delete(interactionId);
          if (mi.reasoningState === "running" || frame.data.usage?.thought_tokens) {
            mi.reasoningState = "captured";
          }
          if (frame.data.usage) {
            mi.inputTokens += frame.data.usage.input_tokens ?? 0;
            mi.outputTokens += frame.data.usage.output_tokens ?? 0;
          } else {
            mi.unreportedTokens = true;
          }
          markRuntimeNode(modelInteractionNodeId(interactionId));
        } else {
          markRuntimeNode(pair.model);
        }
        laneState.currentModel = frame.data.model ?? laneState.currentModel;
        laneState.modelState = "finished";
        if (laneState.reasoningState === "running" || frame.data.usage?.thought_tokens) {
          laneState.reasoningState = "captured";
        }
        return true;
      case "thought_summary":
        if (interactionId) {
          const mi = modelInteractionRuntime(interactionId);
          mi.reasoningDetail += thoughtDeltaText(frame.data.delta);
          mi.reasoningState = "running";
          mi.reasoningStartTs ??= frame.data.timestamp;
          mi.reasoningEndTs = frame.data.timestamp;
          markRuntimeNode(modelInteractionNodeId(interactionId));
          markRuntimeNode(modelInteractionReasoningNodeId(interactionId));
        } else {
          markRuntimeNode(pair.reasoning);
        }
        laneState.reasoningDetail += thoughtDeltaText(frame.data.delta);
        laneState.reasoningState = "running";
        return true;
      case "reply_delta":
        if (interactionId) {
          const mi = modelInteractionRuntime(interactionId);
          mi.replyText += frame.data.text;
          endThoughtOnReply(mi);
          markRuntimeNode(modelInteractionNodeId(interactionId));
        }
        markLaneOutput(laneState);
        laneState.replyText += frame.data.text;
        laneState.replyIsData = streamingIsData(laneState.replyText, outputSchema);
        laneState.replyState = "streaming";
        return true;
      case "text_annotation":
        markLaneOutput(laneState);
        laneState.replyState = "annotated";
        return true;
      case "message_handler_end": {
        laneState.handlerState = "replied";
        if (laneState.modelState === "running") laneState.modelState = "finished";
        const reply = handlerReply(frame.data, outputSchema);
        const returned = reply.text || laneState.replyText ? null : returnedOutput(frame.data.output);
        laneState.replyText = reply.text || laneState.replyText || (returned ?? "");
        laneState.replyIsData = reply.json !== undefined || returned != null;
        /* An Output card even for an empty reply (every steering handler returns one): the
           handler is done the moment it returns, and a lane with no Output reads as still
           running. Its steer cards are the one part that settles later. */
        markLaneOutput(laneState);
        laneState.replyState = "available";
        return true;
      }
      case "message_handler_error":
        laneState.handlerState = "error";
        markLaneOutput(laneState);
        laneState.replyText = frame.data.message;
        laneState.replyState = "error";
        return true;
      default:
        return false;
    }
  }

  function markOutput(): void {
    s.outputSeen = true;
    if (outputPlacement === "runtime") {
      markRuntimeNode("output");
    } else {
      s.latestNodeId = "output";
      remember("output");
    }
  }

  function markTool(toolId: ToolId, parentToolId?: ToolId): ToolRuntimeNodeId {
    const nodeId = toolRuntimeNodeId(toolId);
    if (parentToolId) {
      const childIds = s.codeModeChildren.get(parentToolId) ?? [];
      if (!childIds.includes(toolId)) {
        s.codeModeChildren.set(parentToolId, [...childIds, toolId]);
      }
      s.latestNodeId = nodeId;
      remember(nodeId);
      return nodeId;
    }
    markRuntimeNode(nodeId);
    return nodeId;
  }

  function flowGroupForTool(toolId: ToolId, parentToolId?: ToolId): number | undefined {
    if (parentToolId) return undefined;
    const existing = s.tools.get(toolId)?.flowGroup;
    if (typeof existing === "number") return existing;
    if (s.activeRuntimeToolIds.size === 0) s.runtimeToolFlowGroup += 1;
    s.activeRuntimeToolIds.add(toolId);
    return s.runtimeToolFlowGroup;
  }

  /* Called from tool_end, tool_error and a denied approval — and pointedly not from a
     granted one, which tones the card "done" while the call has yet to run. */
  function markToolSettled(toolId: ToolId, parentToolId?: ToolId): void {
    if (parentToolId) s.settledChildToolIds.add(toolId);
    else s.activeRuntimeToolIds.delete(toolId);
  }

  function toolRuntime(toolId: ToolId, name: string, parentToolId?: ToolId): ToolRuntime {
    const existing = s.tools.get(toolId);
    if (existing) {
      if (parentToolId && !existing.parentToolId) existing.parentToolId = parentToolId;
      if (!parentToolId && typeof existing.flowGroup !== "number") {
        existing.flowGroup = flowGroupForTool(toolId, parentToolId);
      }
      return existing;
    }
    return {
      id: toolId,
      name,
      status: "requested",
      tone: "tool",
      statusTone: "queue",
      parentToolId,
      flowGroup: flowGroupForTool(toolId, parentToolId)
    };
  }

  function childToolParent(toolId: ToolId, isCodeModeTool: boolean): ToolId | undefined {
    if (isCodeModeTool) return undefined;
    // A call keeps the place its first frame gave it: one the model asked for alongside a
    // host starts while the host runs, but is not one of its script's calls.
    const existing = s.tools.get(toolId);
    if (existing) return existing.parentToolId;
    /* Only a script running in the same message handler's lane: a joined handler's call made
       while the opener's script runs is the joined handler's own, not one of that script's. */
    for (let index = s.activeCodeModeToolIds.length - 1; index >= 0; index -= 1) {
      const hostId = s.activeCodeModeToolIds[index]!;
      if ((s.nodeLane.get(toolRuntimeNodeId(hostId)) ?? null) === s.currentLaneId) return hostId;
    }
    return undefined;
  }

  function markCodeModeStarted(toolId: ToolId): void {
    if (!s.activeCodeModeToolIds.includes(toolId)) s.activeCodeModeToolIds.push(toolId);
  }

  function markCodeModeFinished(toolId: ToolId): void {
    const index = s.activeCodeModeToolIds.lastIndexOf(toolId);
    if (index !== -1) s.activeCodeModeToolIds.splice(index, 1);
  }

  function modelInteractionRuntime(id: string, model?: string | null): ModelInteractionRuntime {
    const existing = s.modelInteractions.get(id);
    if (existing) {
      if (model) existing.model = model;
      return existing;
    }
    /* Calls ran together when each started before any of them finished. Joining while any call is
       still running chained a pipeline that keeps two going into one group of hundreds. */
    const groupClosed = [...s.modelInteractions.values()].some(
      (other) => other.flowGroup === s.modelInteractionFlowGroup && other.state !== "running"
    );
    if (s.activeModelInteractionIds.size === 0 || groupClosed) s.modelInteractionFlowGroup += 1;
    s.activeModelInteractionIds.add(id);
    const created: ModelInteractionRuntime = {
      id,
      model: model ?? "unknown model",
      state: "running",
      reasoningState: "waiting",
      reasoningDetail: "",
      reasoningStartTs: null,
      reasoningEndTs: null,
      replyText: "",
      inputTokens: 0,
      outputTokens: 0,
      unreportedTokens: false,
      flowGroup: s.modelInteractionFlowGroup
    };
    s.modelInteractions.set(id, created);
    return created;
  }

  function resetTurnTools(): void {
    s.tools.clear();
    s.modelInteractions.clear();
    s.activeModelInteractionIds.clear();
    s.modelInteractionFlowGroup = 0;
    s.replyDeltasByInteraction.clear();
    s.evaluations.clear();
    s.resolvedApprovalToolIds.clear();
    s.deniedApprovalToolIds.clear();
    s.codeModeChildren.clear();
    s.settledChildToolIds.clear();
    s.activeCodeModeToolIds.splice(0, s.activeCodeModeToolIds.length);
    s.activeRuntimeToolIds.clear();
    s.runtimeToolFlowGroup = 0;
    for (let index = s.runtimeNodeOrder.length - 1; index >= 0; index -= 1) {
      const id = s.runtimeNodeOrder[index];
      if (
        isToolRuntimeNodeId(id) ||
        isModelInteractionNodeId(id) ||
        isModelInteractionReasoningNodeId(id) ||
        isSteerNodeId(id) ||
        s.nodeLane.has(id)
      ) {
        s.runtimeNodes.delete(s.runtimeNodeOrder[index]);
        s.runtimeNodeOrder.splice(index, 1);
      }
    }
    /* No earlier turn's call is drawn again, and one that sends another frame is remembered
       afresh; kept, these were a hundred thousand entries every checkpoint had to copy. */
    for (const id of s.lastFrameByNode.keys()) {
      if (
        isToolRuntimeNodeId(id) ||
        isModelInteractionNodeId(id) ||
        isModelInteractionReasoningNodeId(id) ||
        isApprovalEvaluationNodeId(id) ||
        isSteerNodeId(id) ||
        parseLaneScopedNodeId(id)
      ) {
        s.lastFrameByNode.delete(id);
      }
    }
    s.lanes.clear();
    s.steers.clear();
    s.nodeLane.clear();
  }

  function add(frame: AgentSseFrame): void {
    ledger.add(frame);
    if (!("type" in frame.data)) return;
    s.currentFrame = frame;
    if (frame.event === "model_interaction_started") {
      const miId = modelInteractionIdOf(frame.data);
      if (miId) s.seenModelIds.add(miId);
      else s.anonymousModelCalls += 1;
    } else if (frame.event === "tool_start" && typeof frame.data.tool_id === "string") {
      s.seenToolIds.add(frame.data.tool_id);
    }
    if (frame.event === "message_accepted") accepted.push(frame);
    const outputSchema = schemaOf(frame, foldOptions.agentInterface);
    /* Every event is attributed by its envelope's message_id. One that belongs to a handler
       which joined this turn is that handler's, and never touches the opener's input, reply or
       status; anything else, including frames with no message_id, is the opener's. */
    const messageId = frame.data.message_id ?? null;
    const joinedLane = messageId != null ? s.lanes.get(messageId) : undefined;
    s.currentLaneId = joinedLane ? joinedLane.messageId : null;
    if (frame.event === "message_accepted" && frame.data.disposition === "joined" && messageId != null) {
      joinLane(frame, messageId);
      return;
    }
    if (joinedLane && addLaneFrame(joinedLane, frame, outputSchema)) return;
    if (frame.event === "message_accepted") {
      // The one event carrying what was sent, whatever it did to the turn. Only a QUEUED one
      // shows in the queue depth; an "opened" message is about to be the turn.
      markInput();
      s.currentUserMessage = renderUserMessage(frame.data.handler, frame.data.payload);
      s.currentUserEnvelope = JSON.stringify({
        type: frame.data.handler,
        payload: frame.data.payload
      });
      s.currentHandler = frame.data.handler;
      if (frame.data.disposition === "queued") {
        s.queued += 1;
        s.queuedMessage = s.currentUserMessage;
        s.queuedByTurn.set(frame.data.turn_number, [
          s.currentUserMessage,
          s.currentUserEnvelope,
          frame.data.handler
        ]);
        s.inputState = `${s.queued} queued`;
      } else {
        // The card now shows this message, and turn_started is at least a frame away (the
        // frame a turn jump lands on), so the label can't wait for it.
        s.inputState = `turn ${frame.data.turn_number}`;
      }
    }
    if (frame.event === "turn_started") {
      markInput();
      s.activeTurn = frame.data.turn_number;
      s.status = "running";
      s.failed = false;
      s.inputState = `turn ${frame.data.turn_number}`;
      // Later queued messages overwrote the card's text; the turn starting now is about its own.
      const opening = s.queuedByTurn.get(frame.data.turn_number);
      if (opening) [s.currentUserMessage, s.currentUserEnvelope, s.currentHandler] = opening;
      s.queuedByTurn.delete(frame.data.turn_number);
      s.handlerState = "running";
      s.modelState = "waiting";
      s.reasoningState = "waiting";
      s.reasoningDetail = "";
      s.reasoningStartTs = null;
      s.reasoningEndTs = null;
      s.replyText = "";
      s.replyIsData = false;
      s.replyState = "waiting";
      resetTurnTools();
      /* The last turn's reply was just cleared above; its card would sit empty ahead of
         this turn's tools until a reply frame puts it back after them. */
      if (s.runtimeNodes.delete("output")) s.runtimeNodeOrder.splice(s.runtimeNodeOrder.indexOf("output"), 1);
      if (s.queued > 0) s.queued -= 1;
    } else if (frame.event === "model_interaction_started") {
      const interactionId = modelInteractionIdOf(frame.data);
      if (interactionId) {
        const mi = modelInteractionRuntime(interactionId, frame.data.model);
        mi.state = "running";
        mi.reasoningState = "waiting";
        mi.reasoningStartTs = frame.data.timestamp;
        markRuntimeNode(modelInteractionNodeId(interactionId));
      } else {
        markRuntimeNode("model");
      }
      s.currentModel = frame.data.model ?? "unknown model";
      s.modelState = "running";
      s.reasoningState = "waiting";
      s.reasoningStartTs = frame.data.timestamp;
    } else if (frame.event === "model_interaction_ended") {
      const interactionId = modelInteractionIdOf(frame.data);
      if (interactionId) {
        const mi = modelInteractionRuntime(interactionId, frame.data.model);
        mi.state = "finished";
        s.activeModelInteractionIds.delete(interactionId);
        if (mi.reasoningState === "running" || frame.data.usage?.thought_tokens) {
          mi.reasoningState = "captured";
        }
        if (frame.data.usage) {
          mi.inputTokens += frame.data.usage.input_tokens ?? 0;
          mi.outputTokens += frame.data.usage.output_tokens ?? 0;
        } else {
          mi.unreportedTokens = true;
        }
        markRuntimeNode(modelInteractionNodeId(interactionId));
      } else {
        markRuntimeNode("model");
      }
      s.currentModel = frame.data.model ?? s.currentModel;
      s.modelState = s.activeModelInteractionIds.size > 0 ? "running" : "finished";
      if (s.reasoningState === "running" || frame.data.usage?.thought_tokens) {
        s.reasoningState = "captured";
      }
    } else if (frame.event === "thought_summary") {
      const interactionId = modelInteractionIdOf(frame.data);
      const chunk = thoughtDeltaText(frame.data.delta);
      if (interactionId) {
        const mi = modelInteractionRuntime(interactionId);
        mi.reasoningDetail += chunk;
        mi.reasoningState = "running";
        mi.reasoningStartTs ??= frame.data.timestamp;
        mi.reasoningEndTs = frame.data.timestamp;
        markRuntimeNode(modelInteractionNodeId(interactionId));
        markRuntimeNode(modelInteractionReasoningNodeId(interactionId));
      } else {
        markRuntimeNode("reasoning");
      }
      /* Accumulated, not assigned: every producer streams thought text in fragments, so
         the last frame holds the last few words rather than the thought. Assigning is
         what made a Gemini card look right — its mock summary arrives whole — while a
         real one showed its own tail. */
      s.reasoningDetail += chunk;
      s.reasoningState = "running";
      s.reasoningStartTs ??= frame.data.timestamp;
      s.reasoningEndTs = frame.data.timestamp;
    } else if (frame.event === "reply_delta") {
      const interactionId = modelInteractionIdOf(frame.data);
      if (interactionId) {
        const mi = modelInteractionRuntime(interactionId);
        mi.replyText += frame.data.text;
        endThoughtOnReply(mi);
        markRuntimeNode(modelInteractionNodeId(interactionId));
      }
      markOutput();
      const deltaKey = interactionId ?? "";
      s.replyDeltasByInteraction.set(
        deltaKey,
        (s.replyDeltasByInteraction.get(deltaKey) ?? "") + frame.data.text
      );
      s.replyText = [...s.replyDeltasByInteraction.values()].join("\n\n");
      s.replyIsData = streamingIsData(s.replyText, outputSchema);
      s.replyState = "streaming";
    } else if (frame.event === "text_annotation") {
      markOutput();
      s.replyState = "annotated";
    } else if (frame.event === "message_handler_start") {
      s.handlerState = "running";
    } else if (frame.event === "message_handler_end") {
      markOutput();
      s.status = "replied";
      s.handlerState = "replied";
      const reply = handlerReply(frame.data, outputSchema);
      const returned = reply.text || s.replyText ? null : returnedOutput(frame.data.output);
      s.replyText = reply.text || s.replyText || (returned ?? "");
      s.replyIsData = reply.json !== undefined || returned != null;
      /* "reply available" was wider than the chip, the same way "awaiting
         approval" was. The noun is carried by the card, which is titled with its handler. */
      s.replyState = "available";
    } else if (frame.event === "message_handler_error") {
      markOutput();
      s.status = "error";
      s.handlerState = "error";
      s.failed = true;
      s.replyText = frame.data.message;
      s.replyState = "error";
    } else if (frame.event === "steering_enqueued") {
      /* Filed under the lane of the handler that steered, through currentLaneId. */
      markRuntimeNode(steerNodeId(frame.data.steering_id));
      s.steers.set(frame.data.steering_id, {
        id: frame.data.steering_id,
        text: frame.data.text,
        status: "queued",
        toolId: null,
        claimLane: null
      });
    } else if (frame.event === "steering_claimed" || frame.event === "steering_dropped") {
      /* Named by id, so a claim settles exactly the steering it took, whichever lane that is in. */
      for (const steeringId of frame.data.steering_ids) {
        const steer = s.steers.get(steeringId);
        if (!steer) continue;
        steer.status = frame.event === "steering_claimed" ? "claimed" : "dropped";
        steer.toolId = frame.event === "steering_claimed" ? frame.data.tool_id : null;
        steer.claimLane = s.currentLaneId;
        remember(steerNodeId(steeringId));
      }
    } else if (frame.event === "turn_end") {
      s.activeTurn = frame.data.turn_number;
      s.status = "idle";
      s.modelState = "idle";
      s.activeModelInteractionIds.clear();
      for (const mi of s.modelInteractions.values()) {
        if (mi.state === "running") mi.state = "idle";
        mi.reasoningState = mi.reasoningDetail || mi.reasoningState === "captured" ? "captured" : "idle";
      }
      /* A run that thought without summarizing has already been marked captured by the
         model_interaction_ended above, and downgrading it here would drop the note the
         card shows in place of the summary it never got. */
      s.reasoningState = s.reasoningDetail || s.reasoningState === "captured" ? "captured" : "idle";
      s.latestNodeId = null;
    } else if (
      frame.event === "tool_requested" ||
      frame.event === "tool_start" ||
      frame.event === "tool_progress_delta" ||
      frame.event === "tool_end" ||
      frame.event === "tool_error"
    ) {
      const script =
        "tool_input" in frame.data
          ? codeModeScriptFromToolInput(frame.data.tool_input)
          : null;
      const isCodeModeTool = script != null || Boolean(s.tools.get(frame.data.tool_id)?.isCodeMode);
      const parentToolId = childToolParent(frame.data.tool_id, isCodeModeTool);
      markTool(frame.data.tool_id, parentToolId);
      const runtime = toolRuntime(frame.data.tool_id, frame.data.tool_name, parentToolId);
      runtime.name = frame.data.tool_name;
      runtime.parentToolId = parentToolId ?? runtime.parentToolId;
      if (script) {
        runtime.isCodeMode = true;
        runtime.script = script;
      }
      if ("tool_input" in frame.data) {
        // tool_requested carries null when the model streamed arguments the backend could not
        // parse. Stringifying that puts the literal text "null" on the node, which reads as a
        // value the model sent rather than as one we lost.
        runtime.detail =
          frame.data.tool_input === null
            ? UNKNOWN_TOOL_INPUT
            : JSON.stringify(frame.data.tool_input, null, 2);
        runtime.input = runtime.detail;
      }
      if (frame.event === "tool_requested") {
        runtime.wasRequested = true;
        const requestedBy = modelInteractionIdOf(frame.data);
        if (requestedBy) runtime.requestedByModelId = requestedBy;
        runtime.status = "requested";
        runtime.tone = "tool";
        runtime.statusTone = "queue";
      } else if (frame.event === "tool_start") {
        runtime.status = "running";
        runtime.tone = "tool";
        runtime.statusTone = "tool";
        if (runtime.isCodeMode) markCodeModeStarted(frame.data.tool_id);
      } else if (frame.event === "tool_progress_delta") {
        runtime.status = "running";
        runtime.tone = "tool";
        runtime.statusTone = "tool";
        runtime.detail = frame.data.progress_delta;
        runtime.output = frame.data.progress_delta;
      } else if (frame.event === "tool_end") {
        runtime.status = "done";
        runtime.tone = "done";
        runtime.statusTone = "done";
        runtime.detail = toolOutputText(frame.data.tool_output);
        runtime.output = runtime.detail;
        if (runtime.isCodeMode) markCodeModeFinished(frame.data.tool_id);
        markToolSettled(frame.data.tool_id, parentToolId);
      } else if (frame.event === "tool_error") {
        runtime.status = "failed";
        runtime.tone = "error";
        runtime.statusTone = "error";
        runtime.detail = frame.data.message;
        runtime.output = frame.data.message;
        if (runtime.isCodeMode) markCodeModeFinished(frame.data.tool_id);
        markToolSettled(frame.data.tool_id, parentToolId);
      }
      s.tools.set(frame.data.tool_id, runtime);
    } else if (
      frame.event === "auto_approval_evaluation_started" ||
      frame.event === "auto_approval_evaluation_ended" ||
      frame.event === "auto_approval_evaluation_superseded" ||
      frame.event === "auto_approval_evaluation_error"
    ) {
      /* Kept OUT of the tool's runtime on purpose. The evaluator is separate work running
         somewhere else; it gets its own node, wired to the gated call by one edge. */
      const evaluation: EvaluationRuntime = s.evaluations.get(frame.data.evaluation_id) ?? {
        id: frame.data.evaluation_id,
        toolId: frame.data.tool_id,
        toolName: frame.data.tool_name,
        evaluator: frame.data.evaluator,
        status: "evaluating",
        tone: "approval"
      };
      if (frame.event === "auto_approval_evaluation_ended") {
        const verdict = frame.data.verdict;
        evaluation.verdict = verdict;
        evaluation.status =
          verdict === "approve" ? "approved" : verdict === "deny" ? "denied" : "escalated";
        /* An escalate is not a failure — the evaluator correctly declined to decide — so
           it stays approval-toned, like the gate it hands back to. */
        evaluation.tone =
          verdict === "approve" ? "done" : verdict === "deny" ? "error" : "approval";
        evaluation.statusTone = evaluation.tone;
        evaluation.detail = frame.data.reason ?? undefined;
        evaluation.reasoning =
          Object.keys(frame.data.details).length > 0
            ? JSON.stringify(frame.data.details, null, 2)
            : undefined;
      } else if (frame.event === "auto_approval_evaluation_superseded") {
        /* Cancelled, because a human (or a policy cascade) settled the gate first. Drawn
           as a distinct outcome rather than as a failure: nothing went wrong, the answer
           simply arrived from elsewhere. */
        evaluation.status = "cancelled";
        evaluation.verdict = frame.data.verdict ?? undefined;
        evaluation.tone = "neutral";
        evaluation.statusTone = "neutral";
        evaluation.detail = frame.data.verdict
          ? `cancelled — had reached "${frame.data.verdict}"`
          : "cancelled — the gate was decided first";
      } else if (frame.event === "auto_approval_evaluation_error") {
        evaluation.status = "failed";
        evaluation.tone = "error";
        evaluation.statusTone = "error";
        evaluation.detail = frame.data.message;
      }
      s.evaluations.set(frame.data.evaluation_id, evaluation);
      /* Not markRuntimeNode: a satellite is positioned off its tool rather than taking a
         slot in the runtime grid. It is still the latest node, and still remembers the
         frame that put it there. */
      s.latestNodeId = approvalEvaluationNodeId(frame.data.evaluation_id);
      remember(s.latestNodeId);
    } else if (
      frame.event === "tool_approval_requested" ||
      frame.event === "tool_approval_resolved"
    ) {
      const script =
        "tool_input" in frame.data
          ? codeModeScriptFromToolInput(frame.data.tool_input)
          : null;
      const isCodeModeTool = script != null || Boolean(s.tools.get(frame.data.tool_id)?.isCodeMode);
      const parentToolId = childToolParent(frame.data.tool_id, isCodeModeTool);
      markTool(frame.data.tool_id, parentToolId);
      const runtime = toolRuntime(frame.data.tool_id, frame.data.tool_name, parentToolId);
      runtime.name = frame.data.tool_name;
      runtime.parentToolId = parentToolId ?? runtime.parentToolId;
      if (script) {
        runtime.isCodeMode = true;
        runtime.script = script;
      }
      if (frame.event === "tool_approval_requested") {
        /* Chip uppercases this on a 230px card; "awaiting approval" overflowed
           the header the same way "requested by model" did. */
        runtime.status = "awaiting";
        runtime.tone = "approval";
        runtime.statusTone = "approval";
        runtime.detail = JSON.stringify(frame.data.tool_input, null, 2);
        runtime.input = runtime.detail;
      } else {
        runtime.status = frame.data.approved ? "approved" : "denied";
        runtime.tone = frame.data.approved ? "done" : "error";
        runtime.statusTone = frame.data.approved ? "done" : "error";
        runtime.detail = frame.data.reason ?? runtime.detail;
        s.resolvedApprovalToolIds.add(frame.data.tool_id);
        if (!frame.data.approved) {
          s.deniedApprovalToolIds.add(frame.data.tool_id);
          markToolSettled(frame.data.tool_id, parentToolId);
        }
      }
      s.tools.set(frame.data.tool_id, runtime);
    } else if (frame.event === "callback_requested" || frame.event === "callback_resolved") {
      /* Between tool_start and tool_end: the call is parked on a client, usually a person
         answering a question, so it waits the way an approval does until it is answered. */
      const parentToolId = childToolParent(frame.data.tool_id, false);
      markTool(frame.data.tool_id, parentToolId);
      const runtime = toolRuntime(frame.data.tool_id, frame.data.tool_name, parentToolId);
      if (frame.event === "callback_requested") {
        runtime.status = "awaiting";
        runtime.tone = "approval";
        runtime.statusTone = "approval";
        runtime.detail = JSON.stringify(frame.data.tool_input, null, 2);
        runtime.input = runtime.detail;
      } else {
        runtime.status = "running";
        runtime.tone = "tool";
        runtime.statusTone = "tool";
      }
      s.tools.set(frame.data.tool_id, runtime);
    } else if (
      frame.event === "subagent_started" ||
      frame.event === "subagent_message_sent" ||
      frame.event === "subagent_reply_received" ||
      frame.event === "subagent_stopped" ||
      frame.event === "subagent_stream_unavailable"
    ) {
      delegations.push(frame);
      if (!showSubagentDispatch) return;
      markRuntimeNode("subagent");
      s.subagentSubtitle =
        "agent_key" in frame.data
          ? `${frame.data.agent_key} · ${frame.data.subagent_id}`
          : frame.data.subagent_id;
      s.subagentDetail = frame.data.workflow_id;
      if (frame.event === "subagent_started") {
        s.subagentState = "started";
      } else if (frame.event === "subagent_message_sent") {
        s.subagentState = `${frame.data.handler} → turn ${frame.data.subagent_turn}`;
      } else if (frame.event === "subagent_reply_received") {
        s.subagentState = `reply ${frame.data.outcome}`;
      } else if (frame.event === "subagent_stream_unavailable") {
        /* Short enough for the chip to render whole; see replyState above. */
        s.subagentState = "unavailable";
      } else {
        s.subagentState = "stopped";
      }
    }
  }

  function copied(from: AgentFoldState): AgentFoldState {
    return {
      ...from,
      queuedByTurn: new Map(from.queuedByTurn),
      lanes: new Map([...from.lanes].map(([id, lane]) => [id, { ...lane }])),
      steers: new Map([...from.steers].map(([id, steer]) => [id, { ...steer }])),
      nodeLane: new Map(from.nodeLane),
      tools: new Map([...from.tools].map(([id, tool]) => [id, { ...tool }])),
      modelInteractions: new Map(
        [...from.modelInteractions].map(([id, mi]) => [id, { ...mi }])
      ),
      seenModelIds: new Set(from.seenModelIds),
      anonymousModelCalls: from.anonymousModelCalls,
      seenToolIds: new Set(from.seenToolIds),
      activeModelInteractionIds: new Set(from.activeModelInteractionIds),
      replyDeltasByInteraction: new Map(from.replyDeltasByInteraction),
      codeModeChildren: new Map(from.codeModeChildren),
      evaluations: new Map([...from.evaluations].map(([id, evaluation]) => [id, { ...evaluation }])),
      resolvedApprovalToolIds: new Set(from.resolvedApprovalToolIds),
      deniedApprovalToolIds: new Set(from.deniedApprovalToolIds),
      settledChildToolIds: new Set(from.settledChildToolIds),
      activeCodeModeToolIds: [...from.activeCodeModeToolIds],
      activeRuntimeToolIds: new Set(from.activeRuntimeToolIds),
      runtimeNodeOrder: [...from.runtimeNodeOrder],
      runtimeNodes: new Set(from.runtimeNodes),
      lastFrameByNode: new Map(from.lastFrameByNode)
    };
  }

  function checkpoint(): () => void {
    const saved = copied(s);
    const usage = ledger.summary();
    const [delegationLog, delegationCount] = [delegations, delegations.length];
    const [acceptedLog, acceptedCount] = [accepted, accepted.length];
    return () => {
      s = copied(saved);
      ledger = costLedger(usage);
      /* New arrays, so the ones this and later checkpoints hold are never written below
         the lengths they kept. */
      delegations = delegationLog.slice(0, delegationCount);
      accepted = acceptedLog.slice(0, acceptedCount);
      schemaOf = outputSchemaTracker();
      for (const frame of accepted) schemaOf(frame, foldOptions.agentInterface);
    };
  }

  return {
    add,
    summaryCounts(nestedSubagents: number): AgentNodeData["summaryCounts"] {
      const models = s.seenModelIds.size + s.anonymousModelCalls;
      const tools = s.seenToolIds.size;
      return models > 0 || tools > 0 || nestedSubagents > 0
        ? { models, tools, subagents: nestedSubagents }
        : undefined;
    },
    get delegations() {
      return delegations;
    },
    usage: () => ledger.summary(),
    checkpoint,
    render
  };

  function render(options: AgentGraphOptions): AgentGraph {
    const lingeringTools = options.linger ?? noLingeringTools;
    /* Copies, because the folds below splice the order and restack retried calls, and the
       next frame folds on from what the turn really holds. */
    const order = [...s.runtimeNodeOrder];
    const shownTools = new Map(s.tools);
    let activeNodeId = s.latestNodeId;

    /* The one list of a host's visible children: both the container's size and the
       child nodes themselves read it, so a settled child cannot leave a hole the box
       is still sized around. */
    function codeModeHostChildIds(toolId: ToolId): ToolId[] {
      return (s.codeModeChildren.get(toolId) ?? []).filter(
        (childId) =>
          shownTools.has(childId) &&
          !(options.focus && s.settledChildToolIds.has(childId) && !lingeringTools.has(childId))
      );
    }

    const retryRedirect = collapseConsecutiveFailedRetries(order, shownTools);
    if (activeNodeId && retryRedirect.has(activeNodeId)) {
      activeNodeId = retryRedirect.get(activeNodeId)!;
    }

    /* Thought summaries for model_interaction_id calls render inline as a
       collapsible drawer on the Model interaction card itself rather than
       spawning separate Thought summary cards across the swimlane. */
    for (const mi of s.modelInteractions.values()) {
      const miNodeId = modelInteractionNodeId(mi.id);
      const reasoningId = modelInteractionReasoningNodeId(mi.id);
      if (order.includes(miNodeId)) {
        const at = order.indexOf(reasoningId);
        if (at >= 0) order.splice(at, 1);
      }
    }

    /* Read before the focus fold, which can drop the reasoning node: the summary
       below keys "drew a card and said nothing" off the card having existed, and
       asking `order` after the splice answers about the wrong thing. */
    const reasoningSeen = order.includes("reasoning");
    let finishedToolIds: ToolId[] = [];
    /* Runs and batches drawn as folded cards of their own: a drilled-in level's, or the
       finished runs the canvas shows with the filter off. */
    const foldGroups = new Map<
      FoldGroupNodeId,
      { calls: FoldCall[]; variant: "model" | "tool"; title: string; subtitle?: string; path: string[]; level: "run" | "batch" }
    >();
    if (options.focus) {
      dropSettledTools(order, s.activeRuntimeToolIds, lingeringTools, shownTools);
      /* A finished thought trace is a completed event too, and the transcript
         holds it either way. While fragments are still arriving it stays. */
      if (s.reasoningState !== "running") {
        const at = order.indexOf("reasoning");
        if (at >= 0) order.splice(at, 1);
      }
      for (const laneState of s.lanes.values()) {
        if (laneState.reasoningState === "running") continue;
        const at = order.indexOf(modelPairFor(laneState.messageId).reasoning);
        if (at >= 0) order.splice(at, 1);
      }
      for (const mi of s.modelInteractions.values()) {
        if (mi.reasoningState === "running") continue;
        const at = order.indexOf(modelInteractionReasoningNodeId(mi.id));
        if (at >= 0) order.splice(at, 1);
      }
    } else {
      /* Filter off draws every finished call, but as its runs: one card for a call on its own,
         one folded card for calls of one tool back to back, each where its first call ran. A
         card a call drew 41 times over made the canvas 22,000px tall and every parallel batch
         an all-to-all knot of edges; each call is still a drill away. A Code Mode script keeps
         its own card, since its calls draw inside it, and so does a failure: it is what a reader
         looks for, and an identical retry already stacks onto it. */
      const settled = order.filter((id): id is ToolRuntimeNodeId => {
        if (!isToolRuntimeNodeId(id)) return false;
        const toolId = toolIdFromRuntimeNodeId(id);
        const tool = shownTools.get(toolId);
        return (
          tool != null &&
          !tool.isCodeMode &&
          !tool.parentToolId &&
          tool.status !== "failed" &&
          !s.activeRuntimeToolIds.has(toolId) &&
          !lingeringTools.has(toolId)
        );
      });
      finishedToolIds = settled.map(toolIdFromRuntimeNodeId);
      const calls = finishedToolIds.flatMap((toolId) => {
        const tool = shownTools.get(toolId)!;
        return [{ id: tool.id, name: tool.name, batch: tool.flowGroup, state: tool.status }];
      });
      const firstOf = new Map<RuntimeNodeId, RuntimeNodeId>();
      for (const item of foldLevelItems("fold", calls, noHiddenNames, { open: false })) {
        if (item.kind === "call") {
          firstOf.set(toolRuntimeNodeId(item.call.id), toolRuntimeNodeId(item.call.id));
          continue;
        }
        const path = ["tool-finished", ...item.steps];
        const groupId: FoldGroupNodeId = `group:${path.join("/")}`;
        foldGroups.set(groupId, { calls: item.calls, variant: "tool", title: item.title, subtitle: item.subtitle, path, level: item.level });
        firstOf.set(toolRuntimeNodeId(item.calls[0]!.id), groupId);
      }
      const settledSet = new Set<RuntimeNodeId>(settled);
      const runs = order.flatMap((id) => (settledSet.has(id) ? (firstOf.has(id) ? [firstOf.get(id)!] : []) : [id]));
      order.splice(0, order.length, ...runs);
    }
    /* Finished model calls fold into one card, filter or not. Bare running peers (no thought, no
       requested tool still on the canvas) fold into one expandable card too — like Subagent
       activity — so a mid-turn fan-out of empty cards stays readable. Calls that are thinking or
       driving tools keep their own swimlane cards. The filter is about tool calls, and says so. */
    const finishedModelIds = order.filter(
      (id): id is ModelInteractionNodeId =>
        isModelInteractionNodeId(id) && s.modelInteractions.get(id.slice("mi:".length))?.state !== "running"
    );
    const runningModelIds = order.filter(
      (id): id is ModelInteractionNodeId =>
        isModelInteractionNodeId(id) && s.modelInteractions.get(id.slice("mi:".length))?.state === "running"
    );
    const anyRunningModel = runningModelIds.length > 0;
    if (finishedModelIds.length >= 2 || (finishedModelIds.length >= 1 && anyRunningModel)) {
      const firstAt = order.indexOf(finishedModelIds[0]!);
      const dropSet = new Set<RuntimeNodeId>(finishedModelIds);
      const kept = order.filter((id) => !dropSet.has(id));
      order.splice(0, order.length, ...kept);
      order.splice(Math.min(firstAt, order.length), 0, "mi-summary");
    }
    const drivingIds = new Set([...shownTools.values()].map((tool) => tool.requestedByModelId));
    const bareRunning = runningModelIds.filter((id) => {
      const mi = s.modelInteractions.get(id.slice("mi:".length));
      return mi != null && mi.reasoningState !== "running" && mi.reasoningState !== "captured" && !drivingIds.has(mi.id);
    });
    if (bareRunning.length >= 2) {
      const firstAt = order.indexOf(bareRunning[0]!);
      const dropSet = new Set<RuntimeNodeId>(bareRunning);
      const kept = order.filter((id) => !dropSet.has(id));
      order.splice(0, order.length, ...kept);
      order.splice(Math.min(firstAt, order.length), 0, "mi-parallel");
    }
    /* Open parallel tools (requested/running, not at an approval gate) fold into one expandable
       card like mi-parallel / Subagent activity — a fan-out of waiting get_file_contents cards
       is the same visual noise bare model peers were. Awaiting-approval tools stay on their own. */
    const parallelOpenTools = order.filter((id): id is ToolRuntimeNodeId => {
      if (!isToolRuntimeNodeId(id)) return false;
      const tool = shownTools.get(toolIdFromRuntimeNodeId(id));
      return (
        tool != null &&
        !tool.parentToolId &&
        (tool.status === "requested" || tool.status === "running")
      );
    });
    /* Only where the model calls folded too: elsewhere a wide fan of unfinished tools keeps a card
       each (focusFold pins why), and calls from separate messages never share a card. */
    const modelsFolded = order.includes("mi-summary") || order.includes("mi-parallel");
    if (modelsFolded && parallelOpenTools.length >= 2) {
      const dropSet = new Set<RuntimeNodeId>(parallelOpenTools);
      const firstAt = order.indexOf(parallelOpenTools[0]!);
      const kept = order.filter((id) => !dropSet.has(id));
      order.splice(0, order.length, ...kept);
      /* Sit beside the live model when there is one, so the wrapping grid / swimlane does not
         park thinking under a tool pile the way filter-off skill-sync did. */
      const anchor =
        runningModelIds.find((id) => order.includes(id)) ??
        (order.includes("mi-parallel") ? ("mi-parallel" as RuntimeNodeId) : null) ??
        (order.includes("mi-summary") ? ("mi-summary" as RuntimeNodeId) : null);
      const at =
        anchor != null ? order.indexOf(anchor) + 1 : Math.min(firstAt, order.length);
      order.splice(at, 0, "tool-parallel");
      if (activeNodeId && dropSet.has(activeNodeId)) activeNodeId = "tool-parallel";
    }
    /* The reader's name filter: a hidden model's or tool's own cards leave, edges and all. Folded
       cards keep the calls as marked rows instead, so the order around them still reads. */
    const hiddenNames = options.hiddenNames ?? noHiddenNames;
    if (hiddenNames.size > 0) {
      const kept = order.filter((id) => {
        if (isModelInteractionNodeId(id)) {
          const mi = s.modelInteractions.get(id.slice("mi:".length));
          return mi == null || !hiddenNames.has(mi.model);
        }
        if (isToolRuntimeNodeId(id)) {
          const tool = shownTools.get(toolIdFromRuntimeNodeId(id));
          return tool == null || tool.parentToolId != null || !hiddenNames.has(tool.name);
        }
        return true;
      });
      order.splice(0, order.length, ...kept);
    }

    /* The calls a top-level folded card holds, in the order they started. */
    function foldCallsFor(id: TopFoldId): FoldCall[] {
      if (id === "mi-summary" || id === "mi-parallel") {
        const bare = new Set<string>(bareRunning);
        return [...s.modelInteractions.values()]
          .filter((mi) => (id === "mi-parallel" ? bare.has(modelInteractionNodeId(mi.id)) : mi.state !== "running"))
          .map((mi) => ({
            id: mi.id,
            name: mi.model,
            batch: mi.flowGroup,
            state: mi.reasoningState === "running" ? "streaming" : mi.state,
            inputTokens: mi.inputTokens,
            outputTokens: mi.outputTokens,
            unreported: mi.unreportedTokens
          }));
      }
      const tools =
        id === "tool-finished"
          ? finishedToolIds.flatMap((toolId) =>
              (shownTools.get(toolId)?.stackedIds ?? [toolId]).flatMap((stackedId) => shownTools.get(stackedId) ?? [])
            )
          : [...shownTools.values()].filter(
              (tool) => !tool.parentToolId && (tool.status === "requested" || tool.status === "running")
            );
      return tools.map((tool) => ({ id: tool.id, name: tool.name, batch: tool.flowGroup, state: tool.status }));
    }

    /* A drilled-in fold path, like a drilled-in subagent: the runtime draws that level's runs,
       batches or calls in order and nothing else. A path that no longer resolves (its card has
       not arrived at this point of a replay) leaves the agent drawn whole. */
    const foldScope = ((): { trail: FoldTrailCrumb[] } | null => {
      const [foldId, ...steps] = options.foldPath ?? [];
      const present = order.includes(foldId as RuntimeNodeId) || (foldId === "tool-finished" && finishedToolIds.length > 0);
      if (foldId == null || !isTopFoldId(foldId) || !present) return null;
      const calls = foldCallsFor(foldId);
      const resolved = resolveFoldSteps(calls, steps);
      if (!resolved) return null;
      const variant = foldVariant(foldId);
      const legend = foldLegend(calls);
      const trail: FoldTrailCrumb[] = [
        { label: legend.length === 1 ? legend[0]!.name : foldKind(foldId), path: [foldId] },
        ...resolved.trail.map((crumb) => ({ label: crumb.label, path: [foldId, ...crumb.steps] }))
      ];
      const items = foldLevelItems(resolved.level, resolved.calls, options.hiddenNames ?? noHiddenNames);
      const scoped: RuntimeNodeId[] = items.map((item) => {
        if (item.kind === "call") {
          return variant === "model" ? modelInteractionNodeId(item.call.id) : toolRuntimeNodeId(item.call.id);
        }
        const path = [foldId, ...steps, ...item.steps];
        const groupId: FoldGroupNodeId = `group:${path.join("/")}`;
        foldGroups.set(groupId, { calls: item.calls, variant, title: item.title, subtitle: item.subtitle, path, level: item.level });
        return groupId;
      });
      order.splice(0, order.length, ...scoped);
      return { trail };
    })();

    /* A drilled-in level draws only what it holds: the turn's Input and Output belong to the agent. */
    const inputExternal = inputPlacement === "external" && foldScope == null;
    const outputExternal = outputPlacement === "external" && foldScope == null;

    /* What every folded card draws, a top-level fold or a drilled-in run or batch. */
    function foldNodeData(
      id: RuntimeNodeId,
      calls: FoldCall[],
      variant: "model" | "tool",
      kind: string,
      drill: { drillPath?: string[]; rowDrill?: "run" | "batch"; subtitle?: string; title?: string; perCall?: boolean }
    ): AgentNodeData {
      const live = calls.filter((call) => call.state === "running" || call.state === "streaming");
      const open = live.length > 0 || calls.some((call) => call.state === "requested");
      /* Calls that form one run (a batch, or one model's or tool's calls running together) draw a
         segment per call: one segment would only repeat the card, while side by side they show how
         many ran at once. Each then opens the card itself. Past 32 they are slivers nobody counts,
         so a longer single run keeps its status line and totals without a strip. */
      const perCall =
        drill.perCall || (calls.length > 1 && calls.length <= foldPerCallMax && foldRuns(calls).length === 1);
      const stripCalls = perCall ? calls.map((call) => ({ ...call, batch: undefined })) : calls;
      const card = foldCard(id, stripCalls, kind, options, !perCall && drill.rowDrill !== "batch", !open);
      const callNode = (callId: string) =>
        variant === "model" ? modelInteractionNodeId(callId) : toolRuntimeNodeId(callId);
      /* One name's tokens add up; across names they do not (see foldRuns), so a mixed card keeps
         them per row and per legend entry instead. */
      const oneModel = variant === "model" && !open && card.legend!.length === 1;
      const unreported = calls.filter((call) => call.unreported).length;
      /* Calls side by side already say "parallel"; a run's other shapes the strip cannot show. */
      const subtitle = perCall && drill.subtitle === "parallel" ? undefined : drill.subtitle;
      return {
        ...card,
        title: drill.title ?? card.title!,
        subtitle,
        drillPath: drill.drillPath,
        rowDrill: perCall ? undefined : drill.rowDrill,
        statusCounts: foldStatusCounts(calls),
        tone: variant === "model" ? (open ? "model" : "neutral") : "tool",
        variant,
        state:
          variant === "model"
            ? open
              ? "running"
              : "finished"
            : open
              ? live.length > 0
                ? "running"
                : "requested"
              : /* Failed only when nothing here succeeded: one failure in many is a red count and
                   strip segment, not a red card. */
                calls.every((call) => call.state === "failed")
                ? "failed"
                : "done",
        active: activeNodeId === id || calls.some((call) => activeNodeId === callNode(call.id)),
        size: "large",
        ...(oneModel
          ? {
              metrics: [
                tokenMetric("input", calls.reduce((acc, call) => acc + (call.inputTokens ?? 0), 0), false, unreported),
                tokenMetric("output", calls.reduce((acc, call) => acc + (call.outputTokens ?? 0), 0), false, unreported)
              ],
              nodeHeight: card.nodeHeight! + 44 + (subtitle ? foldLegendLineHeight : 0)
            }
          : { nodeHeight: card.nodeHeight! + (subtitle ? foldLegendLineHeight : 0) })
      };
    }

    /* Not optional bookkeeping: `active: activeNodeId === id` is what marks the live card, so a
       turn whose last tool settled off the canvas, or whose model call just folded, would have no
       active node at all. The newest survivor is where the run is. */
    if (activeNodeId && !order.includes(activeNodeId)) {
      activeNodeId = order.at(-1) ?? null;
    }

    const embeddedToolLayout = foldScope ? null : layoutEmbeddedToolGraphs(options.embeddedToolGraphs ?? []);
    if (embeddedToolLayout && !order.includes("tool-container")) {
      order.push("tool-container");
    }
    const usage = ledger.summary();

    /**
     * What the thought card says when the thinking produced no text.
     *
     * Keyed on the card existing at all, which is the only state that can render blank: this
     * node is drawn because a thought_summary frame arrived, so a frame arrived and carried
     * nothing readable — a Pydantic AI signature-only delta, or a shape newer than the
     * extractor. A run that asks for no summary (`Reasoning(summary=None)`, which is what
     * examples/sandbox_tools/coding_agent runs on) streams no such frame and draws no card,
     * so it is already distinguishable; what was not distinguishable is this.
     */
    const reasoningSummary = s.reasoningDetail || (reasoningSeen ? NO_THOUGHT_SUMMARY : "");
    /* Only once the thinking is over: while fragments are still arriving the end moves, and a
       number that climbs while you read it is not a duration. */
    const reasoningSeconds =
      s.reasoningState === "captured" && s.reasoningStartTs != null && s.reasoningEndTs != null
        ? Math.max(0, s.reasoningEndTs - s.reasoningStartTs)
        : null;

    /**
     * What the inspector shows, per node kind. Every branch here ends with the
     * frame that last touched the node, so the list is never empty: a node exists
     * because a frame put it there, and printing that frame beats printing a
     * sentence about having nothing to print.
     *
     * The two synthetic nodes — the tool container and the runtime boundary — have
     * no frame of their own, so they describe what they are made of instead.
     */
    function replySection(label: string, text = s.replyText): AgentNodeContext | null {
      return streamingIsData(text) ? maybeJsonSection(label, stripJsonFence(text)) : textSection(label, text, "markdown");
    }

    function messageSections(message: string, envelope: string): Array<AgentNodeContext | null> {
      return [
        textSection("User message", message, "markdown"),
        envelope && envelope !== message ? maybeJsonSection("Raw message", envelope) : null
      ];
    }

    function contextFor(id: LocalNodeId): AgentNodeContext[] {
      const sections: Array<AgentNodeContext | null> = [];
      const scoped = parseLaneScopedNodeId(id);
      const scopedLane = scoped ? s.lanes.get(scoped.messageId) : undefined;

      if (scoped && scopedLane) {
        if (scoped.kind === "input") sections.push(...messageSections(scopedLane.message, scopedLane.envelope));
        else if (scoped.kind === "output") sections.push(replySection("Reply", scopedLane.replyText));
        else if (scoped.kind === "model") sections.push(textSection("Model", scopedLane.currentModel));
        else sections.push(textSection("Thought summary", scopedLane.reasoningDetail, "markdown"));
      } else if (isSteerNodeId(id)) {
        const steer = s.steers.get(id.slice("steer:".length));
        sections.push(
          textSection("Steering sent to the model", steer?.text, "markdown"),
          textSection("Carried by tool call", steer?.toolId ?? undefined)
        );
      } else if (id === "input") {
        const rendered = s.currentUserMessage || s.queuedMessage;
        sections.push(textSection("User message", rendered, "markdown"));
        if (s.currentUserEnvelope && s.currentUserEnvelope !== rendered) {
          sections.push(maybeJsonSection("Raw message", s.currentUserEnvelope));
        }
      } else if (isTopFoldId(id) || isFoldGroupNodeId(id)) {
        const calls = isTopFoldId(id) ? foldCallsFor(id) : foldGroups.get(id)?.calls ?? [];
        sections.push({
          label: `Calls in the order they started (${calls.length})`,
          text: JSON.stringify(
            calls.map((call) => ({
              id: call.id,
              name: call.name,
              batch: call.batch ?? null,
              state: call.state,
              ...(call.inputTokens != null ? { input_tokens: call.inputTokens, output_tokens: call.outputTokens } : {})
            })),
            null,
            2
          ),
          kind: "json"
        });
      } else if (isModelInteractionNodeId(id)) {
        const mi = s.modelInteractions.get(id.slice("mi:".length));
        const miReasoning = mi?.reasoningDetail || (mi?.reasoningState === "captured" ? NO_THOUGHT_SUMMARY : "");
        sections.push(
          replySection("Model output", mi?.replyText ?? ""),
          textSection("Thought summary", miReasoning, "markdown"),
          textSection("Model", mi?.model),
          textSection("Interaction ID", mi?.id)
        );
      } else if (isModelInteractionReasoningNodeId(id)) {
        const mi = s.modelInteractions.get(id.slice("mi-reasoning:".length));
        const miReasoning = mi?.reasoningDetail || NO_THOUGHT_SUMMARY;
        sections.push(textSection("Thought summary", miReasoning, "markdown"));
      } else if (id === "model") {
        /* The model's own output and its thinking — the two things asked for by
           name. Both were already in this scope; nothing reached them because the
           inspector only ever read `detail`, and this node has never had one. */
        sections.push(
          replySection("Model output"),
          textSection("Thought summary", reasoningSummary, "markdown"),
          textSection("Model", s.currentModel)
        );
      } else if (id === "reasoning") {
        sections.push(textSection("Thought summary", reasoningSummary, "markdown"));
      } else if (id === "output") {
        sections.push(replySection("Reply"));
      } else if (id === "subagent") {
        sections.push(
          textSection("Subagent", s.subagentSubtitle),
          textSection("Workflow", s.subagentDetail)
        );
      } else if (isToolRuntimeNodeId(id)) {
        const runtime = shownTools.get(toolIdFromRuntimeNodeId(id));
        sections.push(
          runtime?.script ? { label: "Script", text: runtime.script, kind: "code" } : null,
          maybeJsonSection("Tool input", runtime?.input),
          maybeJsonSection("Tool output", runtime?.output)
        );
      } else if (isApprovalEvaluationNodeId(id)) {
        /* The EVALUATION's own content. Before this node existed the events were folded into
           the tool card, so opening the approval showed the tool's input and output — the
           one thing it is not about. */
        const evaluation = s.evaluations.get(id.slice("approval:".length));
        sections.push(
          textSection("Evaluator", evaluation?.evaluator),
          textSection("Verdict", evaluation?.verdict ?? evaluation?.status),
          textSection("Reason", evaluation?.detail, "markdown"),
          evaluation?.reasoning
            ? { label: "Evaluator reasoning", text: evaluation.reasoning, kind: "json" }
            : null,
          textSection("Gated call", evaluation?.toolName)
        );
      } else if (id === "tool-container") {
        sections.push(
          valueSection(
            "Delegated runtimes",
            (options.embeddedToolGraphs ?? []).map((graph) => ({
              status: graph.status,
              activeTurn: graph.activeTurn,
              nodes: graph.nodes.length
            }))
          )
        );
      }

      sections.push(valueSection("Event payload", s.lastFrameByNode.get(id)));
      const built = sections.filter((section): section is AgentNodeContext => section != null);
      /* Unreachable for every id above, and the reason there is no apology string
         left in this file: a node with nothing else still describes itself. */
      return built.length > 0 ? built : [{ label: "Node", text: id, kind: "text" }];
    }

    function nodeDataFor(id: LocalNodeId): AgentNodeData {
      return { ...baseNodeDataFor(id), context: contextFor(id) };
    }

    function laneNodeDataFor(kind: LaneScopedKind, laneState: LaneState, id: LocalNodeId): AgentNodeData {
      const active = activeNodeId === id;
      if (kind === "input") {
        return {
          tone: "neutral",
          title: laneState.handler,
          variant: "prompt",
          state: "joined",
          subtitle: "mid-turn message",
          detail: laneState.message,
          nodeHeight: stateNodeHeight,
          active
        };
      }
      if (kind === "output") {
        return {
          tone:
            laneState.replyState === "error"
              ? "error"
              : laneState.replyText || laneState.handlerState === "replied"
                ? "done"
                : "neutral",
          title: laneState.handler,
          state: laneState.replyState,
          subtitle: "reply",
          detail: laneState.replyText,
          markdown: !laneState.replyIsData && laneState.replyState !== "error",
          nodeHeight: stateNodeHeight,
          active
        };
      }
      if (kind === "model") {
        return {
          tone: laneState.modelState === "idle" ? "neutral" : "model",
          variant: "model",
          title: laneState.currentModel || "Model interaction",
          state: laneState.modelState,
          size: "large",
          active
        };
      }
      return {
        tone:
          laneState.reasoningState === "running" || laneState.reasoningState === "captured"
            ? "reasoning"
            : "neutral",
        title: "Thought summary",
        state: laneState.reasoningState,
        subtitle: "thinking trace",
        detail: laneState.reasoningDetail || NO_THOUGHT_SUMMARY,
        nodeHeight: resultNodeHeight,
        active
      };
    }

    function steerNodeData(steer: SteerRuntime | undefined, id: LocalNodeId): AgentNodeData {
      const carrier = steer?.toolId ? shownTools.get(steer.toolId)?.name ?? s.tools.get(steer.toolId)?.name : undefined;
      const status = steer?.status ?? "queued";
      /* Lit for the beat its claim is held, showing it go to the model; dimmed after, when the
         model's own cards carry the run on. */
      const justClaimed = status === "claimed" && lingeringTools.has(id);
      return {
        tone: justClaimed ? "done" : status === "claimed" ? "neutral" : status === "dropped" ? "error" : "queue",
        title: "Steer",
        state: status,
        subtitle:
          status === "claimed"
            ? carrier
              ? `sent with ${carrier}`
              : "sent to the model"
            : status === "dropped"
              ? "never reached the model"
              : "waiting for the next tool result",
        detail: steer?.text ?? "",
        markdown: true,
        nodeHeight: stateNodeHeight,
        active: justClaimed || (status !== "claimed" && activeNodeId === id)
      };
    }

    function baseNodeDataFor(id: LocalNodeId): AgentNodeData {
      const scoped = parseLaneScopedNodeId(id);
      const scopedLane = scoped ? s.lanes.get(scoped.messageId) : undefined;
      if (scoped && scopedLane) return laneNodeDataFor(scoped.kind, scopedLane, id);
      if (isSteerNodeId(id)) return steerNodeData(s.steers.get(id.slice("steer:".length)), id);
      if (id === "input") {
        return {
          /* Queue-toned only while a message actually waits behind the running turn: the
             run being busy is the runtime's news, not the message's. */
          tone: s.queuedByTurn.size > 0 ? "queue" : "neutral",
          /* Named for the handler it is input to: which handler a message reached is the
             question the card answers. */
          title: s.currentHandler || "Input",
          variant: "prompt",
          state: s.inputState,
          subtitle: "user message",
          /* The text, not the envelope it arrived in. The card used to show the
             raw `{"type":"ask","payload":{...}}` — barely legible in four lines
             and plainly wrong now the Result region is big enough to read. The
             envelope is still in the inspector, as "Raw message". */
          detail: s.currentUserMessage || s.queuedMessage,
          nodeHeight: resultNodeHeight,
          active: activeNodeId === id
        };
      }
      if (isTopFoldId(id)) {
        return foldNodeData(id, foldCallsFor(id), foldVariant(id), foldKind(id), {
          drillPath: foldScope ? undefined : [id],
          rowDrill: foldScope ? undefined : "run"
        });
      }
      if (isFoldGroupNodeId(id)) {
        const group = foldGroups.get(id)!;
        return foldNodeData(id, group.calls, group.variant, group.title, {
          drillPath: group.path,
          rowDrill: group.level === "run" ? "batch" : undefined,
          /* A batch draws a segment per call side by side, which says "parallel" better than a tag. */
          subtitle: group.level === "batch" ? undefined : group.subtitle,
          title: group.level === "batch" ? group.title : undefined,
          perCall: group.level === "batch"
        });
      }
      if (isModelInteractionNodeId(id)) {
        const mi = s.modelInteractions.get(id.slice("mi:".length));
        const state = mi?.state ?? "idle";
        const unreported = mi?.unreportedTokens ? 1 : 0;
        const modelName = mi?.model ?? "unknown model";
        /* Tagged among the calls that ran together with it (its flow group), as Logs and Chat tag them. */
        const group = mi ? [...s.modelInteractions.values()].filter((other) => other.flowGroup === mi.flowGroup) : [];
        const needsTag = sameModelNeedsTag(group.map((other) => other.model));
        const peerTag = mi != null && needsTag[group.indexOf(mi)] ? mi.id : null;
        const duplicateModel = peerTag != null;
        const hasThought =
          mi != null && (mi.reasoningState === "running" || mi.reasoningState === "captured");
        const thoughtSeconds =
          hasThought &&
          mi.reasoningState === "captured" &&
          mi.reasoningStartTs != null &&
          mi.reasoningEndTs != null
            ? Math.max(0, mi.reasoningEndTs - mi.reasoningStartTs)
            : null;
        const thought = hasThought
          ? {
              label:
                mi.reasoningState === "running"
                  ? "Thinking…"
                  : thoughtSeconds != null && thoughtSeconds >= 1
                    ? `Thought · ${formatDuration(thoughtSeconds)}`
                    : "Thought",
              text: mi.reasoningDetail || NO_THOUGHT_SUMMARY,
              streaming: mi.reasoningState === "running"
            }
          : undefined;
        const hasTokens = (mi?.inputTokens ?? 0) > 0 || (mi?.outputTokens ?? 0) > 0;
        const showMetrics = state !== "running" || hasTokens;
        const liveReply = state === "running" && mi?.replyText ? mi.replyText : undefined;
        const compactRunningHeight =
          !showMetrics && !thought && !liveReply ? (duplicateModel ? 86 : 34) : undefined;
        return {
          tone: state === "idle" ? "neutral" : "model",
          statusTone: state === "running" && mi?.reasoningState === "running" ? "reasoning" : undefined,
          variant: "model",
          title: modelName,
          state,
          subtitle: peerTag ?? undefined,
          detail: liveReply,
          markdown: liveReply != null ? true : undefined,
          active: activeNodeId === id,
          size: "large",
          nodeHeight: thought?.streaming
            ? stateNodeHeight + 44
            : liveReply
              ? resultNodeHeight
              : compactRunningHeight,
          flowGroup: mi?.flowGroup,
          metrics: showMetrics
            ? [
                tokenMetric("input", mi?.inputTokens ?? 0, state === "running", unreported),
                tokenMetric("output", mi?.outputTokens ?? 0, state === "running", unreported)
              ]
            : undefined,
          thought
        };
      }
      if (isModelInteractionReasoningNodeId(id)) {
        const mi = s.modelInteractions.get(id.slice("mi-reasoning:".length));
        const state = mi?.reasoningState ?? "idle";
        const seconds =
          state === "captured" && mi?.reasoningStartTs != null && mi?.reasoningEndTs != null
            ? Math.max(0, mi.reasoningEndTs - mi.reasoningStartTs)
            : null;
        return {
          tone: state === "running" || state === "captured" ? "reasoning" : "neutral",
          title: "Thought summary",
          state,
          subtitle: seconds != null ? `thought for ${formatDuration(seconds)}` : "thinking trace",
          detail: mi?.reasoningDetail || NO_THOUGHT_SUMMARY,
          nodeHeight: resultNodeHeight,
          active: activeNodeId === id
        };
      }
      if (id === "model") {
        return {
          tone: s.modelState === "idle" ? "neutral" : "model",
          variant: "model",
          title: s.currentModel || "Model interaction",
          state: s.modelState,
          active: activeNodeId === id,
          size: "large",
          metrics: [
            tokenMetric("input", usage.tokens.input, s.modelState === "running", usage.unreportedCalls),
            tokenMetric("output", usage.tokens.output, s.modelState === "running", usage.unreportedCalls)
          ]
        };
      }
      if (id === "reasoning") {
        return {
          tone:
            s.reasoningState === "running" || s.reasoningState === "captured"
              ? "reasoning"
              : "neutral",
          title: "Thought summary",
          state: s.reasoningState,
          /* How long it thought, once that is a settled number, because that is the question
             a finished thought card is asked; the token count is what it answers until then. */
          subtitle:
            reasoningSeconds != null && reasoningSeconds >= 1
              ? `Thought for ${formatDuration(reasoningSeconds)}`
              : usage.tokens.thought > 0
                ? `${formatTokens(usage.tokens.thought)} thought tokens`
                : "thinking trace",
          detail: reasoningSummary,
          nodeHeight: resultNodeHeight,
          active: activeNodeId === id
        };
      }
      if (isToolRuntimeNodeId(id)) {
        const runtime = shownTools.get(toolIdFromRuntimeNodeId(id));
        /* Always a string: the Result region is a slot the node reserves, not
           something that appears once the tool has said anything. */
        const detail = runtime?.detail ?? "";
        const childCount = runtime?.id ? codeModeHostChildIds(runtime.id).length : 0;
        const codeModeDimensions =
          runtime?.isCodeMode && childCount > 0
            ? codeModeContainerDimensions(childCount)
            : null;
        const toolStatus = runtime?.status ?? "idle";
        const stacked = runtime?.stackedIds?.length ?? 1;
        return {
          tone: runtime?.tone ?? "neutral",
          variant: "tool",
          title: runtime?.name ?? "Tool",
          state: stacked === 1 ? toolStatus : runtime?.stackedTogether ? `${stacked} ${toolStatus}` : `${toolStatus} ×${stacked}`,
          statusTone: runtime?.statusTone,
          /* What the call is to a script, the one fact here the status word cannot say. A
             lifecycle phrase ("execution completed") only repeated it. */
          subtitle: runtime?.isCodeMode ? "Code Mode script" : runtime?.parentToolId ? "Code Mode host call" : undefined,
          detail,
          size: codeModeDimensions ? "container" : undefined,
          nodeWidth: codeModeDimensions?.width,
          nodeHeight: codeModeDimensions?.height ?? toolResultNodeHeight,
          /* Only for a Code Mode host: the container class otherwise squeezes the
             result body to leave room for children, which is right for the subagent
             container and wrong for a card showing a script. */
          resultHeight: codeModeDimensions ? codeModeScriptHeight : undefined,
          active: activeNodeId === id,
          toolId: runtime?.id,
          codeMode: runtime?.isCodeMode,
          flowGroup: runtime?.flowGroup
        };
      }
      if (isApprovalEvaluationNodeId(id)) {
        const evaluation = s.evaluations.get(id.slice("approval:".length));
        return {
          tone: evaluation?.tone ?? "approval",
          /* The evaluator, not the tool: this card is about who judged, and the tool it
             judged is one edge away. */
          title: evaluation?.evaluator ?? "approval evaluator",
          state: evaluation?.status ?? "evaluating",
          statusTone: evaluation?.statusTone,
          subtitle: evaluation ? `auto approval · ${evaluation.toolName}` : "auto approval",
          detail: evaluation?.detail ?? "",
          nodeHeight: stateNodeHeight,
          active: activeNodeId === id
        };
      }
      if (id === "tool-container") {
        return {
          ...delegatedState(options.embeddedToolGraphs ?? []),
          variant: "subagent",
          title: "Subagent activity",
          subtitle: "delegated runtimes",
          active: activeNodeId === id,
          size: "container",
          nodeWidth: embeddedToolLayout?.dimensions.width ?? stateNodeWidth,
          nodeHeight: embeddedToolLayout?.dimensions.height ?? stateNodeHeight
        };
      }
      if (id === "subagent") {
        return {
          tone:
            s.subagentState === "unavailable"
              ? "error"
              : s.subagentState === "stopped"
                ? "done"
                : "agent",
          title: "Subagent",
          state: s.subagentState,
          subtitle: s.subagentSubtitle,
          detail: s.subagentDetail,
          nodeHeight: resultNodeHeight,
          active: activeNodeId === id
        };
      }
      if (id === "output") {
        return {
          /* Off replyState, the field the card's status word is read from. The run's
             `status` is reset to idle by turn_end, so an Output toned off it went green the
             moment a failed turn ended (the error is reply text too) while it still said ERROR. */
          tone: s.replyState === "error" ? "error" : s.replyText ? "done" : "neutral",
          /* Named for the handler whose reply it is, as the Input card is for the handler it reached. */
          title: s.currentHandler || "Output",
          state: s.replyState,
          subtitle: "streaming response",
          detail: s.replyText,
          markdown: !s.replyIsData && s.replyState !== "error",
          nodeHeight: resultNodeHeight,
          active: activeNodeId === id
        };
      }
      return {
        tone: "neutral",
        title: "Unknown",
        state: "unknown"
      };
    }

    const runtimeDataById = new Map<RuntimeNodeId, AgentNodeData>(
      order.map((id) => [id, nodeDataFor(id)])
    );

    /* The opener first, then each joined handler in arrival order. Outlines are drawn only
       while there are two or more: the lanes are there to show handlers running at once. */
    const laneIds: Array<MessageId | null> = [null, ...s.lanes.keys()];
    const lanesDrawn = laneIds.length > 1;
    const laneOrders = laneIds.map((messageId) =>
      order.filter((id) => (s.nodeLane.get(id) ?? null) === messageId)
    );
    const satelliteOwners = new Set<RuntimeNodeId>(
      [...s.evaluations.values()]
        .filter((evaluation) => !satelliteDismissed(evaluation))
        .map((evaluation) => approvalAnchorOwner(evaluation.toolId))
    );
    const laneLayouts = laneOrders.map((laneOrder, index) =>
      runtimeLayoutFor(
        laneOrder,
        runtimeDataById,
        modelPairsFor(laneOrder, laneIds[index] ?? null),
        s.tools,
        foldScope != null,
        satelliteOwners
      )
    );

    /* How far below a lane's first card row its approval satellites reach, so the next lane
       starts under them rather than on top of them. */
    function satelliteReach(laneLayout: RuntimeLayout): number {
      let reach = 0;
      for (const evaluation of s.evaluations.values()) {
        if (satelliteDismissed(evaluation)) continue;
        const ownerNodeId = approvalAnchorOwner(evaluation.toolId);
        const ownerPosition = laneLayout.positions.get(ownerNodeId);
        if (!ownerPosition) continue;
        const ownerHeight = numericData(
          runtimeDataById.get(ownerNodeId) ?? nodeDataFor(ownerNodeId),
          "nodeHeight",
          resultNodeHeight
        );
        reach = Math.max(
          reach,
          ownerPosition.y - layout.gridStartY + ownerHeight + approvalEvaluationGapY + stateNodeHeight
        );
      }
      return reach;
    }

    /* How tall the Input and Output cards beside a lane stand: the opener's are full cards, a
       joined handler's compact ones. None when the graph keeps them inside the runtime. */
    const externalEnds = inputExternal || outputExternal;
    const endHeightOf = (index: number) =>
      !externalEnds ? 0 : index === 0 ? resultNodeHeight : stateNodeHeight;

    /* Each lane is as tall as what it holds, down to its label row alone when it holds nothing.
       Lanes stack in arrival order, spaced only as far as the cards centred beside them need
       to clear each other. The opener's lane keeps the grid's own origin, so its cards never
       move when outlines appear. */
    const laneGeometry: Array<{ laneTop: number; laneHeight: number }> = [];
    const positions = new Map<RuntimeNodeId, { x: number; y: number }>();
    let slotBottom = 0;
    laneLayouts.forEach((laneLayout, index) => {
      const empty = lanesDrawn && laneOrders[index]!.length === 0;
      const contentHeight = empty
        ? 0
        : lanesDrawn
          ? Math.max(laneLayout.contentHeight, satelliteReach(laneLayout))
          : laneLayout.contentHeight;
      /* Where the cards start under the lane's top: the label row, then its gap when there are cards. */
      const head = laneBox.labelRow + (empty ? 0 : laneBox.labelGap);
      const laneHeight = head + (empty ? laneBox.emptyPadBottom : contentHeight + laneBox.padBottom);
      const overhang = Math.max(0, (endHeightOf(index) - laneHeight) / 2);
      const laneTop = index === 0 ? layout.gridStartY - head : slotBottom + laneBox.gap + overhang;
      const shift = laneTop + head - layout.gridStartY;
      for (const [id, position] of laneLayout.positions) {
        positions.set(id, { x: position.x, y: position.y + shift });
      }
      laneGeometry.push({ laneTop, laneHeight });
      slotBottom = laneTop + laneHeight + overhang;
    });
    const lanesBottom = Math.max(...laneGeometry.map((item) => item.laneTop + item.laneHeight));
    const boundaryWidth = Math.max(...laneLayouts.map((laneLayout) => laneLayout.boundaryWidth));
    /* The box's foot sits as far under the last lane as a single runtime's sits under its cards. */
    const boundaryHeight = lanesBottom + 40 - laneBox.padBottom - layout.runtime.y;
    const runtimeLayout: RuntimeLayout = {
      positions,
      boundaryWidth,
      boundaryHeight,
      contentHeight: lanesBottom - laneBox.padBottom - layout.gridStartY
    };
    /* Where a lane's Input and Output cards sit: centred on the lane while outlines are drawn.
       Without them the opener's stay where they have always been. */
    const laneEndY = (index: number) => {
      const geometry = laneGeometry[index]!;
      return geometry.laneTop + geometry.laneHeight / 2 - endHeightOf(index) / 2;
    };

    /* The opener's handler ending does not settle the runtime while a joined one still runs. */
    const anyJoinedRunning = [...s.lanes.values()].some(
      (laneState) => laneState.handlerState === "joined" || laneState.handlerState === "running"
    );
    const runtimeStatus: AgentGraph["status"] =
      s.status === "replied" && anyJoinedRunning ? "running" : s.status;

    const runtimeNode = node(
      "agent-runtime",
      layout.runtime,
      {
        tone: runtimeStatus === "error" ? "error" : "agent",
        title: "Agent runtime",
        state: runtimeStatus === "idle" ? "idle" : runtimeStatus,
        subtitle: "model calls, tool execution, and internal state",
        boundaryWidth,
        boundaryHeight,
        portY: Math.min(
          boundaryHeight - 24,
          Math.max(24, layout.input.y + resultNodeHeight / 2 - layout.runtime.y)
        ),
        interfaces: agentInterface,
        /* The boundary is drawn from state rather than from any one frame, so it
           says what it contains: the run's status and the functions the agent
           exposes, of which the card itself only has room for two. */
        context: [
          {
            label: "Runtime",
            text: JSON.stringify(
              {
                status: s.status,
                activeTurn: s.activeTurn,
                model: s.currentModel,
                nodes: order,
                tokens: usage.tokens
              },
              null,
              2
            ),
            kind: "json"
          },
          ...(agentInterface.length > 0
            ? [
                {
                  label: "Agent interface",
                  text: JSON.stringify(agentInterface, null, 2),
                  kind: "json" as const
                }
              ]
            : [])
        ]
      },
      "agentWorkflow"
    );
    const nodes: Node<AgentNodeData>[] = [runtimeNode];

    function laneData(messageId: MessageId | null, index: number): AgentNodeData {
      const joined = messageId != null ? s.lanes.get(messageId) : undefined;
      const handlerState = joined ? joined.handlerState : s.handlerState;
      const handler = joined ? joined.handler : s.currentHandler || "message";
      const geometry = laneGeometry[index]!;
      return {
        tone: handlerState === "error" ? "error" : handlerState === "replied" ? "done" : "agent",
        title: handler,
        subtitle: joined ? "joined" : "turn opener",
        state: handlerState,
        nodeWidth: boundaryWidth - laneBox.insetX * 2,
        nodeHeight: geometry.laneHeight,
        /* The side ports, at the lane's middle, where its Input and Output cards are centred. */
        portY: geometry.laneHeight / 2,
        context: [
          ...(joined
            ? messageSections(joined.message, joined.envelope)
            : messageSections(s.currentUserMessage, s.currentUserEnvelope)),
          joined ? replySection("Reply", joined.replyText) : replySection("Reply")
        ].filter((section): section is AgentNodeContext => section != null)
      };
    }

    if (lanesDrawn) {
      laneIds.forEach((messageId, index) => {
        nodes.push({
          ...node(
            laneNodeId(messageId),
            {
              x: layout.runtime.x + laneBox.insetX,
              y: laneGeometry[index]!.laneTop
            },
            laneData(messageId, index),
            "agentLane"
          ),
          /* Over the runtime's floor, under its edges and cards. */
          zIndex: 0
        });
      });
    }
    if (s.inputSeen && inputExternal) {
      nodes.push(
        node("input", lanesDrawn ? { x: layout.input.x, y: laneEndY(0) } : layout.input, nodeDataFor("input"))
      );
    }
    if (inputExternal) {
      laneIds.forEach((messageId, index) => {
        if (messageId == null) return;
        const id = laneScopedNodeId("input", messageId);
        nodes.push(node(id, { x: layout.input.x, y: laneEndY(index) }, nodeDataFor(id)));
      });
    }
    if (outputExternal) {
      laneIds.forEach((messageId, index) => {
        if (messageId == null || !s.lanes.get(messageId)?.outputSeen) return;
        const id = laneScopedNodeId("output", messageId);
        nodes.push(
          node(id, { x: outputPosition(boundaryWidth).x, y: laneEndY(index) }, nodeDataFor(id))
        );
      });
    }
    nodes.push(
      ...order.map((id) =>
        node(
          id,
          runtimeLayout.positions.get(id) ?? { x: layout.gridStartX, y: layout.gridStartY },
          runtimeDataById.get(id) ?? nodeDataFor(id)
        )
      )
    );
    /* Which tool cards actually made it onto the canvas this frame. An approval satellite
       is drawn from its call, so a satellite whose call was folded away (focus view, retry
       stacking) would leave an edge pointing at nothing. */
    const drawnToolNodeIds = new Set<string>(
      order.filter((id) => isToolRuntimeNodeId(id))
    );
    for (const parentToolId of s.codeModeChildren.keys()) {
      const parentNodeId = toolRuntimeNodeId(parentToolId);
      const parentPosition = runtimeLayout.positions.get(parentNodeId);
      if (!parentPosition) continue;
      /* Survivors repack from the first slot, so the grid has no gaps where the
         finished calls were. */
      for (const [index, childToolId] of codeModeHostChildIds(parentToolId).entries()) {
        const childNodeId = toolRuntimeNodeId(childToolId);
        const childOffset = codeModeChildPosition(index);
        nodes.push({
          ...node(
            childNodeId,
            {
              x: parentPosition.x + childOffset.x,
              y: parentPosition.y + childOffset.y
            },
            nodeDataFor(childNodeId)
          ),
          zIndex: 14
        });
        drawnToolNodeIds.add(childNodeId);
      }
    }
    if (s.outputSeen && outputExternal) {
      const outputAt = outputPosition(boundaryWidth);
      nodes.push(
        node("output", lanesDrawn ? { x: outputAt.x, y: laneEndY(0) } : outputAt, nodeDataFor("output"))
      );
    }

    const edges: Edge[] = [];
    /**
     * Where a gated call's approval satellites hang: under the card that OWNS the call.
     *
     * For an ordinary tool that is its own card. For a Code Mode host call it is the HOST's
     * container, not the child cell inside it — children are packed in a grid, so a
     * satellite dropped below a child would land on the next child. Hanging it under the
     * container puts it in empty space, and the edge still runs from the child, so which
     * host call is being approved stays legible.
     */
    function approvalAnchorOwner(toolId: ToolId): ToolRuntimeNodeId {
      const parentToolId = shownTools.get(toolId)?.parentToolId;
      return toolRuntimeNodeId(parentToolId ?? toolId);
    }

    function satelliteDismissed(evaluation: EvaluationRuntime): boolean {
      const gateDecided = s.resolvedApprovalToolIds.has(evaluation.toolId);
      const heldWithRefusedCall =
        s.deniedApprovalToolIds.has(evaluation.toolId) &&
        lingeringTools.has(evaluation.toolId);
      return gateDecided && evaluation.status !== "cancelled" && !heldWithRefusedCall;
    }

    /* One column per owner, so several gated calls under one Code Mode host do not stack. */
    const satellitesPerOwner = new Map<ToolRuntimeNodeId, number>();

    /* Each auto approval evaluation as its own card, hung off the gated call by a single
       edge — the evaluator runs outside the tool, and the graph says so. */
    for (const evaluation of s.evaluations.values()) {
      /* Dismissed once the gate is decided. The card exists to say what is happening to an
         OPEN approval; after the decision the tool just runs, and a leftover "escalated"
         card beside it claims the call is still waiting on someone. The transcript, the
         replay log and the waterfall keep the record.

         TWO EXCEPTIONS, both about not deleting a card before it has been read:

         - A CANCELLED evaluation is kept. It is the one terminal the resolution CAUSES
           rather than merely follows, so dismissing it on that same resolution would mean
           an evaluator pre-empted by a human could never be seen to have been pre-empted —
           and being able to see exactly that is why the cancellation is published at all.
           It leaves with its tool, at the end of the turn or when focus view drops the call.
         - A call the decision SETTLED — a DENIAL — lingers a beat so it is seen to finish.
           Its evaluation lingers with it rather than vanishing out from under the card it
           is attached to.

         That second exception is gated on the call having been DENIED, not merely on it
         being in `lingeringTools`. The linger set is "anything that settled in the last
         beat", which includes a `tool_end` — so keying off it alone meant an approved call
         put its own tool id back in the set when it FINISHED, and the evaluation card that
         had been dismissed at the approval reappeared minutes later as the tool wrapped up.
         Only a refusal can resurrect a card, and only for the beat its own call is held. */
      if (satelliteDismissed(evaluation)) continue;
      const toolNodeId = toolRuntimeNodeId(evaluation.toolId);
      // The call's card can be gone (focus view drops settled ones); its satellite goes too,
      // or the edge below would point at a node that is not drawn.
      if (!drawnToolNodeIds.has(toolNodeId)) continue;
      const ownerNodeId = approvalAnchorOwner(evaluation.toolId);
      const ownerPosition = runtimeLayout.positions.get(ownerNodeId);
      if (!ownerPosition) continue;
      /* Read off the owner's own card rather than assumed: a Code Mode host is a container
         sized to its children, so the drop has to clear whatever it actually grew to. */
      const ownerHeight = numericData(
        runtimeDataById.get(ownerNodeId) ?? nodeDataFor(ownerNodeId),
        "nodeHeight",
        resultNodeHeight
      );
      const column = satellitesPerOwner.get(ownerNodeId) ?? 0;
      satellitesPerOwner.set(ownerNodeId, column + 1);
      const nodeId = approvalEvaluationNodeId(evaluation.id);
      nodes.push({
        ...node(
          nodeId,
          {
            x: ownerPosition.x + column * (stateNodeWidth + approvalEvaluationGapX),
            y: ownerPosition.y + ownerHeight + approvalEvaluationGapY
          },
          nodeDataFor(nodeId)
        ),
        zIndex: 14
      });
      edges.push(
        edge(nodeId, toolNodeId, nodeId, {
          sourceHandle: "source-bottom",
          targetHandle: "target-top",
          kind: "approval"
        })
      );
    }
    const toolPosition = runtimeLayout.positions.get("tool-container");
    if (toolPosition && embeddedToolLayout) {
      for (const placement of embeddedToolLayout.placements) {
        const embeddedGraph = offsetGraph(
          placement.graph,
          toolPosition.x + placement.x,
          toolPosition.y + placement.y,
          nestedZIndexBoost
        );
        nodes.push(...embeddedGraph.nodes);
        edges.push(...embeddedGraph.edges);
      }
    }
    const laneFlowOrders = laneIds.map((messageId, index) => {
      const laneOrder = laneOrders[index]!;
      const attachedReasonings = new Set<RuntimeNodeId>();
      for (const pair of modelPairsFor(laneOrder, messageId)) {
        if (!(laneOrder.includes(pair.model) && laneOrder.includes(pair.reasoning))) continue;
        attachedReasonings.add(pair.reasoning);
        const modelPos = runtimeLayout.positions.get(pair.model);
        const reasoningPos = runtimeLayout.positions.get(pair.reasoning);
        const horizontal = modelPos != null && reasoningPos != null && modelPos.y === reasoningPos.y;
        edges.push(
          edge(`flow-${pair.model}-${pair.reasoning}`, pair.model, pair.reasoning, {
            sourceHandle: horizontal ? "source-right" : "source-bottom",
            targetHandle: horizontal ? "target-left" : "target-top",
            kind: "reasoning"
          })
        );
      }
      return attachedReasonings.size > 0
        ? laneOrder.filter((id) => !attachedReasonings.has(id))
        : laneOrder;
    });
    const orderless = new Set<string>(["tool-parallel"]);
    if (options.focus) {
      for (const tool of shownTools.values()) if (tool.status === "failed") orderless.add(toolRuntimeNodeId(tool.id));
    }
    laneFlowOrders.forEach((laneFlowOrder) => {
      addRuntimeFlowEdges(
        edges,
        laneFlowOrder,
        runtimeDataById,
        runtimeLayout,
        shownTools,
        orderless
      );
    });
    const runtimeFlowOrder = laneFlowOrders[0]!;
    if (!lanesDrawn && s.inputSeen && inputExternal) {
      edges.push(
        edge("flow-input-agent-runtime", "input", "agent-runtime", {
          sourceHandle: "source-right",
          targetHandle: "target-left"
        })
      );
    }
    if (lanesDrawn) {
      laneIds.forEach((messageId) => {
        const laneId = laneNodeId(messageId);
        if (inputExternal && (messageId != null || s.inputSeen)) {
          const inputId = messageId == null ? "input" : laneScopedNodeId("input", messageId);
          edges.push(edge(`flow-${inputId}-${laneId}`, inputId, laneId));
        }
        const outputSeen = messageId == null ? s.outputSeen : Boolean(s.lanes.get(messageId)?.outputSeen);
        if (outputExternal && outputSeen) {
          const outputId = messageId == null ? "output" : laneScopedNodeId("output", messageId);
          edges.push(edge(`flow-${laneId}-${outputId}`, laneId, outputId, { kind: "output" }));
        }
      });
    }

    /* A steer leads to the call whose result carried it to the model, normally in the opener's
       lane above. It stays bright while the claim is held and settles into a quiet dashed link
       afterward so the settled graph still shows which call carried the steer. If that card has
       been folded away it leads to the claiming lane's model, then to the lane itself, so it
       never points at nothing. */
    const drawnNodeIds = new Set(nodes.map((item) => item.id));
    for (const steer of s.steers.values()) {
      const steerId = steerNodeId(steer.id);
      if (steer.status !== "claimed" || !drawnNodeIds.has(steerId)) continue;
      const toolNodeId = steer.toolId ? toolRuntimeNodeId(steer.toolId) : null;
      const modelId = modelPairFor(steer.claimLane).model;
      const target =
        toolNodeId && drawnNodeIds.has(toolNodeId)
          ? toolNodeId
          : drawnNodeIds.has(modelId)
            ? modelId
            : lanesDrawn
              ? laneNodeId(steer.claimLane)
              : null;
      if (!target) continue;
      const steerEdge = edge(`steer-${steerId}-${target}`, steerId, target, {
        sourceHandle: "source-top",
        targetHandle: "target-bottom",
        kind: "steer"
      });
      if (!lingeringTools.has(steerId)) {
        steerEdge.class = `${steerEdge.class} edge-settled`;
      }
      edges.push(steerEdge);
    }

    if (!lanesDrawn && s.outputSeen && outputExternal) {
      const outputSources = terminalRuntimeSources(runtimeFlowOrder, runtimeDataById);
      if (outputSources.length > 1) {
        edges.push(
          edge("flow-agent-runtime-output", "agent-runtime", "output", {
            sourceHandle: "source-right",
            targetHandle: "target-left",
            kind: "output"
          })
        );
      } else if (outputSources.length === 1) {
        edges.push(
          edge(`flow-${outputSources[0]}-output`, outputSources[0]!, "output", { kind: "output" })
        );
      } else if (s.inputSeen) {
        edges.push(
          edge("flow-input-output", "input", "output", {
            kind: "output"
          })
        );
      }
    }

    const cued = markEdgeCues(nodes, edges, options.reducedMotion ?? false);
    return {
      nodes: withKnownSizes(cued.nodes),
      edges: cued.edges,
      activeTurn: s.activeTurn,
      status: runtimeStatus,
      failed: s.failed,
      usage,
      foldTrail: foldScope?.trail,
      callNames: mergeCallNames([
        ...[...s.modelInteractions.values()].map((mi): CallName => ({ kind: "model", name: mi.model, count: 1 })),
        ...[...s.tools.values()]
          .filter((tool) => !tool.parentToolId)
          .map((tool): CallName => ({ kind: "tool", name: tool.name, count: 1 }))
      ])
    };
  }
}

function graphSourceLabel(agent: AgentGraphSource): string {
  if (agent.role === "parent") return "Parent agent";
  return `${agent.agentKey ?? "subagent"} subagent`;
}

/* The parent's label is the agent name the console header already shows, so
   repeating it here only pushes the real description off the card. For a
   subagent, omit redundant `agentKey (subagentId)` / `stopped` boilerplate so
   the header stays concise alongside its icon count chips. */
function graphSourceSubtitle(agent: AgentGraphSource): string {
  if (agent.role === "parent") return "";
  const id = agent.subagentId?.trim() ?? "";
  const label = agent.label.trim();
  const key = agent.agentKey?.trim() ?? "";
  const labelRedundant =
    !label ||
    label === key ||
    label === id ||
    (Boolean(key) && Boolean(id) && label === `${key} (${id})`);
  const bits: string[] = [];
  if (!labelRedundant) bits.push(label);
  if (id && !bits.some((b) => b.includes(id))) bits.push(id);
  return bits.join(" · ");
}

/** What the parent's frames, and the merge's marker, say about one child. */
interface DelegationRecord {
  unavailable: boolean;
  reason: string;
  reasonCode?: SubagentUnavailableCode;
  reply?: "ok" | "error";
  stoppedByParent: boolean;
}

function scopedGraph(
  agent: AgentGraphSource,
  graph: AgentGraph,
  xOffset: number,
  yOffset: number,
  delegation?: DelegationRecord
): AgentGraph {
  const scopedNodeId = (id: string) =>
    id.includes("::") ? id : scopedId(agent.workflowId, id);
  /**
   * A boundary with nothing inside it is its header, and nothing else.
   *
   * runtimeLayoutFor seeds contentWidth/contentHeight with one nominal card
   * before its loop runs, so a runtime that contributed NO nodes still reserved
   * room for one: 290px around an 88px header, which is the 202px of nothing
   * under a stopped subagent whose own stream was never readable.
   *
   * Running or not: a child announced and never started kept an empty box under
   * its header for as long as it waited. Its first card grows the boundary when
   * it arrives, which a scrub across that frame shows as a step.
   */
  const emptyBoundary = agent.role === "subagent" && graph.nodes.length === 1;
  /* Whether or not the child drew anything before the merge gave up: a partly streamed
     child's own frames stop mid-turn, and would say "running" forever. */
  const unreadable =
    delegation?.unavailable === true
      ? unreadableChildState({
          reply: delegation.reply,
          stoppedByParent: delegation.stoppedByParent,
          executionStatus: agent.executionStatus,
          closed: agent.stopped === true
        })
      : undefined;
  const reason =
    unreadable && delegation
      ? unreadableReasonLine(delegation.reasonCode, delegation.reason)
      : undefined;
  /* The reason line grows the header, so what the boundary holds moves down by as much. */
  const reasonShift = reason ? runtimeReasonHeight : 0;
  const nodes = graph.nodes.map((item): Node<AgentNodeData> => {
    const position = {
      x: item.position.x + xOffset,
      y: item.position.y + yOffset + (item.id === "agent-runtime" ? 0 : reasonShift)
    };
    if (item.id !== "agent-runtime") return { ...item, id: scopedNodeId(item.id), position };
    const data: AgentNodeData = {
      ...item.data,
      workflowId: agent.workflowId,
      ...(unreadable && delegation
        ? {
            tone: unreadableLooks[unreadable],
            state: unreadable,
            reason,
            headerHeight: runtimeHeaderHeight + reasonShift,
            context: [
              unreadableContext(delegation, agent.executionStatus),
              ...(item.data.context ?? [])
            ]
          }
        : {
            tone: agent.stopped ? "done" : item.data.tone,
            state: agent.stopped ? "stopped" : item.data.state
          }),
      runtimeRole: agent.role,
      boundaryHeight:
        (emptyBoundary ? runtimeHeaderHeight : numericData(item.data, "boundaryHeight", runtimeHeaderHeight)) +
        reasonShift,
      title: `${graphSourceLabel(agent)} runtime`,
      /* The runtime's own "model calls, tool execution…" applies to the parent boundary;
         subagents surface their concise identifier and icon count chips instead. */
      subtitle: [
        graphSourceSubtitle(agent),
        agent.role === "parent" && !emptyBoundary ? item.data.subtitle : ""
      ]
        .filter(Boolean)
        .join(" · ")
    };
    /* Rebuilt from the rewritten title and state, or every child announces itself as the
       generic "Agent runtime, idle" buildAgentGraph named it. */
    const ariaLabel = [nodeName(data), data.state, reason].filter(Boolean).join(", ");
    return { ...item, id: scopedNodeId(item.id), position, data, ariaLabel };
  });
  const edges = graph.edges.map((item) => ({
    ...item,
    id: item.id.includes("::") ? item.id : scopedId(agent.workflowId, item.id),
    source: scopedNodeId(item.source),
    target: scopedNodeId(item.target)
  }));

  return { ...graph, nodes, edges, unreadable };
}

function graphWidth(graph: AgentGraph): number {
  return graphBounds(graph).width;
}

/**
 * The Subagent activity container's state, from its children's: a failed child makes it an
 * error, one still running (or dispatched and not yet started) keeps it delegating, and once
 * every child has finished it is complete. A child whose stream could not be read counts by
 * its unreadableChildState instead of its own frames, which may have stopped mid-turn: only
 * "delegating" keeps the container busy, and only "error" fails it.
 */
function delegatedState(children: readonly AgentGraph[]): Pick<AgentNodeData, "tone" | "state"> {
  if (children.some((child) => child.failed || child.unreadable === "error")) {
    return { tone: "error", state: "error" };
  }
  const busy = children.some((child) => {
    if (child.unreadable !== undefined) return child.unreadable === "delegating";
    switch (child.status) {
      case "running":
        return true;
      case "idle":
        return child.activeTurn === null;
      case "replied":
      case "error":
        return false;
      default: {
        const unhandled: never = child.status;
        throw new Error(`No container state for child status ${String(unhandled)}`);
      }
    }
  });
  return busy ? { tone: "tool", state: "delegating" } : { tone: "done", state: "complete" };
}

function composeStatus(statuses: AgentGraph["status"][]): AgentGraph["status"] {
  if (statuses.includes("error")) return "error";
  if (statuses.includes("running")) return "running";
  if (statuses.includes("replied")) return "replied";
  return "idle";
}

type TreeGraphOptions = Pick<
  AgentGraphOptions,
  "focus" | "linger" | "reducedMotion" | "hiddenNames" | "foldPath"
> & {
  /** Drill into one workflow in the tree as the top-level stage (breadcrumbs). */
  scopeWorkflowId?: string | null;
  /** Render settled child subagents as compact one-level cards while auto-expanding active ones. */
  compactSubagents?: boolean;
  /** Per-subagent inline expand/collapse overrides (workflowId -> expanded). */
  expandedSubagents?: ReadonlyMap<string, boolean>;
};

export function buildAgentTreeGraph(
  agents: AgentGraphSource[],
  /* Forwarded to every agent in the tree, not just the root: a focus mode that
     only applied to the parent would leave a busy subagent drawing every card. */
  options: TreeGraphOptions = {}
): AgentGraph {
  return agentTreeGraphBuilder()(agents, options);
}

/**
 * The tree's graph with one agentGraphBuilder fold per agent, kept between calls: a
 * frame folds into the agent that sent it, and every other agent's fold is left alone.
 * Each agent is still drawn on every call, since a parent's boundary is sized around
 * its children's graphs. `checkpointEvery` overrides how many frames apart each fold is
 * saved, so tests can cross saves with short runs.
 */
export function agentTreeGraphBuilder(checkpointEvery?: number): (
  agents: AgentGraphSource[],
  options?: TreeGraphOptions
) => AgentGraph {
  let keepers = new Map<string, ReturnType<typeof agentFoldKeeper>>();
  return (agents, options = {}) => {
    const next = new Map<string, ReturnType<typeof agentFoldKeeper>>();
    const folds = new Map<AgentGraphSource, AgentGraphFold>();
    const hasScopedRoot =
      options.scopeWorkflowId != null &&
      agents.some((agent) => agent.workflowId === options.scopeWorkflowId);
    for (const agent of agents) {
      const keep =
        next.get(agent.workflowId) ?? keepers.get(agent.workflowId) ?? agentFoldKeeper(checkpointEvery);
      next.set(agent.workflowId, keep);
      const isTopLevel = hasScopedRoot
        ? agent.workflowId === options.scopeWorkflowId
        : agent.role !== "subagent";
      folds.set(agent, keep(agent.frames, agentGraphOptions(agent, options, isTopLevel)));
    }
    keepers = next;
    return treeGraph(agents, folds, options);
  };
}

function agentGraphOptions(
  agent: AgentGraphSource,
  options: TreeGraphOptions,
  isTopLevel = agent.role !== "subagent"
): AgentGraphOptions {
  return {
    inputPlacement: isTopLevel ? "external" : "runtime",
    showSubagentDispatch: false,
    outputPlacement: isTopLevel ? "external" : "runtime",
    agentInterface: agent.agentInterface,
    focus: options.focus,
    linger: options.linger,
    reducedMotion: options.reducedMotion,
    hiddenNames: options.hiddenNames,
    /* The stage's own folds: a subagent drawn inside it keeps its cards. */
    foldPath: isTopLevel ? options.foldPath : undefined
  };
}

function treeGraph(
  agents: AgentGraphSource[],
  folds: ReadonlyMap<AgentGraphSource, AgentGraphFold>,
  options: TreeGraphOptions
): AgentGraph {
  if (agents.length === 0) return buildAgentGraph([], options);

  const agentByWorkflow = new Map(agents.map((agent) => [agent.workflowId, agent]));
  const childrenByParent = new Map<string, AgentGraphSource[]>();
  for (const agent of agents) {
    if (!agent.parentWorkflowId) continue;
    const children = childrenByParent.get(agent.parentWorkflowId) ?? [];
    children.push(agent);
    childrenByParent.set(agent.parentWorkflowId, children);
  }
  /* Read here rather than through showSubagentDispatch, which would also draw
     the dispatch card the tree already shows as the child's own boundary. The
     marker rides the child's frames and the rest the parent's, so only each
     list's own order is relied on: a new message clears the last reply. */
  const delegations = new Map<string, DelegationRecord>();
  const delegationOf = (workflowId: string): DelegationRecord => {
    const found = delegations.get(workflowId);
    if (found) return found;
    const created: DelegationRecord = { unavailable: false, reason: "", stoppedByParent: false };
    delegations.set(workflowId, created);
    return created;
  };
  for (const frame of agents.flatMap((agent) => folds.get(agent)!.delegations)) {
    if (frame.event === "subagent_message_sent") {
      delegationOf(frame.data.workflow_id).reply = undefined;
    } else if (frame.event === "subagent_reply_received") {
      delegationOf(frame.data.workflow_id).reply = frame.data.outcome;
    } else if (frame.event === "subagent_stopped") {
      delegationOf(frame.data.workflow_id).stoppedByParent = true;
    } else if (frame.event === "subagent_stream_unavailable") {
      const record = delegationOf(frame.data.workflow_id);
      record.unavailable = true;
      record.reason = frame.data.reason;
      record.reasonCode = frame.data.reason_code;
    }
  }

  const scopedRoot =
    options.scopeWorkflowId != null ? agentByWorkflow.get(options.scopeWorkflowId) ?? null : null;

  const builtGraphs: AgentGraph[] = [];
  function buildNestedAgentGraph(
    agent: AgentGraphSource,
    seen = new Set<string>(),
    isTopLevel = agent.role !== "subagent",
    depth = 0
  ): AgentGraph {
    const nextSeen = new Set(seen);
    nextSeen.add(agent.workflowId);
    const childGraphs = (childrenByParent.get(agent.workflowId) ?? [])
      .filter((child) => !nextSeen.has(child.workflowId))
      .map((child) => buildNestedAgentGraph(child, nextSeen, false, depth + 1));
    const graph = folds.get(agent)!.render({
      ...agentGraphOptions(agent, options, isTopLevel),
      embeddedToolGraphs: childGraphs
    });
    const scoped = scopedGraph(agent, graph, 0, 0, delegations.get(agent.workflowId));
    const settled =
      !isTopLevel &&
      agent.role === "subagent" &&
      (Boolean(agent.stopped) || graph.status === "idle" || graph.status === "replied") &&
      childGraphs.every((child) => child.status === "idle" || child.status === "replied");
    /* The finished-calls filter decides the default. On, settled children collapse into
       compact cards while active ones stay open, and in compact one-level mode deeper
       descendants collapse too, so the canvas never explodes into Russian-doll boxes.
       Off, nothing collapses: the reader asked to see everything. Either way a subagent
       the reader opened or closed inline (expandedSubagents) keeps that choice. */
    const boundaryId = scopedId(agent.workflowId, "agent-runtime");
    const summaryCounts = folds.get(agent)!.summaryCounts(childGraphs.length);
    const scopedWithCounts: AgentGraph = summaryCounts
      ? {
          ...scoped,
          nodes: scoped.nodes.map((node) =>
            node.id === boundaryId
              ? { ...node, data: { ...node.data, summaryCounts } }
              : node
          )
        }
      : scoped;
    const expandOverride = options.expandedSubagents?.get(agent.workflowId);
    const collapseChild =
      !isTopLevel &&
      agent.role === "subagent" &&
      (expandOverride !== undefined
        ? !expandOverride
        : Boolean(options.focus) && (settled || (Boolean(options.compactSubagents) && depth > 1)));
    if (collapseChild) {
      const boundary = scopedWithCounts.nodes.find((item) => item.type === "agentWorkflow");
      if (boundary) {
        const hasCounts = summaryCounts != null;
        const activeTool = graph.nodes.find(
          (item) => item.id.startsWith("tool:") && item.data.state === "running"
        );
        const activeModel = graph.nodes.find(
          (item) =>
            (item.id === "model" || item.id.startsWith("mi:")) &&
            item.data.state === "running"
        );
        const activeChild = childGraphs.find((child) => child.status === "running");
        const activeChildTitle = activeChild?.nodes
          .find((item) => item.type === "agentWorkflow")
          ?.data.title.replace(/\s+subagent runtime$/i, "");
        const liveActivity =
          !agent.stopped && graph.status === "running"
            ? activeTool
              ? `Running ${activeTool.data.title}…`
              : activeModel
                ? `Calling ${activeModel.data.title}…`
                : activeChildTitle
                  ? `Delegating to ${activeChildTitle}…`
                  : hasCounts
                    ? undefined
                    : "Starting…"
            : undefined;
        const title = boundary.data.title.replace(/\s+subagent runtime$/i, "");
        const compactHeight = boundary.data.headerHeight ?? runtimeHeaderHeight;
        const compact: AgentGraph = {
          ...scopedWithCounts,
          nodes: [
            {
              ...boundary,
              data: {
                ...boundary.data,
                title,
                state: agent.stopped && boundary.data.state === "stopped" ? "done" : boundary.data.state,
                subtitle: liveActivity,
                summaryCounts,
                headerHeight: compactHeight,
                boundaryWidth: 360,
                boundaryHeight: compactHeight
              }
            }
          ],
          edges: []
        };
        builtGraphs.push(compact);
        return compact;
      }
    }
    builtGraphs.push(scopedWithCounts);
    return scopedWithCounts;
  }

  const roots = scopedRoot
    ? [scopedRoot]
    : agents.filter(
        (agent) =>
          agent.role === "parent" ||
          !agent.parentWorkflowId ||
          !agentByWorkflow.has(agent.parentWorkflowId)
      );
  const rootGraphs = roots.map((agent) => buildNestedAgentGraph(agent, new Set(), true));
  let nextX = 0;
  const positionedRoots = rootGraphs.map((graph) => {
    const bounds = graphBounds(graph);
    const positioned = offsetGraph(graph, nextX - bounds.minX, -bounds.minY);
    nextX += graphWidth(graph) + 95;
    return positioned;
  });
  /* Again, because nesting rewrites a boundary's size after its own graph was built. */
  const nodes = withKnownSizes(positionedRoots.flatMap((graph) => graph.nodes));
  const edges = positionedRoots.flatMap((graph) => graph.edges);

  return {
    nodes,
    edges,
    activeTurn: builtGraphs.find((graph) => graph.activeTurn != null)?.activeTurn ?? null,
    status: composeStatus(builtGraphs.map((graph) => graph.status)),
    failed: builtGraphs.some((graph) => graph.failed),
    usage: mergeCostSummaries(agents.map((agent) => folds.get(agent)!.usage())),
    callNames: mergeCallNames(builtGraphs.flatMap((graph) => graph.callNames)),
    foldTrail: builtGraphs.find((graph) => graph.foldTrail)?.foldTrail
  };
}
