<script lang="ts" module>
  import { keptColumns } from "$lib/state/keptColumns";

  /* Kept across reloads, as the Agent Bay keeps its columns. */
  const SUITE_COLUMNS = keptColumns("temporal-agent-ui.eval-suites-columns");
</script>

<script lang="ts">
  /* Eval suites, on the console's DataTable. The picked suite lists its evaluators, and "New eval
     run" opens the one form in Eval runs with that suite chosen. Only what a suite declares:
     its name, its evaluators' names, and which of them give a pass/fail verdict. */
  import DataTable, { type DataColumn } from "$lib/components/primitives/DataTable.svelte";
  import EmptyState from "$lib/components/primitives/EmptyState.svelte";
  import Chip from "$lib/components/primitives/Chip.svelte";
  import { plural } from "$lib/state/replayLog";
  import { FlaskConical, Plus } from "@lucide/svelte";
  import Breakable from "./Breakable.svelte";
  import { evals, type Suite } from "./evalRuns.svelte";
  import type { AgentApi } from "$lib/api/client";
  import { onMount } from "svelte";

  let { api }: { api?: AgentApi } = $props();
  onMount(() => {
    if (api) void evals.connect(api);
  });

  let chosen = $state<string | null>(null);
  const picked = $derived(chosen ?? evals.suites[0]?.key ?? "");
  const suite = $derived(evals.suites.find((s) => s.key === picked));

  const COLUMNS: DataColumn<Suite>[] = [
    { id: "suite", header: "Suite", value: (s) => s.name, cell: suiteCell, rowHeader: true },
    { id: "evaluators", header: "Evaluators", value: (s) => s.evaluators.length, cell: evaluatorsCell, align: "end", size: 96 }
  ];
</script>

<div class="suites">
  {#if evals.suites.length}
    <DataTable
      label="Eval suites"
      rows={evals.suites}
      columns={COLUMNS}
      rowKey={(s) => s.key}
      fit
      rowProps={(s) => ({ title: s.name })}
      selected={picked}
      onRowClick={(s) => (chosen = s.key)}
      columnOrder={SUITE_COLUMNS.order}
      columnSizing={SUITE_COLUMNS.sizing}
      rowActions={(s) => [{ label: "New eval run", icon: Plus, run: () => evals.newRun(s.key) }]}
    />
    {#if suite}
      <section class="evaluators" aria-label={`${suite.name} evaluators`}>
        <div class="evaluators-head">
          <h3 class="kicker">{plural(suite.evaluators.length, "evaluator")}</h3>
          <Chip size="xs" fill="quiet" tone="accent" onclick={() => evals.newRun(suite.key)}>
            {#snippet lead()}<Plus size={12} aria-hidden="true" />{/snippet}
            New eval run
          </Chip>
        </div>
        <ul>
          {#each suite.evaluators as ev (ev.name)}
            <li>
              <span class="name"><Breakable text={ev.name} /></span>
              {#if ev.pass_fail}<span class="tag">Pass/fail</span>{/if}
            </li>
          {/each}
        </ul>
      </section>
    {/if}
  {:else if evals.loaded}
    <EmptyState title="No eval suites registered" icon={FlaskConical}>
      <!-- Every SDK's suites land here, so the hint names none of their APIs. -->
      <p>A suite appears here once the server's registry lists it.</p>
    </EmptyState>
  {/if}
</div>

{#snippet suiteCell(s: Suite)}
  <span class="title fade-end">{s.name}</span>
{/snippet}

{#snippet evaluatorsCell(s: Suite)}
  <span class="count">{s.evaluators.length.toLocaleString()}</span>
{/snippet}

<style>
  .suites {
    height: 100%;
    min-height: 0;
    overflow: auto;
    padding-bottom: 96px;
  }

  .title {
    display: block;
    overflow: hidden;
    color: var(--text-1);
    white-space: nowrap;
  }

  .count {
    color: var(--text-2);
    font-family: var(--font-mono);
    font-size: var(--font-md);
    font-variant-numeric: tabular-nums;
  }


  /* No rule of its own: the table's last row already draws one above it. */
  .evaluators {
    padding: var(--gap-lg) var(--gutter) 0;
  }

  .evaluators-head {
    display: flex;
    justify-content: space-between;
    gap: var(--gap-md);
    align-items: center;
    margin-bottom: var(--gap-md);
  }

  .evaluators h3 {
    margin: 0;
  }

  ul {
    display: grid;
    gap: var(--gap-lg);
    margin: 0;
    padding: 0;
    list-style: none;
  }

  /* The name and its tag on one line, so every evaluator takes one row unless its name wraps. */
  li {
    display: flex;
    gap: var(--gap-md);
    align-items: baseline;
    justify-content: space-between;
    min-width: 0;
  }

  .name {
    min-width: 0;
    color: var(--text-1);
    font-family: var(--font-mono);
    font-size: var(--font-md);
    font-weight: 650;
    overflow-wrap: anywhere;
  }

  .tag {
    flex: none;
    color: var(--text-3);
    font-size: var(--font-sm);
    white-space: nowrap;
  }
</style>
