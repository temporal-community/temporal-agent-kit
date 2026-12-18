<script lang="ts" module>
  import { keptColumns } from "$lib/state/keptColumns";

  /* Kept across reloads, as the eval runs list keeps its columns. */
  const EXPERIMENT_COLUMNS = keptColumns("temporal-agent-ui.experiments-columns");
</script>

<script lang="ts">
  /* Experiments, on the console's DataTable, the way the eval runs list lists runs. */
  import DataTable, { type DataColumn } from "$lib/components/primitives/DataTable.svelte";
  import EmptyState from "$lib/components/primitives/EmptyState.svelte";
  import StateGlyph from "$lib/components/primitives/StateGlyph.svelte";
  import StatusChip, { STATUS_TONES, type StatusKind } from "$lib/components/primitives/StatusChip.svelte";
  import type { AgentApi } from "$lib/api/client";
  import type { ExperimentRun } from "$lib/api/types";
  import { experiments, statusOf, type ExperimentStatus } from "$lib/state/experiments.svelte";
  import { sessionAge } from "$lib/state/sessionHistory";
  import { FlaskConical, RefreshCw } from "@lucide/svelte";
  import { onMount } from "svelte";

  let { api }: { api?: AgentApi } = $props();
  onMount(() => {
    if (api) void experiments.connect(api);
  });

  const STATUS: Record<ExperimentStatus, { label: string; kind: StatusKind }> = {
    running: { label: "Running", kind: "thinking" },
    completed: { label: "Completed", kind: "complete" },
    stopped: { label: "Stopped", kind: "interrupted" },
    failed: { label: "Failed", kind: "error" }
  };

  const matrixOf = (run: ExperimentRun) => (run.summary ? `${run.summary.tasks}×${run.summary.variants}×${run.summary.repetitions}` : "");

  const COLUMNS: DataColumn<ExperimentRun>[] = [
    { id: "agent", header: "Agent", value: (run) => run.summary?.agent ?? run.workflow_id, cell: agentCell, rowHeader: true },
    { id: "suite", header: "Suite", value: (run) => run.summary?.eval_suite ?? "", cell: suiteCell, filter: true, size: 136, minSize: 88, hideBelow: 680 },
    { id: "matrix", header: "Trials", value: (run) => (run.summary ? run.summary.tasks * run.summary.variants * run.summary.repetitions : 0), cell: matrixCell, align: "end", size: 80, tip: "Tasks × agent variants × repetitions" },
    { id: "status", header: "Status", value: (run) => STATUS[statusOf(run)].label, cell: statusCell, filter: true, size: 112 },
    { id: "started", header: "Started", value: (run) => run.created_at, cell: startedCell, align: "end", size: 72 }
  ];
</script>

<div class="experiments">
  <header class="surface-head">
    <h2 class="head-name"><span class="kicker head-kind">Experiments</span><span class="count-head">{experiments.runs.length.toLocaleString()}</span></h2>
    <button
      type="button"
      class={["head-button experiments-refresh", experiments.refreshing && "spinning"]}
      aria-label="Refresh experiments"
      data-tip="Refresh experiments"
      data-tip-below
      data-tip-align="end"
      disabled={experiments.refreshing || !experiments.loaded}
      onclick={() => void experiments.refresh()}
    ><RefreshCw size={13} /></button>
  </header>
  <div class="body">
    {#if experiments.runsError}<p class="callout-warning error" role="alert">{experiments.runsError}</p>{/if}
    {#if experiments.runs.length}
      <DataTable
        label="Experiments"
        rows={experiments.runs}
        columns={COLUMNS}
        rowKey={(run) => run.run_id}
        rowProps={(run) => ({ title: run.workflow_id })}
        selected={experiments.selected}
        onRowClick={(run) => (experiments.selected = run.run_id)}
        columnOrder={EXPERIMENT_COLUMNS.order}
        columnSizing={EXPERIMENT_COLUMNS.sizing}
      />
    {:else if experiments.loaded}
      <EmptyState title="No experiments yet" icon={FlaskConical}>
        <p>Run every task with every agent variant, repeated, and score each trial with a suite.</p>
      </EmptyState>
    {:else}
      <EmptyState title="Loading experiments…" />
    {/if}
  </div>
</div>

{#snippet agentCell(run: ExperimentRun)}
  <span class="one-line fade-end title">{run.summary?.agent ?? run.workflow_id}</span>
{/snippet}

{#snippet suiteCell(run: ExperimentRun)}
  <span class="one-line fade-end suite">{run.summary?.eval_suite ?? ""}</span>
{/snippet}

{#snippet matrixCell(run: ExperimentRun)}
  <span class="count">{matrixOf(run)}</span>
{/snippet}

{#snippet statusCell(run: ExperimentRun)}
  {@const status = STATUS[statusOf(run)]}
  <span class="outcome" style:--status-color={`var(--${STATUS_TONES[status.kind]})`}>
    <span class="slot"><StateGlyph kind={status.kind} running={status.kind === "thinking"} size={13} /></span>
    <StatusChip plain label={status.label} kind={status.kind} />
  </span>
{/snippet}

{#snippet startedCell(run: ExperimentRun)}
  {@const age = sessionAge(run.created_at, Date.now())}
  <span class="count" title={age.long}>{age.short}</span>
{/snippet}

<style>
  .experiments {
    display: flex;
    flex-direction: column;
    height: 100%;
    min-height: 0;
  }

  .body {
    display: flex;
    flex: 1;
    flex-direction: column;
    min-height: 0;
    overflow: auto;
  }

  .count-head {
    min-width: 0;
    overflow: hidden;
    color: var(--text-3);
    font-size: var(--font-lg);
    font-variant-numeric: tabular-nums;
    white-space: nowrap;
  }

  .experiments-refresh.spinning :global(svg) {
    animation: experiments-refresh-spin 800ms linear infinite;
  }

  @keyframes experiments-refresh-spin {
    to {
      transform: rotate(360deg);
    }
  }

  @media (prefers-reduced-motion: reduce) {
    .experiments-refresh.spinning :global(svg) {
      animation: none;
      opacity: 0.6;
    }
  }

  .error {
    margin: var(--gap-md) var(--gutter);
    overflow-wrap: anywhere;
  }

  .one-line {
    display: block;
    overflow: hidden;
    white-space: nowrap;
  }

  .title {
    color: var(--text-1);
  }

  .suite {
    color: var(--text-2);
  }

  .slot {
    display: inline-flex;
    width: 13px;
    justify-content: center;
  }

  .outcome {
    display: inline-flex;
    gap: var(--gap-sm);
    align-items: center;
    vertical-align: middle;
  }

  .count {
    color: var(--text-2);
    font-family: var(--font-mono);
    font-size: var(--font-md);
    font-variant-numeric: tabular-nums;
  }
</style>
