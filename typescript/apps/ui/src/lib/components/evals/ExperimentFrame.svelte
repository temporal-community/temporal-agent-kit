<script lang="ts" module>
  import type { AgentExperimentInput, AgentExperimentResult, ExperimentRun } from "$lib/api/types";
  import type { Matrix } from "$lib/state/experimentStats";

  /** An open, finished experiment as every pane reads it. */
  export interface ExperimentView {
    run: ExperimentRun;
    input: AgentExperimentInput | null;
    result: AgentExperimentResult;
    matrix: Matrix;
    checks: string[];
    /** The largest k the experiment can estimate: its repetitions. */
    maxK: number;
    /** The shared k, clamped to `maxK`. */
    k: number;
  }
</script>

<script lang="ts">
  /* What every experiment pane shows before it has results to draw: nothing open, loading, still
     running, failed, or unreadable. With a result, it hands the pane one view of it. A pane that
     draws the experiment's setup instead gets its input as soon as it is read, whether the
     experiment is running, finished or failed. */
  import { onMount, type Snippet } from "svelte";
  import type { AgentApi } from "$lib/api/client";
  import Chip from "$lib/components/primitives/Chip.svelte";
  import EmptyState from "$lib/components/primitives/EmptyState.svelte";
  import StatusChip from "$lib/components/primitives/StatusChip.svelte";
  import { checksOf, matrixOf } from "$lib/state/experimentStats";
  import { experiments, statusOf } from "$lib/state/experiments.svelte";
  import { sessionAge } from "$lib/state/sessionHistory";
  import { FlaskConical, Plus } from "@lucide/svelte";
  import { count } from "./experimentFormat";

  let {
    api,
    head = false,
    onNewExperiment,
    children,
    setup
  }: {
    api?: AgentApi;
    head?: boolean;
    onNewExperiment?: () => void;
    children?: Snippet<[ExperimentView]>;
    setup?: Snippet<[AgentExperimentInput, ExperimentRun]>;
  } = $props();

  onMount(() => {
    if (api) void experiments.connect(api);
  });
  $effect(() => {
    const id = experiments.selected;
    if (id && experiments.current) void experiments.open(id);
  });

  const STATUS = {
    running: { label: "Running", kind: "thinking" },
    completed: { label: "Completed", kind: "complete" },
    failed: { label: "Failed", kind: "error" }
  } as const;

  /** What the experiment runs, from its memo, else from its input once that is read. */
  const shape = $derived.by(() => {
    const run = experiments.current;
    const input = experiments.currentOpened?.detail?.input ?? null;
    if (run?.summary) return run.summary;
    if (!input) return null;
    const suite = input.tasks.some((task) => task.eval_suite) ? null : input.default_eval_suite;
    return { agent: input.agent, eval_suite: suite, tasks: input.tasks.length, variants: input.variants.length, repetitions: input.repetitions };
  });

  const view = $derived.by((): ExperimentView | null => {
    const run = experiments.current;
    const detail = experiments.currentOpened?.detail;
    if (!run || !detail?.result) return null;
    const matrix = matrixOf(detail.result, detail.input);
    const maxK = Math.max(1, matrix.repetitions);
    return { run, input: detail.input, result: detail.result, matrix, checks: checksOf(detail.result), maxK, k: Math.min(Math.max(1, experiments.k), maxK) };
  });
</script>

{#if experiments.current}
  {@const run = experiments.current}
  {@const opened = experiments.currentOpened}
  {@const status = STATUS[statusOf(run)]}
  {@const age = sessionAge(run.created_at, Date.now())}
  <div class="experiment">
    {#if head}
      <header class="pad head">
        <StatusChip plain label={status.label} kind={status.kind} />
        <h2 class="mono">{run.workflow_id}</h2>
        <p class="sub">
          {#if shape}
            <span>Agent <b class="mono">{shape.agent}</b></span>
            <span>Eval suite <b class="mono">{shape.eval_suite ?? "Per task"}</b></span>
            <span>{count(shape.tasks, "task")} × {count(shape.variants, "agent variant")} × {count(shape.repetitions, "repetition")}</span>
          {/if}
          <span title={age.long}>{age.short === "now" ? "Started just now" : `Started ${age.short} ago`}</span>
        </p>
      </header>
    {/if}

    {#if opened?.readError}
      <div class="pad">
        <div class="failure" role="alert">
          <p>Couldn't read this experiment: {opened.readError}</p>
          <Chip size="sm" fill="quiet" onclick={() => void experiments.retry(run.run_id)}>Try again</Chip>
        </div>
      </div>
    {:else if !opened?.detail}
      <p class="pad waiting" aria-live="polite">Loading the experiment…</p>
    {:else if setup}
      {#if opened.detail.input}
        {@render setup(opened.detail.input, run)}
      {:else}
        <p class="pad waiting">This server can't read the experiment's input as an <code>AgentExperimentInput</code>.</p>
      {/if}
    {:else if statusOf(opened.detail.experiment) === "running"}
      <p class="pad waiting" aria-live="polite">
        {#if shape}Running {count(shape.tasks * shape.variants * shape.repetitions, "trial")}.{/if}
        The experiment reports its trials when every one has finished.
      </p>
    {:else if opened.detail.failure || !opened.detail.result}
      <p class="pad failure" role="alert">
        {#if opened.detail.failure}<span class="failure-type mono">{opened.detail.failure.type}</span>{opened.detail.failure.message}{:else}The experiment failed before reporting its trials.{/if}
      </p>
    {:else if view && children}
      {@render children(view)}
    {/if}
  </div>
{:else}
  <EmptyState title="No experiment open" icon={FlaskConical}>
    <p>Pick an experiment in the sidebar, or start a new one.</p>
    {#if onNewExperiment}
      <Chip fill="solid" tone="accent" onclick={onNewExperiment}>
        {#snippet lead()}<Plus size={13} aria-hidden="true" />{/snippet}
        New experiment
      </Chip>
    {/if}
  </EmptyState>
{/if}

<style>
  .experiment {
    display: flex;
    flex-direction: column;
    gap: calc(var(--gap-lg) * 2);
    height: 100%;
    overflow: auto;
    padding: var(--gap-md) 0 96px;
  }

  .pad {
    padding-inline: var(--gutter);
  }

  .head {
    display: grid;
    gap: var(--gap-sm);
  }

  h2 {
    margin: 0;
    color: var(--text-1);
    font-size: var(--font-title);
    font-weight: 500;
    overflow-wrap: anywhere;
  }

  .sub {
    display: flex;
    flex-wrap: wrap;
    gap: var(--gap-xs) var(--gap-lg);
    margin: 0;
    color: var(--text-3);
    font-size: var(--font-md);
  }

  .sub b {
    color: var(--text-2);
    font-weight: 500;
  }

  .mono {
    font-family: var(--font-mono);
  }

  .waiting {
    margin: 0;
    color: var(--text-3);
    font-size: var(--font-md);
  }

  .failure {
    margin: 0;
    padding: var(--gap-md) var(--gap-lg);
    border: 1px solid color-mix(in srgb, var(--error) 40%, var(--border));
    color: var(--text-1);
    font-size: var(--font-md);
    overflow-wrap: anywhere;
  }

  .failure p {
    margin: 0 0 var(--gap-sm);
  }

  .failure-type {
    display: block;
    margin-bottom: var(--gap-xs);
    color: var(--error);
  }
</style>
