<script module lang="ts">
  import { getContext, setContext } from "svelte";

  const WORKFLOW_DRILLER = Symbol("workflow-driller");

  export interface WorkflowDriller {
    drill: (workflowId: string) => void;
    toggleExpand?: (workflowId: string, expanded: boolean) => void;
    currentScope: () => string | null;
  }

  export function setWorkflowDriller(driller: WorkflowDriller): void {
    setContext(WORKFLOW_DRILLER, driller);
  }
</script>

<script lang="ts">
  import { ArrowUpRight, Bot, ChevronDown, ChevronRight, Cpu, Wrench } from "@lucide/svelte";
  import { Handle, Position } from "@xyflow/svelte";
  import { markdownToText } from "$lib/components/chat/MarkdownMessage.svelte";
  import type { AgentNodeData } from "$lib/state/flowProjection";
  import { kindFromState } from "$lib/components/flow/AgentStateNode.svelte";
  import IconButton from "$lib/components/primitives/IconButton.svelte";
  import StateGlyph from "$lib/components/primitives/StateGlyph.svelte";
  import StatusChip, {
    STATUS_TONES,
    type StatusKind
  } from "$lib/components/primitives/StatusChip.svelte";

  interface Props {
    data: AgentNodeData;
  }

  let { data }: Props = $props();

  const driller = getContext<WorkflowDriller | undefined>(WORKFLOW_DRILLER);

  const headerHeight = $derived(
    typeof data.headerHeight === "number" ? `${data.headerHeight}px` : undefined
  );
  const hasBody = $derived(
    typeof data.boundaryHeight !== "number" ||
      data.boundaryHeight > (typeof data.headerHeight === "number" ? data.headerHeight : 88) + 2
  );
  const interfaces = $derived(
    Array.isArray(data.interfaces) ? data.interfaces : []
  );
  const visibleInterfaces = $derived(interfaces.slice(0, 2));
  const hiddenInterfaces = $derived(interfaces.slice(visibleInterfaces.length));
  const hiddenInterfaceTitle = $derived(
    hiddenInterfaces
      .map((item) => item.description ? `${item.name}: ${markdownToText(item.description)}` : item.name)
      .join("\n")
  );
  const runtimeRole = $derived(
    data.runtimeRole === "subagent" ? "subagent" : "parent"
  );
  /* The cards' own reading, so a boundary, its inspector chip and its minimap mark agree.
     A running subagent is its parent delegating, not thinking. */
  const cardKind = $derived(kindFromState(data.state, data.tone));
  const statusKind: StatusKind = $derived(
    runtimeRole === "subagent" && cardKind === "thinking" ? "delegating" : cardKind
  );
  const running = $derived(statusKind === "thinking" || statusKind === "delegating");
  /* Measured by length, not layout; see the same call in AgentStateNode. */
  const titleTip = $derived(data.title.length > 40 ? data.title : undefined);
  const portTop = $derived(typeof data.portY === "number" ? `${data.portY}px` : "50%");
  const summaryCounts = $derived(data.summaryCounts);
  /* Settled subagent cards inside Subagent activity omit a leading glyph so the
     container's Bot icon announces the group once; active/error/approval states
     still surface their status glyph. */
  const showLeadingGlyph = $derived(
    runtimeRole !== "subagent" ||
      running ||
      statusKind === "error" ||
      statusKind === "stuck" ||
      statusKind === "blocked" ||
      statusKind === "approval"
  );
  const drillWorkflowId = $derived(
    runtimeRole === "subagent" &&
      typeof data.workflowId === "string" &&
      data.workflowId.length > 0 &&
      driller != null &&
      driller.currentScope() !== data.workflowId
      ? data.workflowId
      : null
  );
</script>

<div
  class={[
    "workflow-boundary",
    runtimeRole,
    `status-${STATUS_TONES[statusKind]}`,
    !hasBody && drillWorkflowId && "drillable-compact"
  ]}
