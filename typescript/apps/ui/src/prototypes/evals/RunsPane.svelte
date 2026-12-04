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
  import { FlaskConical } from "@lucide/svelte";
  import { onMount, type Snippet } from "svelte";
  import type { AgentApi } from "$lib/api/client";
  import StateGlyph from "$lib/components/primitives/StateGlyph.svelte";
  import OutcomeGlyph from "./OutcomeGlyph.svelte";
  import VerdictChip from "./VerdictChip.svelte";
  import { evals, rollup, type EvalRun } from "./evalRuns.svelte";

  let { above, api }: { above?: Snippet; api?: AgentApi } = $props();
  onMount(() => {
    if (api) void evals.connect(api);
  });

  const STATUS: Record<EvalRun["status"], { label: string; kind: StatusKind }> = {
    running: { label: "Running", kind: "thinking" },
    completed: { label: "Completed", kind: "complete" },
    failed: { label: "Failed", kind: "error" }
  };
  /* A completed run leads with its evaluators' rollup ring; its word is the suite workflow's status. */
  const outcomeOf = (run: EvalRun) => (run.status === "completed" && run.result ? rollup(run.result.results) : null);

  /* A suite reports a verdict only once its SDK does (#334), so the column shows only then, and
     the suite gives up its column sooner to leave the session its room. */
  const hasVerdicts = $derived(evals.runs.some((run) => run.result?.verdict !== undefined));
  const COLUMNS: DataColumn<EvalRun>[] = $derived([
    { id: "suite", header: "Suite", value: (run) => evals.suiteName(run.suite), cell: suiteCell, filter: true, size: 136, minSize: 88, hideBelow: hasVerdicts ? 680 : 560 },
    { id: "session", header: "Session", value: (run) => run.session.title, cell: sessionCell, rowHeader: true },
    { id: "turn", header: "Turn", value: (run) => run.turn, cell: turnCell, align: "end", size: 56 },
    { id: "status", header: "Status", value: (run) => STATUS[run.status].label, cell: statusCell, filter: true, size: 112 },
    ...(hasVerdicts ? [{ id: "verdict", header: "Verdict", value: (run: EvalRun) => run.result?.verdict ?? "", cell: verdictCell, filter: true, size: 104 }] : []),
    { id: "started", header: "Started", value: (run) => run.startedAt, cell: startedCell, align: "end", size: 72 }
  ]);
</script>

<div class="runs">
  {#if above}{@render above()}{/if}
  {#if evals.error}<p class="callout-warning error" role="alert">{evals.error}</p>{/if}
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
      <p>Run a suite on a session's turn to score it.</p>
    </EmptyState>
  {/if}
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
  {@const outcome = outcomeOf(run)}
  {#if outcome}
    <span class="outcome">
      <OutcomeGlyph {outcome} />
      <StatusChip plain label={STATUS.completed.label} kind={STATUS.completed.kind} />
    </span>
  {:else}
    <!-- The ring's place keeps a glyph: the console's spinner while it runs, its cross when the
         run itself failed, so every status word starts in line. -->
    <span class="outcome" style:--status-color={`var(--${STATUS_TONES[STATUS[run.status].kind]})`}>
      <span class="slot"><StateGlyph kind={STATUS[run.status].kind} running={run.status === "running"} size={13} /></span>
      <StatusChip plain label={STATUS[run.status].label} kind={STATUS[run.status].kind} />
    </span>
  {/if}
{/snippet}

{#snippet verdictCell(run: EvalRun)}
  {#if run.result?.verdict}<VerdictChip verdict={run.result.verdict} />{/if}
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
    overflow: auto;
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
