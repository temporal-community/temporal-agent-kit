<script lang="ts" module>
  import { REPO } from "$lib/components/chat/HomeView.svelte";

  const GUIDE = `${REPO}/blob/main/docs/guides/evals.md`;

  /** Evals' two sections, each its own list and desk. */
  export type EvalsSection = "runs" | "experiments";
</script>

<script lang="ts">
  import type { AgentApi } from "$lib/api/client";
  import Chip from "$lib/components/primitives/Chip.svelte";
  import { evals } from "$lib/state/evalRuns.svelte";
  import { experiments, statusOf } from "$lib/state/experiments.svelte";
  import { ArrowRight, ArrowUpRight, Plus } from "@lucide/svelte";
  import { onMount } from "svelte";

  /**
   * Evals' landing: what an eval suite is, then its two ways to run one, eval runs and
   * experiments, each with what it is for, how many there are, and the way into it.
   */
  interface Props {
    api?: AgentApi;
    onSection: (section: EvalsSection) => void;
    onNewRun: () => void;
    onNewExperiment: () => void;
  }

  let { api, onSection, onNewRun, onNewExperiment }: Props = $props();

  onMount(() => {
    if (!api) return;
    void evals.connect(api);
    void experiments.connect(api);
  });

  const suites = $derived(evals.suites.filter((suite) => !suite.retired).length);
  const runsRunning = $derived(evals.runs.filter((run) => run.status === "running").length);
  const experimentsRunning = $derived(experiments.runs.filter((run) => statusOf(run) === "running").length);

  function tally(loaded: boolean, count: number, running: number, noun: [string, string]): string {
    if (!loaded) return "Loading…";
    const counted = `${count.toLocaleString()} ${count === 1 ? noun[0] : noun[1]}`;
    return running > 0 ? `${counted}, ${running.toLocaleString()} running` : counted;
  }
</script>

<div class="stack overview">
  <div class="scroll body">
    <section class="intro">
      <p>
        An eval suite scores one finished turn of an agent session. Each of its evaluators reads the turn's
        events: its checks decide whether the turn passes, and its observations record a value without deciding.
      </p>
      <p class="meta">
        {evals.suitesLoaded ? `${suites.toLocaleString()} ${suites === 1 ? "suite" : "suites"} registered` : "Loading eval suites…"}
        <a href={GUIDE} target="_blank" rel="noopener noreferrer">Evals guide <ArrowUpRight size={12} aria-hidden="true" /></a>
      </p>
    </section>

    <ul class="sections">
      <li class="section">
        <h3><button type="button" class="open" onclick={() => onSection("runs")}>Eval runs <ArrowRight size={13} aria-hidden="true" /></button></h3>
        <p>
          One suite scored on one turn of a session you pick. Use it to check a turn you just watched, or to try a
          suite out while you write it.
        </p>
        <p class="meta">{tally(evals.loaded, evals.runs.length, runsRunning, ["run", "runs"])}</p>
        <div class="row-of actions">
          <Chip fill="solid" tone="accent" onclick={() => onSection("runs")}>Open eval runs</Chip>
          <Chip fill="bare" onclick={onNewRun}>
            {#snippet lead()}<Plus size={13} aria-hidden="true" />{/snippet}
            New eval run
          </Chip>
        </div>
      </li>
      <li class="section">
        <h3><button type="button" class="open" onclick={() => onSection("experiments")}>Experiments <ArrowRight size={13} aria-hidden="true" /></button></h3>
        <p>
          Tasks × agent variants × repetitions: every trial starts a fresh session and the suite scores its turn.
          Compare variants by pass@k and pass^k, see which check to fix first, and weigh cost against reliability.
        </p>
        <p class="meta">{tally(experiments.loaded, experiments.runs.length, experimentsRunning, ["experiment", "experiments"])}</p>
        <div class="row-of actions">
          <Chip fill="solid" tone="accent" onclick={() => onSection("experiments")}>Open experiments</Chip>
          <Chip fill="bare" onclick={onNewExperiment}>
            {#snippet lead()}<Plus size={13} aria-hidden="true" />{/snippet}
            New experiment
          </Chip>
        </div>
      </li>
    </ul>
  </div>
</div>

<style>
  .overview {
    container: evals-overview / size;
  }

  .body {
    display: grid;
    align-content: start;
    padding: 0 calc(var(--gutter) - var(--scrollbar-size)) var(--gutter) var(--gutter);
  }

  .intro {
    display: grid;
    gap: var(--gap-xs);
    padding: var(--gutter) 0;
  }

  p {
    margin: 0;
    color: var(--text-3);
    font-size: var(--font-md);
    line-height: 1.5;
    max-width: 72ch;
  }

  .intro > p:first-child {
    color: var(--text-2);
  }

  .meta {
    display: flex;
    flex-wrap: wrap;
    gap: var(--gap-sm);
    color: var(--text-3);
    font-size: var(--font-sm);
    font-variant-numeric: tabular-nums;
  }

  .meta a {
    display: inline-flex;
    align-items: center;
    gap: 2px;
    color: var(--accent);
    text-decoration: none;
  }

  /* One column, or two side by side once each has room for its sentences. */
  .sections {
    display: grid;
    grid-template-columns: minmax(0, 1fr);
    gap: 0 var(--gutter);
    margin: 0;
    padding: 0;
    list-style: none;
  }

  .section {
    display: grid;
    align-content: start;
    gap: var(--gap-sm);
    padding: var(--gutter) 0;
    border-top: 1px solid var(--border);
  }

  h3 {
    margin: 0;
    font-size: var(--font-lg);
    font-weight: 500;
  }

  .open {
    display: inline-flex;
    align-items: center;
    gap: var(--gap-xs);
    padding: 0;
    border: 0;
    background: transparent;
    color: var(--text-1);
    font: inherit;
    cursor: pointer;
  }

  .open :global(svg) {
    color: var(--accent);
  }

  .open:focus-visible {
    outline: 2px solid var(--focus-ring);
    outline-offset: 2px;
  }

  @media (hover: hover) and (pointer: fine) {
    .open:hover {
      color: var(--accent);
    }
  }

  .actions {
    padding-top: var(--gap-xs);
  }

  @container evals-overview (width >= 640px) {
    .sections {
      grid-template-columns: repeat(2, minmax(0, 1fr));
    }
  }
</style>
