<script lang="ts" module>
  import { createContext, getContext, setContext } from "svelte";
  import type { AgentNodeData } from "$lib/state/flowProjection";
  import { STATUS_TONES, type StatusKind } from "$lib/components/primitives/StatusChip.svelte";

  /** How a card asks the canvas to open its inspector; the canvas owns the dialog. */
  export const [getNodeOpener, setNodeOpener, hasNodeOpener] =
    createContext<(nodeId: string) => void>();

  /** How a card asks for its latest row in the Logs pane; the host owns the pane. */
  export const [getNodeLogViewer, setNodeLogViewer, hasNodeLogViewer] =
    createContext<(nodeId: string) => void>();

  const NAME_FILTER = Symbol("name-filter");
  const FOLD_DRILLER = Symbol("fold-driller");

  /** Open a folded card's calls as the canvas, the way a subagent's flow opens (AgentWorkflowNode). */
  export function setFoldDriller(drill: (path: readonly string[]) => void): void {
    setContext(FOLD_DRILLER, drill);
  }

  /** Hide or show one model or tool name across the graph, from a folded card's legend. */
  export function setNameFilterToggler(toggle: (name: string) => void): void {
    setContext(NAME_FILTER, toggle);
  }

  /**
   * Which chip a card wears, read off the words already on it.
   *
   * Exported for its test: this is a
   * pure decision with a lot of branches and no way to reach it from a rendered
   * node, because a node needs SvelteFlow's context to render at all.
   *
   * State first, tone second. The state string is what the card is saying right
   * now and the tone is only what kind of thing it is, so a running tool has to
   * beat a tool that is merely toned.
   */
  export function kindFromState(
    state: string,
    tone: AgentNodeData["tone"] | undefined
  ): StatusKind {
    const normalized = state.toLowerCase();
    if (normalized.includes("fail") || normalized.includes("error") || normalized.includes("denied")) {
      return "error";
    }
    if (normalized.includes("approval") || normalized.includes("pending") || normalized.includes("await")) {
      return "approval";
    }
    if (normalized.includes("queue") || normalized.includes("requested") || normalized.includes("dispatch")) {
      return "queued";
    }
    if (
      normalized.includes("done") ||
      normalized.includes("complete") ||
      normalized.includes("replied") ||
      normalized.includes("captured") ||
      normalized.includes("approved") ||
      normalized.includes("stopped")
    ) {
      return "complete";
    }
    if (normalized.includes("delegating")) return "delegating";
    if (normalized.includes("closed")) return "closed";
    if (normalized.includes("running") || normalized.includes("streaming")) {
      if (tone === "tool") return "tool";
      if (tone === "model") return "model";
      if (tone === "reasoning") return "reasoning";
      if (tone === "queue") return "queued";
      return "thinking";
    }
    if (tone === "tool") return "tool";
    if (tone === "model") return "model";
    if (tone === "reasoning") return "reasoning";
    if (tone === "approval") return "approval";
    if (tone === "queue") return "queued";
    if (tone === "error") return "error";
    /* Last, so a state string still outranks it. Without this a node toned done
       whose state says so in its own words — an Output card reading "available"
       — fell through to the neutral dot, which is the one chip that means
       nothing has happened yet. */
    if (tone === "done") return "complete";
    return "idle";
  }

  /** Where the result box scrolls when its text changes; null leaves the reader where they are. */
  export function resultScrollTop(
    element: { scrollHeight: number },
    streaming: boolean,
    following: boolean
  ): number | null {
    if (!streaming) return 0;
    return following ? element.scrollHeight : null;
  }
</script>

