<script lang="ts" module>
  import { keptColumns } from "$lib/state/keptColumns";

  /* Kept across reloads, as the Agent Bay keeps its columns. */
  const RUN_COLUMNS = keptColumns("temporal-agent-ui.eval-runs-columns.v2");
</script>

<script lang="ts">
  /* Eval runs, on the console's DataTable, the way the Agent Bay lists agents. */
  import { markdownToText } from "$lib/components/chat/MarkdownMessage.svelte";
  import DataTable, { type DataColumn } from "$lib/components/primitives/DataTable.svelte";
  import EmptyState from "$lib/components/primitives/EmptyState.svelte";
  import StatusChip, { STATUS_TONES, type StatusKind } from "$lib/components/primitives/StatusChip.svelte";
  import { sessionAge } from "$lib/state/sessionHistory";
  import { FlaskConical, RefreshCw } from "@lucide/svelte";
  import { onMount, type Snippet } from "svelte";
  import type { AgentApi } from "$lib/api/client";
  import StateGlyph from "$lib/components/primitives/StateGlyph.svelte";
  import VerdictChip from "./VerdictChip.svelte";
  import { evals, type EvalRun } from "$lib/state/evalRuns.svelte";

  let { above, api }: { above?: Snippet; api?: AgentApi } = $props();
  onMount(() => {
    if (api) void evals.connect(api);
  });

  const STATUS: Record<EvalRun["status"], { label: string; kind: StatusKind }> = {
    running: { label: "Running", kind: "thinking" },
    completed: { label: "Completed", kind: "complete" },
    failed: { label: "Failed", kind: "error" }
  };

  /* Every completed run has its suite's verdict, so the suite gives up its column first to leave
     the session its room. */
  const COLUMNS: DataColumn<EvalRun>[] = [
    { id: "suite", header: "Suite", value: (run) => evals.suiteName(run.suite), cell: suiteCell, filter: true, size: 136, minSize: 88, hideBelow: 680 },
    { id: "session", header: "Session", value: (run) => run.session.title, cell: sessionCell, rowHeader: true },
    { id: "turn", header: "Turn", value: (run) => run.turn, cell: turnCell, align: "end", size: 56 },
    { id: "status", header: "Status", value: (run) => STATUS[run.status].label, cell: statusCell, filter: true, size: 112 },
    { id: "verdict", header: "Verdict", value: (run) => run.verdict ?? "", cell: verdictCell, filter: true, size: 104 },
    { id: "started", header: "Started", value: (run) => run.startedAt, cell: startedCell, align: "end", size: 72 }
  ];
</script>

<div class="runs">
  {#if above}{@render above()}{/if}
  <!-- The sessions list's header: the list's name and count, and its refresh. -->
  <header class="surface-head">
    <h2 class="head-name"><span class="kicker head-kind">Eval runs</span><span class="run-count">{evals.runs.length.toLocaleString()}</span></h2>
    <button
      type="button"
      class={["head-button runs-refresh", evals.refreshing && "spinning"]}
      aria-label="Refresh eval runs"
      data-tip="Refresh eval runs"
      data-tip-below
      data-tip-align="end"
      disabled={evals.refreshing || !evals.loaded}
      onclick={() => void evals.refreshRuns()}
    ><RefreshCw size={13} /></button>
  </header>
  <div class="runs-body">
  {#if evals.runsError}<p class="callout-warning error" role="alert">{evals.runsError}</p>{/if}
  {#if evals.runs.length}
    <DataTable
      label="Eval runs"
      rows={evals.runs}
      columns={COLUMNS}
      rowKey={(run) => run.id}
      rowProps={(run) => ({ title: `${markdownToText(run.session.title)} · ${evals.suiteName(run.suite)}` })}
      selected={evals.selected}
      onRowClick={(run) => (evals.selected = run.id)}
      columnOrder={RUN_COLUMNS.order}
      columnSizing={RUN_COLUMNS.sizing}
    />
  {:else if evals.loaded}
    <EmptyState title="No eval runs yet" icon={FlaskConical}>
      <p>Run a suite on a session, up to a turn, to score it.</p>
    </EmptyState>
  {:else}
    <EmptyState title="Loading eval runs…" />
  {/if}
  </div>
</div>

{#snippet suiteCell(run: EvalRun)}
  <span class="one-line fade-end suite">{evals.suiteName(run.suite)}</span>
{/snippet}

{#snippet sessionCell(run: EvalRun)}
  <span class="one-line fade-end title" dir="auto">{markdownToText(run.session.title)}</span>
{/snippet}

{#snippet turnCell(run: EvalRun)}
  <span class="count">{run.turn}</span>
{/snippet}

{#snippet statusCell(run: EvalRun)}
  <!-- The console's spinner while it runs, its check when done and its cross when the run itself
       failed, so every status word starts in line. -->
  <span class="outcome" style:--status-color={`var(--${STATUS_TONES[STATUS[run.status].kind]})`}>
    <span class="slot"><StateGlyph kind={STATUS[run.status].kind} running={run.status === "running"} size={13} /></span>
    <StatusChip plain label={STATUS[run.status].label} kind={STATUS[run.status].kind} />
  </span>
{/snippet}

{#snippet verdictCell(run: EvalRun)}
  {#if run.verdict}<VerdictChip verdict={run.verdict} />{/if}
{/snippet}

{#snippet startedCell(run: EvalRun)}
  {@const age = sessionAge(run.startedAt / 1000, Date.now())}
  <span class="count" title={age.long}>{age.short}</span>
{/snippet}

<style>
  .runs {
    display: flex;
    flex-direction: column;
    height: 100%;
    min-height: 0;
  }

  .runs-body {
    display: flex;
    flex: 1;
    flex-direction: column;
    min-height: 0;
    overflow: auto;
  }

  .run-count {
    min-width: 0;
    overflow: hidden;
    color: var(--text-3);
    font-size: var(--font-lg);
    font-variant-numeric: tabular-nums;
    white-space: nowrap;
  }

  .runs-refresh.spinning :global(svg) {
    animation: runs-refresh-spin 800ms linear infinite;
  }

  @keyframes runs-refresh-spin {
    to {
      transform: rotate(360deg);
    }
  }

  @media (prefers-reduced-motion: reduce) {
    .runs-refresh.spinning :global(svg) {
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