>
  <Handle id="target-top" class="workflow-handle" type="target" position={Position.Top} />
  <Handle
    id="target-left"
    class="workflow-handle"
    type="target"
    position={Position.Left}
    style="top: {portTop}"
  />
  <div class="workflow-head" style:min-height={headerHeight}>
    <div class="workflow-title-group">
      <span class="workflow-title-row" data-tip={titleTip} data-tip-below>
        {#if showLeadingGlyph}
          <StateGlyph kind={statusKind} {running} />
        {:else if runtimeRole === "subagent" && hasBody}
          <Bot class="subagent-mark" size={14} aria-hidden="true" />
        {/if}
        <span class="workflow-title" dir="auto">{data.title}</span>
      </span>
      {#if data.reason}
        <!-- Shown, not a tip, which a keyboard or touch cannot reach. Two lines is what
             runtimeReasonHeight in flowProjection reserves; the inspector has it in full. -->
        <span class="workflow-reason" dir="auto">{markdownToText(data.reason)}</span>
      {/if}
      {#if visibleInterfaces.length}
        <div class="interfaces">
          <span class="kicker">accepts</span>
          {#each visibleInterfaces as item (item)}
            <code class="handler" data-tip={markdownToText(item.description) || undefined}>{item.name}</code>
          {/each}
          {#if hiddenInterfaces.length > 0}
            <span class="handler more" data-tip={hiddenInterfaceTitle}>+{hiddenInterfaces.length}</span>
          {/if}
        </div>
      {/if}
      {#if summaryCounts || data.subtitle}
        <div class="workflow-meta">
          {#if summaryCounts}
            <div class="workflow-counts">
              {#if summaryCounts.models > 0}
                <span
                  class="count-chip count-model"
                  data-tip={`${summaryCounts.models} model call${summaryCounts.models === 1 ? "" : "s"}`}
                  data-tip-below
                >
                  <Cpu size={12} aria-hidden="true" />
                  <span>{summaryCounts.models}</span>
                </span>
              {/if}
              {#if summaryCounts.tools > 0}
                <span
                  class="count-chip count-tool"
                  data-tip={`${summaryCounts.tools} tool call${summaryCounts.tools === 1 ? "" : "s"}`}
                  data-tip-below
                >
                  <Wrench size={12} aria-hidden="true" />
                  <span>{summaryCounts.tools}</span>
                </span>
              {/if}
              {#if summaryCounts.subagents > 0}
                <span
                  class="count-chip count-subagent"
                  data-tip={`${summaryCounts.subagents} nested subagent${summaryCounts.subagents === 1 ? "" : "s"}`}
                  data-tip-below
                >
                  <Bot size={12} aria-hidden="true" />
                  <span>{summaryCounts.subagents}</span>
                </span>
              {/if}
            </div>
          {/if}
          {#if data.subtitle}
            <span class="workflow-subtitle" dir="auto">{data.subtitle}</span>
          {/if}
        </div>
      {/if}
    </div>
    <span class="workflow-status">
      <StatusChip label={data.state} kind={statusKind} plain />
    </span>
    {#if drillWorkflowId && driller}
      <div class="workflow-actions nodrag nopan">
        {#if driller.toggleExpand}
          <IconButton
            class="nodrag nopan"
            label={hasBody ? `Collapse ${data.title}` : `Expand ${data.title} inline`}
            tip={hasBody ? "Collapse subagent" : "Expand inline"}
            onclick={(event) => {
              event.stopPropagation();
              driller.toggleExpand?.(drillWorkflowId, !hasBody);
            }}
          >
            {#if hasBody}
              <ChevronDown size={14} />
            {:else}
              <ChevronRight size={14} />
            {/if}
          </IconButton>
        {/if}
        <IconButton
          class="nodrag nopan"
          label={`Open ${data.title} flow`}
          tip="Open subagent flow"
          onclick={(event) => {
            event.stopPropagation();
            driller.drill(drillWorkflowId);
          }}
        >
          <ArrowUpRight size={14} />
        </IconButton>
      </div>
    {/if}
  </div>
  <!-- The raised floor the runtime's cards stand on (they are separate nodes, laid over it). -->
  {#if hasBody}<div class="workflow-body"></div>{/if}
  <Handle
    id="source-right"
    class="workflow-handle"
    type="source"
    position={Position.Right}
    style="top: {portTop}"
  />
  <Handle id="source-bottom" class="workflow-handle" type="source" position={Position.Bottom} />
</div>

<style>
  /* The node box flowProjection sizes from boundaryWidth/boundaryHeight. Rounded like the
     cards it holds (see --radius-card in app.css), and coloured the same way: the runtime's
     tone tints the head and the hairline. No lift — it is the ground the cards stand on. */
  .workflow-boundary {
    --status-color: var(--accent);
    --frame-border: color-mix(in srgb, var(--status-color) 34%, var(--color-border-primary));
    width: 100%;
    height: 100%;
    /* Takes the pointer, so hovering a subagent's frame is not hovering the Subagent activity
       card under it: that card's footer would come up over the frame, as if it were the frame's. */
    pointer-events: auto;
    display: flex;
    flex-direction: column;
    border: 1px solid var(--frame-border);
    border-radius: var(--radius-card);
    /* No more than 8%: --text-3 on a 12% green band measured 4.36:1. */
    background: color-mix(in srgb, var(--status-color) 8%, var(--surface-1));
  }

  /* A subagent's frame sits on a card's body rather than the canvas, so it takes a
     little less tint to read as one step further in. */
  .workflow-boundary.subagent {
    background: color-mix(in srgb, var(--status-color) 6%, var(--surface-1));
  }

  /* The raised floor, flush with the frame's sides and foot like a card's body. */
  .workflow-body {
    flex: 1 1 auto;
    min-height: 0;
    margin: 0 -1px -1px;
    border: 1px solid var(--frame-border);
    border-radius: var(--radius-card-inner);
    background: var(--color-surface-primary);
  }

  .status-neutral { --status-color: var(--text-3); }
  .status-accent { --status-color: var(--accent); }
  .status-reasoning { --status-color: var(--reasoning); }
  .status-success { --status-color: var(--success); }
  .status-error { --status-color: var(--error); }
  .status-live { --status-color: var(--live); }

  /* Zero-sized for the same reason as AgentStateNode's .node-handle, on the node box and
     pulled out by 1px. flowProjection's handlesFor mirrors this, so change both. */
  :global(.workflow-handle) {
    width: 0;
    height: 0;
    min-width: 0;
    min-height: 0;
    margin: -1px;
    border: 0;
    opacity: 0;
    pointer-events: none;
  }

  /* Held at the height flowProjection reserves (runtimeHeaderHeight): the runtime's
     cards are laid out from that number, not from this box. */
  .workflow-head {
    position: relative;
    flex: none;
    min-height: 88px;
    display: flex;
    align-items: flex-start;
    justify-content: space-between;
    gap: var(--gap-lg);
    padding: var(--gap-lg) var(--gap-lg) var(--gap-md);
    color: var(--color-content-primary);
    font-size: var(--font-md);
  }

  .workflow-title-group {
    min-width: 0;
    display: flex;
    flex: 1;
    flex-direction: column;
    gap: 6px;
  }

  .workflow-title-row {
    min-width: 0;
    display: inline-flex;
    align-items: center;
    gap: var(--gap-sm);
    pointer-events: auto;
  }

  /* A mark beside words sits a tenth of the font size low, to center on the letters rather than
     the line box (AgentStateNode's title-wrap explains the number). */
  .workflow-title-row > :global(:first-child:not(.workflow-title)) {
    translate: 0 0.1em;
  }

  .workflow-title-row {
    font-size: var(--font-xl);
  }

  .workflow-title-row :global(.subagent-mark) {
    flex: 0 0 auto;
    color: var(--accent);
  }

  .workflow-title {
    overflow: hidden;
    font-size: var(--font-xl);
    font-weight: 500;
    text-overflow: ellipsis;
    white-space: nowrap;
  }

  .workflow-reason {
    display: -webkit-box;
    overflow: hidden;
    color: var(--text-3);
    font-size: var(--font-sm);
    font-weight: 500;
    line-height: 1.35;
    overflow-wrap: anywhere;
    -webkit-box-orient: vertical;
    -webkit-line-clamp: 2;
    line-clamp: 2;
  }

  .workflow-meta {
    display: flex;
    align-items: center;
    gap: 10px;
    min-width: 0;
  }

  .workflow-subtitle {
    min-width: 0;
    overflow: hidden;
    color: var(--color-content-secondary);
    font-size: var(--font-sm);
    line-height: 1.3;
    text-overflow: ellipsis;
    white-space: nowrap;
  }

  .workflow-counts {
    flex: 0 0 auto;
    display: flex;
    align-items: center;
    gap: 10px;
    font-size: var(--font-xs);
    font-variant-numeric: tabular-nums;
    line-height: 1.3;
  }

  .count-chip {
    display: inline-flex;
    align-items: center;
    gap: 4px;
    font-weight: 500;
  }

  .count-model {
    color: var(--model);
  }

  .count-tool {
    color: var(--tool);
  }

  .count-subagent {
    color: var(--accent);
  }

  .workflow-status {
    flex: 0 0 auto;
    display: inline-flex;
    align-items: center;
    gap: 6px;
    color: var(--text-3);
    font-size: var(--font-sm);
    white-space: nowrap;
  }

  .workflow-boundary.drillable-compact {
    cursor: pointer;
  }

  .workflow-boundary.drillable-compact:hover {
    border-color: color-mix(in srgb, var(--accent) 56%, var(--color-border-primary));
  }

  .workflow-actions {
    position: absolute;
    right: var(--gap-md);
    bottom: var(--gap-md);
    z-index: 2;
    display: flex;
    gap: var(--gap-xs);
    opacity: 0;
    pointer-events: none;
    transition: opacity var(--duration-fast) var(--ease-out);
  }

  .workflow-boundary:hover .workflow-actions,
  .workflow-boundary:focus-within .workflow-actions,
  :global(.svelte-flow__node:focus-visible) .workflow-actions,
  :global(.svelte-flow__node.selected) .workflow-actions {
    opacity: 1;
  }

  .workflow-boundary:hover .workflow-actions :global(button),
  .workflow-boundary:focus-within .workflow-actions :global(button),
  :global(.svelte-flow__node:focus-visible) .workflow-actions :global(button),
  :global(.svelte-flow__node.selected) .workflow-actions :global(button) {
    pointer-events: auto;
  }

  @media (hover: none) {
    .workflow-actions {
      opacity: 1;
    }

    .workflow-actions :global(button) {
      pointer-events: auto;
    }
  }

  @media (prefers-reduced-motion: reduce) {
    .workflow-actions {
      transition: none;
    }
  }

  .interfaces {
    pointer-events: auto;
    display: flex;
    align-items: center;
    gap: var(--gap-md);
    min-width: 0;
  }

  /* Names, not controls: nothing here can be pressed, so no box. The tip
     carries the handler's description. */
  .handler {
    min-width: 0;
    overflow: hidden;
    padding: var(--gap-2xs) var(--gap-md);
    border: 1px solid color-mix(in srgb, var(--accent) 34%, var(--color-border-primary));
    border-radius: var(--radius-pill);
    background: color-mix(in srgb, var(--accent) 12%, transparent);
    color: color-mix(in srgb, var(--accent) 74%, var(--color-content-primary));
    font-family: var(--font-sans);
    font-size: var(--font-xs);
    font-weight: 600;
    text-overflow: ellipsis;
    white-space: nowrap;
  }

  .handler.more {
    flex: 0 0 auto;
    border-color: var(--color-border-primary);
    background: var(--color-surface-overlay-secondary);
    color: var(--color-content-tertiary);
  }
</style>