<script lang="ts">
  import {
    ArrowDownToLine,
    ArrowUpFromLine,
    ArrowUpRight,
    Bot,
    ChevronDown,
    ChevronRight,
    Cpu,
    ListTree,
    Maximize2,
    MessageSquareText,
    TextQuote,
    Wrench
  } from "@lucide/svelte";
  import { Handle, Position } from "@xyflow/svelte";
  import { drawnPart } from "$lib/components/chat/JsonReply.svelte";
  import MarkdownMessage from "$lib/components/chat/MarkdownMessage.svelte";
  import IconButton from "$lib/components/primitives/IconButton.svelte";
  import MetricStrip from "$lib/components/primitives/MetricStrip.svelte";
  import StateGlyph from "$lib/components/primitives/StateGlyph.svelte";
  import StatusChip from "$lib/components/primitives/StatusChip.svelte";
  import { formatTokens } from "$lib/cost/pricing";
  import { foldStatusOf, runRows, runShape, type FoldRun, type FoldTokens } from "$lib/state/foldRuns";
  import RunStrip, { type RunStripSegment } from "./RunStrip.svelte";

  interface Props {
    id: string;
    data: AgentNodeData;
    selected?: boolean;
    /** The size the layout gave the card, which flowProjection's handlesFor ends its edges by. */
    height?: number;
  }

  let { id, data, selected = false, height }: Props = $props();

  const openNode = hasNodeOpener() ? getNodeOpener() : null;
  const viewInLogs = hasNodeLogViewer() ? getNodeLogViewer() : null;

  let resultBody = $state<HTMLElement | null>(null);
  let thoughtOpenOverride = $state<boolean | null>(null);
  const thoughtOpen = $derived(thoughtOpenOverride ?? Boolean(data.thought?.streaming));
  const toggleName = getContext<((name: string) => void) | undefined>(NAME_FILTER);
  const drillFold = getContext<((path: readonly string[]) => void) | undefined>(FOLD_DRILLER);

  /* A strip segment opens its run (on a top-level fold) or its batch (on a drilled-in run); on a
     batch, whose segments are its calls, it opens the batch. */
  function rowPath(row: FoldRun): string[] | null {
    if (!data.drillPath) return null;
    if (!data.rowDrill) return [...data.drillPath];
    if (data.rowDrill === "run") return [...data.drillPath, `run:${row.key}`];
    return row.batch === undefined ? null : [...data.drillPath, `batch:${row.batch}`];
  }
  const legend = $derived(data.legend ?? []);
  const isParallel = $derived(legend.length > 0);
  const foldTotal = $derived(legend.reduce((sum, entry) => sum + entry.count, 0));
  const foldNoun = $derived(data.variant === "tool" ? "tool" : "model");
  /* One name titles the card; mixed ones are titled by their kind and list every name. */
  const parallelLabel = $derived(
    legend.length === 1 ? `${foldTotal} ${data.title} calls` : `${foldTotal} ${data.title.toLowerCase()}`
  );
  /* The order they ran in, as a strip: one segment per run. A card of one run has nothing to
     order, so it draws none. */
  const stripRows = $derived.by(() => {
    const rows = runRows(data.runs ?? []);
    return rows.length > 1 ? rows : [];
  });
  /* Wide enough to find and press: a run of one call still gets a real segment, a run of a
     hundred does not crowd out the rest. */
  const stripWeight = (calls: number) => 1 + Math.log2(calls);
  /* A segment names its model or tool when the name fits inside it, so the strip reads without a
     hover. By length rather than by measuring, like the title's tip. One name across the card is
     already its title, so nothing is labeled then. */
  const stripLabels = $derived.by(() => {
    const labels = new Map<string, string>();
    if (legend.length < 2 || stripRows.length === 0) return labels;
    const weights = stripRows.map((row) => stripWeight("hiddenCalls" in row ? row.hiddenCalls : row.ids.length));
    const total = weights.reduce((sum, weight) => sum + weight, 0);
    const room = (data.nodeWidth ?? 255) - 28 - 2 * (stripRows.length - 1);
    stripRows.forEach((row, index) => {
      if ("hiddenCalls" in row) return;
      if ((weights[index]! / total) * room >= row.name.length * 6 + 10) labels.set(row.key, row.name);
    });
    return labels;
  });
  /* What the strip draws: a segment per run in order, each saying what it holds on hover. */
  const rowSegments = $derived(
    stripRows.map((row, index): RunStripSegment => {
      if ("hiddenCalls" in row) {
        return {
          key: row.key,
          weight: stripWeight(row.hiddenCalls),
          status: "hidden",
          label: null,
          heading: `${row.hiddenCalls.toLocaleString()} hidden`,
          detail: row.names.join(", "),
          path: null
        };
      }
      const shape = runShape(row);
      return {
        key: row.key,
        weight: stripWeight(row.ids.length),
        status: foldStatusOf(row.state),
        label: stripLabels.get(row.key) ?? null,
        heading: `${index + 1}. ${row.name}${row.ids.length > 1 ? ` ×${row.ids.length}` : ""}${shape ? ` · ${shape}` : ""}`,
        detail: [tokenNote(row.tokens, true), row.ids.length === 1 ? row.ids[0]! : ""].filter(Boolean).join(" · "),
        path: rowPath(row)
      };
    })
  );
  /* Past 24 segments a strip is a barcode nobody can read or press (73 batches left 4px each), so
     neighbors merge, in order. A merged segment wears its most urgent status, so one failure
     still shows, says which runs or batches it holds, and opens the card. */
  const STRIP_MAX = 24;
  const statusRank: Record<RunStripSegment["status"], number> = { failed: 4, waiting: 3, running: 2, done: 1, hidden: 0 };
  const stripSegments = $derived.by((): RunStripSegment[] => {
    if (rowSegments.length <= STRIP_MAX) return rowSegments;
    const size = Math.ceil(rowSegments.length / STRIP_MAX);
    const noun = data.rowDrill === "batch" ? "Batches" : "Runs";
    const merged: RunStripSegment[] = [];
    for (let at = 0; at < rowSegments.length; at += size) {
      const group = rowSegments.slice(at, at + size);
      const calls = stripRows
        .slice(at, at + size)
        .reduce((sum, row) => sum + ("hiddenCalls" in row ? row.hiddenCalls : row.ids.length), 0);
      merged.push({
        key: group[0]!.key,
        weight: group.reduce((sum, segment) => sum + segment.weight, 0),
        status: group.reduce((worst, segment) => (statusRank[segment.status] > statusRank[worst] ? segment.status : worst), group[0]!.status),
        label: null,
        heading: `${noun} ${at + 1}–${at + group.length} · ${calls.toLocaleString()} calls`,
        detail: "",
        path: data.drillPath ? [...data.drillPath] : null
      });
    }
    return merged;
  });
  const compactTokens = new Intl.NumberFormat("en-US", { notation: "compact", maximumFractionDigits: 1 });

  /* Per row and per name only: providers count tokens differently, so nothing here adds names. */
  function tokenNote(tokens: FoldTokens | null, exact = false): string {
    if (!tokens) return "";
    if (tokens.unreported > 0 && tokens.input === 0 && tokens.output === 0) return "usage not reported";
    const floor = tokens.unreported > 0 ? "≥ " : "";
    if (exact) return `${floor}${formatTokens(tokens.input)} in · ${floor}${formatTokens(tokens.output)} out`;
    return `↓${floor}${compactTokens.format(tokens.input)} ↑${floor}${compactTokens.format(tokens.output)}`;
  }
  const metricsWithIcons = $derived(
    data.metrics?.map((metric) => {
      if (metric.icon) return metric;
      if (metric.label === "input") {
        return { ...metric, icon: ArrowDownToLine, hue: "--model" };
      }
      if (metric.label === "output") {
        return { ...metric, icon: ArrowUpFromLine, hue: "--text-2" };
      }
      return metric;
    }) ?? []
  );
  /**
   * Mirrors the replay transport's own following/pinned distinction rather than
   * inventing a second vocabulary for it. There, `following` is `viewIndex ===
   * total` — a fact about where the cursor IS, recomputed on every goTo, not a
   * mode anyone toggles. Here it is `scrollTop + clientHeight === scrollHeight`,
   * recomputed on every scroll, and arriving text is allowed to move the box
   * only while it holds. cursorAfterPublish() is the same decision one layer up:
   * following means tail the live edge, not following means someone scrolled
   * back to read something and must not be dragged off it.
   */
  /* Not reactive: a scroll must never re-run the effect below, or scrolling a finished
     reply would snap it back to its top. */
  let following = true;
  /* A fade on the edge that is hiding something, so the region reads as clipped
     rather than as mysteriously ending. Each edge separately: while following,
     the newest text is against the bottom and a fade there would dim the one
     line the reader is waiting for. */
  let clippedTop = $state(false);
  let clippedBottom = $state(false);

  function atEnd(element: HTMLElement): boolean {
    /* Two pixels of slack: line boxes land on fractional heights, so an exact
       comparison reports "not at the end" while sitting at the end. */
    return element.scrollHeight - element.scrollTop - element.clientHeight <= 2;
  }

  function syncEdges(element: HTMLElement): void {
    clippedTop = element.scrollTop > 2;
    clippedBottom = !atEnd(element);
  }

  function handleScroll(): void {
    const element = resultBody;
    if (!element) return;
    following = atEnd(element);
    syncEdges(element);
  }

  /* Jumped, never animated. This runs once per streamed delta — a smooth scroll
     that is restarted every few milliseconds never arrives, and reads as lag
     rather than as smoothness. Only a stream is tailed: a finished reply opens at
     its top, or a nested payload shows nothing but its closing braces. */
  $effect(() => {
    data.detail;
    const element = resultBody;
    if (!element) return;
    const top = resultScrollTop(element, streaming, following);
    if (top !== null) element.scrollTop = top;
    syncEdges(element);
  });

  function scriptFromDetail(detail: unknown): string | null {
    /* The substring test first: a megabyte reply would otherwise be parsed on every scrub step. */
    if (typeof detail !== "string" || !detail.includes('"script"')) return null;
    try {
      const parsed = JSON.parse(detail);
      if (typeof parsed?.script === "string") return parsed.script;
      if (typeof parsed?.payload?.script === "string") return parsed.payload.script;
    } catch {
      return null;
    }
    return null;
  }

  const nodeStyle = $derived(
    [
      typeof data.nodeWidth === "number" ? `width: ${data.nodeWidth}px;` : null,
      typeof data.nodeHeight === "number" ? `min-height: ${data.nodeHeight}px;` : null,
      /* Inline, so it beats the .container rule below: a Code Mode host reserves
         room for its script in the same number flowProjection lays out against. */
      typeof data.resultHeight === "number" ? `--result-height: ${data.resultHeight}px;` : null
    ]
      .filter(Boolean)
      .join(" ")
  );
  const detailScript = $derived(scriptFromDetail(data.detail));
  const statusKind = $derived(kindFromState(data.state, data.statusTone ?? data.tone));
  /* Present, not truthy. An empty reply is still a reply slot, and rendering the
     region only once text arrives is what made the card grow mid-turn. */
  const hasResult = $derived(typeof data.detail === "string");
  const hasBody = $derived(
    data.size === "container" ||
      Boolean(data.subtitle) ||
      isParallel ||
      hasResult ||
      metricsWithIcons.length > 0 ||
      Boolean(data.thought)
  );
  /* Same vocabulary kindFromState reads. Only the node the cursor is on tails
     its text, so a scrub never drags a card the reader is not looking at. */
  const running = $derived(/streaming|running/.test(data.state.toLowerCase()));
  /* Input is the reader's own words rather than a step: it leads with a message mark,
     not a status glyph, and its text is set to be read. */
  const prompt = $derived(data.variant === "prompt");
  const showKindIcon = $derived(
    !running &&
      statusKind !== "error" &&
      statusKind !== "stuck" &&
      statusKind !== "blocked" &&
      statusKind !== "approval"
  );
  /* Parallel fold keeps Cpu even while running — the group mark, like Bot on Subagent activity. */
  const showModelMark = $derived(data.variant === "model" && (showKindIcon || isParallel));
  const showToolMark = $derived(data.variant === "tool" && (showKindIcon || isParallel));
  const showSubagentMark = $derived(data.variant === "subagent" && showKindIcon);
  const streaming = $derived(data.active === true && running);
  /* A string, so an equal one stops here: a graph update that leaves this card's
     text alone never reaches MarkdownMessage's parse. */
  const drawnDetail = $derived(drawnPart(data.detail ?? "", streaming));
  /* By length rather than by measuring, so no card observes its own size: scale
     the tip cutoff with the card's reserved width so widened peer cards do not
     show redundant tooltips. */
  const titleCharBudget = $derived(
    typeof data.nodeWidth === "number" ? Math.max(18, Math.floor((data.nodeWidth - 110) / 7.5)) : 18
  );
  const titleTip = $derived(data.title.length > titleCharBudget ? data.title : undefined);
  /* A long title gives way in the middle, as MountTrees' names do: names sharing a prefix
     (a server, a provider path) differ at the end. */
  const titleParts = $derived.by(() => {
    const chars = [...data.title];
    return titleTip && chars.length > 28 ? [chars.slice(0, -14).join(""), chars.slice(-14).join("")] : [data.title, ""];
  });

  /* A hidden handle, drawn as a port in its edge's color only when an edge uses it. Placed by the
     layout's height, as the edge's end is, not the rendered one: a thought opened or still
     streaming grows the card, and a port at 50% of it slid off its edge. */
  function port(handle: string) {
    const color = data.ports?.[handle];
    const at =
      height == null || handle.endsWith("-top")
        ? undefined
        : handle.endsWith("-bottom")
          ? `top: ${height}px; bottom: auto`
          : `top: ${height / 2}px`;
    return {
      id: handle,
      class: color ? "node-handle port" : "node-handle",
      style: [at, color && `--port-color: ${color}`].filter(Boolean).join("; ") || undefined,
      isConnectable: false,
      "aria-hidden": true
    } as const;
  }
</script>

<div
  class={[
    "state-node",
    `status-${STATUS_TONES[statusKind]}`,
    data.size ?? "default",
    data.active && "active",
    selected && "selected",
    prompt && "prompt",
    !hasBody && "head-only",
    isParallel && "fold"
  ]}
  style={nodeStyle}
>
  <Handle {...port("target-left")} type="target" position={Position.Left} />
  <Handle {...port("target-top")} type="target" position={Position.Top} />
  <Handle {...port("target-bottom")} type="target" position={Position.Bottom} />
  {#if data.approvalPort}
    <Handle
      id="approval-out"
      class="node-handle approval-port tool-approval-port"
      type="source"
      position={Position.Left}
    />
  {/if}
  {#if data.approvalDecisionPort}
    <Handle
      id="approval-request-in"
      class="node-handle approval-port decision-approval-port"
      type="target"
      position={Position.Right}
    />
  {/if}
  <div class="head">
    <!-- The tip sits on the wrapper because the title clips its own overflow,
         and a tip is drawn with the element's pseudo-elements. -->
    <span class="title-wrap" data-tip={titleTip} data-tip-below>
      {#if prompt}
        <MessageSquareText class="prompt-mark" size={13} aria-hidden="true" />
      {:else if showModelMark}
        <Cpu class="model-mark" size={13} aria-hidden="true" />
      {:else if showToolMark}
        <Wrench class="tool-mark" size={13} aria-hidden="true" />
      {:else if showSubagentMark}
        <Bot class="subagent-mark" size={13} aria-hidden="true" />
      {:else}
        <StateGlyph kind={statusKind} {running} />
      {/if}
      <span class="title" dir="auto"><span class="title-stem">{titleParts[0]}</span>{#if titleParts[1]}<span class="title-tail">{titleParts[1]}</span>{/if}</span>
    </span>
    <span class="head-end">
      <StatusChip label={data.state} kind={statusKind} plain />
      {#if isParallel && data.drillPath && drillFold}
        {@const drillPath = data.drillPath}
        <button
          type="button"
          class="head-button nodrag nopan"
          aria-label={`Open ${parallelLabel} as the flow`}
          data-tip="Open these calls"
          data-tip-align="end"
          onpointerdown={(event) => event.stopPropagation()}
          onmousedown={(event) => event.stopPropagation()}
          onclick={(event) => {
            event.stopPropagation();
            drillFold(drillPath);
          }}
        >
          <ArrowUpRight size={13} aria-hidden="true" />
        </button>
      {/if}
    </span>
  </div>
  {#snippet cardActions()}
    <!-- On hover and keyboard focus, over the foot of the body (or the top-right band
         of a container card, above its embedded children): a fade, so the text under it
         gives way rather than being cut, and the two ways onward from a card. Not a click on
         the card: that opens the inspector too, so each press stops here. -->
    {#if openNode || viewInLogs}
      <div class="actions nodrag nopan">
        {#if openNode}
          <IconButton
            class="nodrag nopan"
            label={`Open ${data.title} details`}
            tip="Open details"
            onclick={(event) => {
              event.stopPropagation();
              openNode(id);
            }}
          >
            <Maximize2 size={14} />
          </IconButton>
        {/if}
        {#if viewInLogs}
          <IconButton
            class="nodrag nopan"
            label={`View ${data.title} in logs`}
            tip="View in logs"
            onclick={(event) => {
              event.stopPropagation();
              viewInLogs(id);
            }}
          >
            <ListTree size={14} />
          </IconButton>
        {/if}
      </div>
    {/if}
  {/snippet}

  {#if hasBody}
    <div class="body">
      {#if isParallel}
        {@const hiddenCalls = legend.filter((entry) => entry.hidden).reduce((sum, entry) => sum + entry.count, 0)}
        <span class="fold-count">
          <!-- The header's mark already says what these are; this says how they stand. -->
          <span class="fold-status" data-tip={parallelLabel} aria-label={parallelLabel}>
            {#each data.statusCounts ?? [] as entry (entry.status)}
              <span class={["fold-status-entry", entry.status]}>
                <StateGlyph
                  kind={entry.status === "done"
                    ? "complete"
                    : entry.status === "failed"
                      ? "error"
                      : entry.status === "waiting"
                        ? "queued"
                        : data.variant === "tool"
                          ? "tool"
                          : "model"}
                  running={entry.status === "running"}
                />
                <span>{entry.count.toLocaleString()} {entry.status}</span>
              </span>
            {/each}
          </span>
          {#if legend.length > 1}
            <span>{legend.length} {foldNoun}s</span>
          {/if}
          {#if hiddenCalls > 0}
            <span>{hiddenCalls.toLocaleString()} hidden</span>
          {/if}
        </span>
        {#if stripSegments.length}
          <RunStrip
            segments={stripSegments}
            variant={data.variant === "tool" ? "tool" : "model"}
            ariaLabel={`${parallelLabel}, in the order they ran`}
            onOpen={(path) => drillFold?.(path)}
          />
        {/if}
        {#if legend.length > 1 && !data.compact}
          <!-- Every name, never a "+N": each is the graph's name filter for that name. A settled
               fold leaves them to its strip, its drill-in and the filter menu. -->
          <div class="fold-legend" role="group" aria-label={foldNoun === "tool" ? "Tools on this card" : "Models on this card"}>
            {#each legend as entry (entry.name)}
              <button
                type="button"
                class="fold-name nodrag nopan"
                aria-pressed={!entry.hidden}
                aria-label={`${entry.hidden ? "Show" : "Hide"} ${entry.name}, ${entry.count} call${entry.count === 1 ? "" : "s"}`}
                data-tip={[`${entry.hidden ? "Show" : "Hide"} ${entry.name}`, tokenNote(entry.tokens, true)].filter(Boolean).join(" · ")}
                disabled={!toggleName}
                onpointerdown={(event) => event.stopPropagation()}
                onclick={(event) => {
                  event.stopPropagation();
                  toggleName?.(entry.name);
                }}
              >
                <span class="fold-name-text fade-end" dir="auto">{entry.name}</span>
                <span class="fold-name-count">{entry.count.toLocaleString()}</span>
              </button>
            {/each}
          </div>
        {/if}
      {/if}
      {#if data.subtitle}
        <span class="kind" dir="auto" data-tip={data.subtitle}>
          {#if prompt}<TextQuote size={11} aria-hidden="true" />{/if}
          <span class="kind-text fade-end">{data.subtitle}</span>
        </span>
      {/if}
      {#if hasResult}
        <div
          class={[
            "result",
            { code: detailScript != null, "clipped-top": clippedTop, "clipped-bottom": clippedBottom }
          ]}
        >
          {#if detailScript}
            <!-- svelte-ignore a11y_no_noninteractive_tabindex: a scroller a keyboard must reach -->
            <pre
              class="result-body code"
              data-language="python"
              tabindex="0"
              bind:this={resultBody}
              onscroll={handleScroll}
            ><code>{detailScript}</code></pre>
          {:else if data.detail}
            <!-- svelte-ignore a11y_no_noninteractive_tabindex: a scroller a keyboard must reach -->
            <div
              class={["result-body", { markdown: data.markdown }]}
              dir="auto"
              tabindex="0"
              role="group"
              aria-label={`${data.title} result`}
              bind:this={resultBody}
              onscroll={handleScroll}
            >{#if data.markdown}<MarkdownMessage text={drawnDetail} streaming={running} />{:else}{drawnDetail}{/if}</div>
          {:else}
            <p class="result-empty">{running ? "Waiting for output…" : "No result yet"}</p>
          {/if}
        </div>
      {/if}
      {#if metricsWithIcons.length}
        <MetricStrip metrics={metricsWithIcons} dense bare />
      {/if}
      {#if data.thought}
        <div class="thought-disclosure nodrag nopan">
          <button
            type="button"
            class="thought-toggle nodrag nopan"
            aria-expanded={thoughtOpen}
            onclick={(event) => {
              event.stopPropagation();
              thoughtOpenOverride = !thoughtOpen;
            }}
          >
            {#if thoughtOpen}
              <ChevronDown size={12} aria-hidden="true" />
            {:else}
              <ChevronRight size={12} aria-hidden="true" />
            {/if}
            <span class="thought-label">{data.thought.label}</span>
          </button>
          {#if thoughtOpen}
            <div class="thought-body" dir="auto">
              <MarkdownMessage text={data.thought.text} streaming={Boolean(data.thought.streaming)} />
            </div>
          {/if}
        </div>
      {/if}
      {@render cardActions()}
    </div>
  {:else}
    {@render cardActions()}
  {/if}
  <Handle {...port("source-right")} type="source" position={Position.Right} />
  <Handle {...port("source-top")} type="source" position={Position.Top} />
  <Handle {...port("source-bottom")} type="source" position={Position.Bottom} />
</div>

<style>
  /* A column whose height flowProjection reserves (the node box, and min-height
     inline), so the body flexes into whatever the header and tag leave rather
     than sizing to its text — the card must not grow as a reply streams in.
     It fills the node box, because that box is where xyflow puts its ports. */
  .state-node {
    --status-color: var(--text-3);
    /* The card's own tone tints the whole tray, over IO's neutral surface, so the colour
       is the card's and the material is the system's. The body is raised over it. */
    --card-tint: color-mix(in srgb, var(--status-color) 12%, transparent);
    --card-border: color-mix(in srgb, var(--status-color) 34%, var(--color-border-primary));
    --result-bg: var(--color-surface-primary);
    position: relative;
    display: flex;
    flex-direction: column;
    width: 230px;
    min-height: 100%;
    border: 1px solid var(--card-border);
    border-radius: var(--radius-card);
    background:
      linear-gradient(var(--card-tint), var(--card-tint)),
      var(--color-surface-secondary);
    color: var(--text-1);
    box-shadow: var(--shadow-card-lift);
  }

  /* Nothing has happened to it yet: no hue to lend, so IO's own neutrals. */
  .state-node.status-neutral {
    --card-tint: transparent;
    --card-border: var(--color-border-primary);
  }

  .status-neutral { --status-color: var(--text-3); }
  .status-accent { --status-color: var(--accent); }
  .status-model { --status-color: var(--model); }
  .status-reasoning { --status-color: var(--reasoning); }
  .status-tool { --status-color: var(--tool); }
  .status-queue { --status-color: var(--queue); }
  .status-retry { --status-color: var(--retry); }
  .status-success { --status-color: var(--success); }
  .status-error { --status-color: var(--error); }
  .status-live { --status-color: var(--live); }

  /* The state lives in the band, so the word on it needs no box of its own. */
  .head {
    flex: 0 0 auto;
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: var(--gap-md);
    min-width: 0;
    height: 32px;
    padding: 0 var(--gap-md) 0 var(--gap-lg);
  }

  /* A status is a closed vocabulary, and one clipped character makes it ambiguous:
     "AWAITIN…" reads as either `awaiting` or `awaiting approval`. So the word
     does not shrink and the title yields instead. The cap only catches the
     free-form subagent state ("fn → turn n"); see replyState in flowProjection. */
  .head :global(.chip) {
    flex: 0 0 auto;
    max-width: 128px;
  }

  .head-end {
    flex: 0 0 auto;
    display: inline-flex;
    align-items: center;
    gap: var(--gap-xs);
  }

  .title-wrap {
    min-width: 0;
    display: inline-flex;
    align-items: center;
    gap: var(--gap-sm);
  }

  /* Flex centers a line box, whose middle sits above the letters: about a tenth of the font size
     above the point midway between lowercase and capital centers. Moved down by that much, a mark
     beside words centers on them. Digits stand as tall as capitals, so a mark beside a bare
     number needs none. */
  .title-wrap > :global(:first-child:not(.title)),
  .fold-status-entry > :global(.state-glyph) {
    translate: 0 0.1em;
  }

  .title-wrap {
    font-size: var(--font-xl);
  }

  .title {
    display: flex;
    min-width: 0;
    overflow: hidden;
    font-size: var(--font-xl);
    font-weight: 500;
    white-space: nowrap;
  }

  .title-stem {
    min-width: 0;
    overflow: hidden;
    text-overflow: ellipsis;
  }

  .title-tail {
    flex: none;
  }

  /* Same cues the transcript spends on the playhead row: the hairline
     brightens and the band takes a fuller wash. */
  .state-node.active {
    --card-tint: color-mix(in srgb, var(--status-color) 22%, transparent);
    --card-border: color-mix(in srgb, var(--status-color) 62%, var(--color-border-tertiary));
  }

  .state-node.status-neutral.active {
    --card-tint: transparent;
    --card-border: var(--color-border-tertiary);
  }

  /* Input wears IO's own status overlays rather than the run's tones: accent while a
     message waits (queue has no IO hue; accent is nearest), danger on error. */
  .state-node.prompt.status-queue {
    --card-tint: var(--color-surface-overlay-accent);
    --card-border: var(--color-border-accent);
  }

  .state-node.prompt.status-error {
    --card-tint: var(--color-surface-overlay-danger);
    --card-border: var(--color-border-danger);
  }

  .head :global(.prompt-mark) {
    flex: none;
    color: var(--color-content-tertiary);
  }

  .state-node.prompt .title {
    color: var(--color-content-secondary);
  }

  /* Chip's active recipe, not a bright outline: selection follows every click,
     so it has to sit quietly once the inspector closes. Keyboard focus keeps
     the app's ring, offset outward (AgentStateFlow), so the two never merge. */
  .state-node.selected {
    border-color: color-mix(in srgb, var(--accent) 60%, var(--border));
    box-shadow:
      0 0 0 1px color-mix(in srgb, var(--accent) 35%, transparent),
      var(--shadow-card-lift);
  }

  .state-node.large {
    width: 255px;
  }

  /* A container's own body has to fit above the children laid out inside it.
     A Code Mode host overrides --result-height inline with the height
     flowProjection reserved for its script. */
  /* No lift under a box that size: it is a frame the cards inside it sit on. */
  .state-node.container {
    --result-height: 26px;
    box-shadow: none;
  }

  .body {
    position: relative;
    flex: 1 1 auto;
    min-height: 0;
    display: flex;
    flex-direction: column;
    gap: var(--gap-md);
    /* Raised over the tray, flush with its sides and foot, so its edge reads as the
       tray's lower lip rather than a box inside a box. */
    margin: 0 -1px -1px;
    padding: var(--gap-lg);
    border: 1px solid var(--card-border);
    border-radius: var(--radius-card-inner);
    background: var(--color-surface-primary);
  }

  /* A label, so no box, and not the uppercase label recipe: this is often a
     model id, which is case-sensitive. One line, always — anything above the
     preview that could wrap would outgrow the height flowProjection reserved. */
  .kind {
    flex: 0 0 auto;
    align-self: flex-start;
    min-width: 0;
    max-width: 100%;
    display: inline-flex;
    align-items: center;
    gap: var(--gap-xs);
    padding: var(--gap-2xs) var(--gap-md);
    border: 1px solid var(--color-border-primary);
    border-radius: var(--radius-pill);
    background: var(--color-surface-overlay-secondary);
    color: var(--color-content-secondary);
    font-size: var(--font-sm);
    white-space: nowrap;
  }

  .kind-text {
    min-width: 0;
  }

  /* One line; past its width the name and hidden counts give way before the statuses do. */
  .fold-count {
    min-width: 0;
    display: flex;
    align-items: center;
    gap: var(--gap-md);
    overflow: hidden;
    color: var(--color-content-tertiary);
    font-size: var(--font-sm);
    white-space: nowrap;
  }

  .fold-status {
    flex: none;
    display: inline-flex;
    align-items: center;
    gap: var(--gap-md);
  }

  .fold-status-entry {
    display: inline-flex;
    align-items: center;
    gap: 4px;
    color: var(--color-content-secondary);
    font-variant-numeric: tabular-nums;
  }

  .fold-status-entry.failed {
    color: var(--color-content-primary);
    font-weight: 500;
  }

  /* Wraps rather than cutting to a "+N": every name stays findable. flowProjection's
     legendLines reserves the lines by the same chip recipe. */
  .fold-legend {
    display: flex;
    flex-wrap: wrap;
    gap: 4px;
    min-width: 0;
  }

  .fold-name {
    min-width: 0;
    max-width: 100%;
    height: 22px;
    display: inline-flex;
    align-items: center;
    gap: var(--gap-xs);
    padding: 0 var(--gap-md);
    border: 1px solid var(--color-border-primary);
    border-radius: var(--radius-pill);
    background: var(--color-surface-overlay-secondary);
    color: var(--color-content-primary);
    font-size: var(--font-sm);
    cursor: pointer;
  }

  .fold-name:disabled {
    cursor: default;
  }

  .fold-name[aria-pressed="false"] {
    border-style: dashed;
    background: transparent;
    color: var(--color-content-tertiary);
    text-decoration: line-through;
  }

  .fold-name:focus-visible {
    outline: 2px solid var(--accent);
    outline-offset: 1px;
  }

  .fold-name-text {
    min-width: 0;
  }

  .fold-name-count {
    flex: none;
    color: var(--color-content-secondary);
    font-variant-numeric: tabular-nums;
  }

  /* A bar, not rows: State Flow shows how the calls ran, the Logs pane reads them out. */

  .head-end :global(.head-button) {
    flex: none;
  }

  /* The message is the point of the card, so it is set as text to be read. */
  .state-node.prompt .result-body {
    color: var(--color-content-primary);
    font-size: var(--font-lg);
    line-height: 1.45;
  }

  /* Zero-sized, min-size included: xyflow's 5px minimum centered the handle on
     the border, which ended every edge 2.5px short of the card. The -0.5px
     margin is half the card's border, so the edge ends on the border's midline.
     flowProjection's handlesFor hands xyflow these same boxes, so change both. */
  :global(.node-handle) {
    width: 0;
    height: 0;
    min-width: 0;
    min-height: 0;
    margin: -0.5px;
    border: 0;
    opacity: 0;
    pointer-events: none;
  }

  /* One status pixel, square like every pip, centered on the edge's end. */
  :global(.node-handle.port) {
    opacity: 1;
  }

  /* The flow colors mix toward the translucent --border-strong, so the port is
     laid over the canvas: the same color its edge shows, but solid, so the card
     border and the edge underneath do not show through it. */
  :global(.node-handle.port::before) {
    content: "";
    position: absolute;
    inset: calc(var(--pip) / -2);
    background: linear-gradient(var(--port-color), var(--port-color)), var(--flow-canvas);
  }

  :global(.node-handle.approval-port) {
    width: 9px;
    height: 9px;
    border: 1px solid color-mix(in srgb, var(--live) 76%, var(--text-1) 10%);
    background: var(--live);
    box-shadow: 0 0 0 3px color-mix(in srgb, var(--live) 24%, transparent);
    opacity: 1;
  }

  :global(.node-handle.tool-approval-port) {
    top: 72px;
  }

  /**
   * Flexed into the reserved height, never sized by its text, and not animated:
   * the graph re-renders on every streamed delta, and a region that grew with
   * its text moved the node under the cursor hundreds of times a turn. The
   * overflow scrolls and the fades say it is clipped; the full text is one
   * click away in the inspector.
   */
  .result {
    position: relative;
    flex: 1 1 0;
    min-height: 0;
    display: flex;
    flex-direction: column;
  }

  .state-node.container .result {
    flex: 0 0 var(--result-height);
  }

  .result-body {
    flex: 1 1 0;
    min-height: 0;
    margin: 0;
    overflow-x: hidden;
    overflow-y: auto;
    color: var(--text-2);
    font-size: var(--font-sm);
    line-height: 1.4;
    white-space: pre-wrap;
    overflow-wrap: anywhere;
    overscroll-behavior: contain;
  }

  /* The chat's renderer at the card's density: headings at body size, tight
     blocks, and fences without the copy strip, which the inspector carries. */
  .result-body.markdown {
    --markdown-block-gap: 4px;
    --markdown-list-gap: 1px;
    --markdown-body-size: var(--font-sm);
    --markdown-body-line-height: 1.4;
    --markdown-heading-size: var(--font-sm);
    --markdown-heading-line-height: 1.4;
    /* A thumbnail inside the reserved height; the full image is one click away. */
    --image-max-height: 64px;
    white-space: normal;
  }

  .result :global(.markdown-message ul),
  .result :global(.markdown-message ol) {
    padding-left: 0;
    padding-inline-start: 16px;
  }

  .result :global(.markdown-message code) {
    font-size: inherit;
  }

  .result :global(.markdown-message .md-code-head) {
    display: none;
  }

  /* The card is the one scroller; a fence still streaming is not capped into a second. */
  .result :global(.markdown-message pre.md-code-block) {
    max-height: none;
    padding: var(--gap-sm);
  }

  .result :global(.markdown-message table) {
    min-width: 360px;
    font-size: inherit;
  }

  .result :global(.markdown-message th),
  .result :global(.markdown-message td) {
    padding: 3px 6px;
  }

  .result-body:focus-visible {
    outline: 2px solid var(--focus-ring);
    outline-offset: 2px;
  }

  .result-empty {
    margin: 0;
    color: var(--text-4);
    font-size: var(--font-sm);
  }

  /* Only on the edge that is actually hiding something — see clippedTop/clippedBottom. */
  .result::before,
  .result::after {
    content: "";
    position: absolute;
    right: 0;
    left: 0;
    height: 20px;
    opacity: 0;
    pointer-events: none;
  }

  .result::before {
    top: 0;
    background: linear-gradient(to bottom, var(--result-bg), transparent);
  }

  .result::after {
    bottom: 0;
    background: linear-gradient(to top, var(--result-bg), transparent);
  }

  .result.clipped-top::before,
  .result.clipped-bottom::after {
    opacity: 1;
  }

  /* app.css owns how a code block looks, box included; this only keeps it to
     the region's height and pins the language tag to the wrapper, because a
     tag inside the scroller scrolls away. */
  .result.code {
    --result-bg: var(--code-block-bg);
  }

  .result.code::before {
    top: 1px;
  }

  .result.code::after {
    bottom: 1px;
  }

  .result-body.code {
    padding: var(--gap-sm);
    border: 1px solid var(--code-block-border);
    background: var(--code-block-bg);
    color: var(--code-block-text);
    box-shadow: var(--code-block-shadow);
    font-family: var(--font-mono);
    line-height: 1.55;
    tab-size: 2;
    white-space: pre;
    overflow-wrap: normal;
    overflow-x: auto;
  }

  .result-body.code::before {
    position: absolute;
    top: 0;
    right: 0;
  }

  .result-body code {
    display: block;
    font: inherit;
  }

  /* Revealed where the reader is: on hover, or when the card or its button has
     keyboard focus. A touch screen has no hover to reveal it with. */
  /* Over the body's foot rather than below it, so it costs the card no height and moves
     nothing in the layout. Translucent all the way down: a short card is mostly footer,
     and a solid foot buried the very text it was hovering over. */
  .actions {
    position: absolute;
    right: 0;
    bottom: 0;
    left: 0;
    z-index: 2;
    display: flex;
    justify-content: flex-end;
    gap: var(--gap-xs);
    /* The top padding is the fade's run-up: room for the gradient to go clear. */
    padding: 28px var(--gap-md) var(--gap-md);
    border-radius: 0 0 var(--radius-card-inner) var(--radius-card-inner);
    background: linear-gradient(
      to top,
      color-mix(in srgb, var(--color-surface-primary) 70%, transparent) 30%,
      color-mix(in srgb, var(--color-surface-primary) 35%, transparent) 70%,
      transparent
    );
    opacity: 0;
    pointer-events: none;
    transition: opacity var(--duration-fast) var(--ease-out);
  }

  /* Embedded child nodes sit over the lower body of a container card at a higher
     z-index, so anchor hover actions to the unobstructed top-right band beside the tag. */
  .state-node.container .actions {
    top: var(--gap-md);
    right: var(--gap-md);
    bottom: auto;
    left: auto;
    padding: 0;
    border-radius: 0;
    background: none;
  }

  /* A header-only running card has no body tray, so anchor hover actions over the
     right end of the header and fade out the status word while actions are shown. */
  .state-node.head-only .actions {
    top: 50%;
    right: var(--gap-xs);
    bottom: auto;
    left: auto;
    transform: translateY(-50%);
    padding: 0 0 0 18px;
    border-radius: 0 var(--radius-card) var(--radius-card) 0;
    background: none;
  }

  .state-node.head-only:hover .head :global(.chip),
  .state-node.head-only:focus-within .head :global(.chip),
  :global(.svelte-flow__node:focus-visible) .state-node.head-only .head :global(.chip),
  :global(.svelte-flow__node.selected) .state-node.head-only .head :global(.chip) {
    opacity: 0;
  }

  /* A folded card's foot is its run strip, which the usual tray would cover and block, and its
     header carries the status a live fold must keep showing. So the tray sits at the end of the
     status line, over its least telling part (the name count), faded in from the card. */
  .state-node.fold .actions {
    top: 6px;
    right: var(--gap-md);
    bottom: auto;
    left: auto;
    padding: 0 0 0 24px;
    border-radius: 0;
    background: linear-gradient(to left, var(--color-surface-primary) 70%, transparent);
  }

  .state-node:hover .actions,
  .state-node:focus-within .actions,
  :global(.svelte-flow__node:focus-visible) .actions,
  :global(.svelte-flow__node.selected) .actions {
    opacity: 1;
  }

  .state-node:hover .actions :global(button),
  .state-node:focus-within .actions :global(button),
  :global(.svelte-flow__node:focus-visible) .actions :global(button),
  :global(.svelte-flow__node.selected) .actions :global(button) {
    pointer-events: auto;
  }

  @media (hover: none) {
    .actions {
      opacity: 1;
    }

    .actions :global(button) {
      pointer-events: auto;
    }
  }

  @media (prefers-reduced-motion: reduce) {
    .actions {
      transition: none;
    }
  }

  .title-wrap :global(.model-mark) {
    flex: 0 0 auto;
    color: var(--model);
  }

  .title-wrap :global(.tool-mark) {
    flex: 0 0 auto;
    color: var(--tool);
  }

  .title-wrap :global(.subagent-mark) {
    flex: 0 0 auto;
    color: var(--accent);
  }

  /* Ruled off from a result or usage above it; first in the body, a running call with nothing
     reported yet, it has nothing to be ruled off from. */
  .thought-disclosure:not(:first-child) {
    border-top: 1px solid var(--color-border-primary);
    padding-top: var(--gap-sm);
  }

  .thought-toggle {
    display: inline-flex;
    align-items: center;
    gap: var(--gap-xs);
    max-width: 100%;
    min-height: 24px;
    margin: -2px -4px;
    padding: 2px 4px;
    border: 0;
    border-radius: var(--radius-xs);
    background: transparent;
    color: var(--reasoning);
    font: inherit;
    font-size: var(--font-sm);
    font-weight: 500;
    text-align: left;
    cursor: pointer;
  }

  .thought-toggle:hover {
    color: var(--color-content-primary);
  }

  .thought-toggle:focus-visible {
    outline: 2px solid var(--focus-ring);
    outline-offset: 2px;
  }

  .thought-label {
    min-width: 0;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }

  .thought-body {
    --markdown-block-gap: 4px;
    --markdown-list-gap: 1px;
    margin-top: var(--gap-sm);
    max-height: 120px;
    overflow-y: auto;
    color: var(--color-content-secondary);
    font-size: var(--font-sm);
    line-height: 1.4;
    overflow-wrap: anywhere;
    overscroll-behavior: contain;
  }
</style>
