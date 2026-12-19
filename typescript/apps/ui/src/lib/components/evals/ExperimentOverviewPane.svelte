<script lang="ts" module>
  import { PANE_META, type ExperimentReport } from "$lib/panes/registry";

  /** Each report the experiment can be read as, and what it answers. */
  const REPORTS: { kind: ExperimentReport; about: string }[] = [
    { kind: "experimentResults", about: "pass@k and pass^k for each agent variant, and every task down to its trials" },
    { kind: "experimentDiagnostics", about: "Which check to fix first, which fail together, and whether each check can be trusted" },
    { kind: "experimentCost", about: "What each agent variant spends, and what reliability costs" }
  ];

  /** A value as one line of a table cell: strings as written, anything else as compact JSON. */
  export const inline = (value: unknown): string => (typeof value === "string" ? value : JSON.stringify(value));

  /** A trial's time limit, in the unit it was most likely set in. */
  export const seconds = (s: number): string => (s % 60 === 0 && s >= 120 ? `${s / 60} min` : `${s.toLocaleString()} s`);
</script>

<script lang="ts">
  /* The experiment's top-level view: what it is, the switch for the one report shown beside it,
     its progress and a stop while it runs, and what it ran, as it was started: its run settings,
     each agent variant's init data with what differs between them first, and each task's handler
     and payload. Read from the experiment's input, so it is here while the experiment runs and
     after it fails. */
  import { ArrowRight, Square } from "@lucide/svelte";
  import type { AgentApi } from "$lib/api/client";
  import type { AgentExperimentInput, ExperimentRun } from "$lib/api/types";
  import JsonReply from "$lib/components/chat/JsonReply.svelte";
  import Chip from "$lib/components/primitives/Chip.svelte";
  import { endedFigures, progressFigures } from "$lib/state/experimentProgress";
  import { inputMatrix, matrixOf, variantDifferences } from "$lib/state/experimentStats";
  import { experiments, statusOf } from "$lib/state/experiments.svelte";
  import ExperimentFrame from "./ExperimentFrame.svelte";
  import ExperimentProgress from "./ExperimentProgress.svelte";
  import ExperimentSection from "./ExperimentSection.svelte";
  import StopExperimentDialog, { type StopTarget } from "./StopExperimentDialog.svelte";
  import { count, variantHue } from "./experimentFormat";

  let {
    api,
    report = null,
    onReport,
    onNewExperiment
  }: { api?: AgentApi; report?: ExperimentReport | null; onReport?: (report: ExperimentReport) => void; onNewExperiment?: () => void } = $props();

  /* The open experiment's progress while it runs, read against its input. */
  const live = $derived.by(() => {
    const run = experiments.current;
    const progress = experiments.currentProgress;
    const input = experiments.currentOpened?.detail?.input;
    if (!run || !progress || !input?.tasks || statusOf(run) !== "running") return null;
    return { run, progress, figures: progressFigures(run, progress, inputMatrix(input), experiments.criterion, experiments.policy) };
  });
  const canStop = $derived(live !== null && live.progress.stopping === null && live.progress.end === null);

  /* How far it got, once it has closed with a result: the same view, read from every trial's
     outcome. */
  const ended = $derived.by(() => {
    const run = experiments.current;
    const detail = experiments.currentOpened?.detail;
    const status = run ? statusOf(run) : null;
    if (!run || !detail?.result || !detail.input || (status !== "completed" && status !== "stopped")) return null;
    return { run, phase: status, figures: endedFigures(run, detail.result, matrixOf(detail.result, detail.input), experiments.criterion, experiments.policy) };
  });

  /* The stop being confirmed: its counts follow the stream while the dialog is open. */
  let stopTrigger = $state<{ runId: string; element: HTMLElement | null } | null>(null);
  const stopTarget = $derived.by((): StopTarget | null => {
    if (!stopTrigger || !live || live.run.run_id !== stopTrigger.runId) return null;
    const { figures } = live;
    return {
      workflowId: live.run.workflow_id,
      running: figures.agentRunning + figures.evalRunning,
      notStarted: figures.notStarted,
      ended: figures.ended,
      total: figures.total,
      trigger: stopTrigger.element
    };
  });
  const askStop = (element: HTMLElement) => {
    if (live) stopTrigger = { runId: live.run.run_id, element };
  };
  async function stop(reason: string | null): Promise<void> {
    if (live) await experiments.stop(live.run, reason);
  }

  const firstSection = $derived(live || ended ? 3 : 1);
</script>

<ExperimentFrame {api} head {onNewExperiment} actions={canStop ? actions : undefined}>
  {#snippet setup(input: AgentExperimentInput, run: ExperimentRun)}
    {@const suite = run.summary ? run.summary.eval_suite : input.default_eval_suite}
    {@const differences = variantDifferences(input.variants)}
    {@const taskCount = input.tasks?.length ?? run.summary?.tasks}
    {@const trialCount = taskCount === undefined ? null : taskCount * input.variants.length * input.repetitions}
    {#if onReport}
      <nav class="reports" aria-labelledby="experiment-reports">
        <span class="kicker reports-label" id="experiment-reports">Reports</span>
        {#each REPORTS as item (item.kind)}
          <button type="button" class={["report", report === item.kind && "on"]} aria-pressed={report === item.kind} onclick={() => onReport(item.kind)}>
            <span class="report-name">{PANE_META[item.kind].kindLabel}</span>
            <span class="report-about">{item.about}</span>
            <ArrowRight class="report-go" size={14} aria-hidden="true" />
          </button>
        {/each}
      </nav>
    {/if}
    {#if live}
      <ExperimentProgress run={live.run} figures={live.figures} phase={live.progress.stopping !== null ? "stopping" : "running"} index={1} onStop={canStop ? askStop : undefined} />
    {:else if ended}
      <ExperimentProgress run={ended.run} figures={ended.figures} phase={ended.phase} index={1} />
    {/if}
    <ExperimentSection index={firstSection} label="Run" title={`${trialCount === null ? "" : `${count(trialCount, "trial")} of `}${input.agent}${suite ? ` scored by ${suite}` : ""}`}>
      <dl class="facts">
        <dt>Agent</dt>
        <dd><span class="mono">{input.agent}</span> <span class="muted">on <span class="mono">{input.agent_task_queue}</span></span></dd>
        <dt>Eval suite</dt>
        <dd class="mono">{suite ?? "—"}</dd>
        <dt>Trials</dt>
        <dd>
          {#if trialCount !== null && taskCount !== undefined}
            {count(trialCount, "trial")}
            <span class="muted">: {count(taskCount, "task")} × {count(input.variants.length, "agent variant")} × {count(input.repetitions, "repetition")}</span>
          {:else}
            —
          {/if}
        </dd>
        <dt>Concurrency</dt>
        <dd>{count(input.max_concurrency, "trial")} at a time</dd>
        <dt>Trial time limit</dt>
        <dd>{seconds(input.trial_timeout_seconds)}</dd>
        <dt>Model text deltas</dt>
        <dd>{input.stream_model_deltas ? "Streamed by each trial's agent" : "Not streamed"}</dd>
      </dl>
    </ExperimentSection>

    <ExperimentSection index={firstSection + 1} label="Agent variants" title={differences.length ? `What differs between the ${count(input.variants.length, "agent variant")}, then each one's init data` : `Each agent variant's init data`} flush>
      {#if differences.length}
        <div class="table-wrap">
          <table class="cells" aria-label="What differs between agent variants">
            <thead>
              <tr>
                <th scope="col">What differs</th>
                {#each input.variants as variant, i (variant.id)}
                  <th scope="col"><span class="variant"><span class="swatch" style:background={variantHue(i)}></span><span class="mono">{variant.id}</span></span></th>
                {/each}
              </tr>
            </thead>
            <tbody>
              {#each differences as difference (difference.key)}
                <tr>
                  <th scope="row" class="mono key">{difference.key}</th>
                  {#each difference.values as value, i (input.variants[i].id)}
                    <td class="mono value" title={value === undefined ? undefined : inline(value)}>
                      {#if value === undefined}<span class="muted">not set</span>{:else}{inline(value)}{/if}
                    </td>
                  {/each}
                </tr>
              {/each}
            </tbody>
          </table>
        </div>
      {:else if input.variants.length > 1}
        <p class="item note">Every agent variant starts with the same init data.</p>
      {/if}
      {#each input.variants as variant, i (variant.id)}
        <div class="item">
          <h4 class="variant"><span class="swatch" style:background={variantHue(i)}></span><span class="mono">{variant.id}</span></h4>
          {#if variant.start_data}
            <JsonReply id={`variant-${i}`} json={variant.start_data} />
          {:else}
            <p class="note">No init data: the agent starts with its defaults, as a new session does.</p>
          {/if}
        </div>
      {/each}
    </ExperimentSection>

    {#if input.tasks}
      <ExperimentSection index={firstSection + 2} label="Tasks" title={`The ${count(input.tasks.length, "message")} each trial sends the agent`} flush>
        {#each input.tasks as task, i (task.id)}
          <div class="item">
            <h4><span class="mono">{task.id}</span> <span class="muted">sent to <span class="mono">{task.handler}</span></span></h4>
            <JsonReply id={`task-${i}`} json={task.payload} />
          </div>
        {/each}
      </ExperimentSection>
    {/if}
  {/snippet}
</ExperimentFrame>

<StopExperimentDialog target={stopTarget} onConfirm={stop} onClose={() => (stopTrigger = null)} />

{#snippet actions(_run: ExperimentRun)}
  <Chip class="experiment-stop" size="sm" fill="quiet" tone="error" toned onclick={(event) => askStop(event.currentTarget as HTMLElement)}>
    {#snippet lead()}<Square size={11} aria-hidden="true" />{/snippet}
    Stop experiment
  </Chip>
{/snippet}

<style>
  /* The reports, one shown beside this pane at a time: the one shown is marked with the
     console's selection tint. */
  .reports {
    display: grid;
    gap: var(--gap-xs);
    padding-inline: var(--gutter);
  }

  .reports-label {
    padding-bottom: var(--gap-xs);
    color: var(--text-3);
  }

  .report {
    display: grid;
    grid-template-columns: minmax(0, 1fr) auto;
    gap: 2px var(--gap-md);
    align-items: center;
    padding: var(--gap-sm) var(--gap-md);
    border: 1px solid var(--border);
    background: var(--surface-2);
    color: inherit;
    font: inherit;
    text-align: start;
    cursor: pointer;
  }

  .report-name {
    color: var(--text-1);
    font-size: var(--font-md);
    font-weight: 600;
  }

  .report-about {
    grid-column: 1;
    color: var(--text-3);
    font-size: var(--font-sm);
    line-height: 1.4;
  }

  .report :global(.report-go) {
    grid-column: 2;
    grid-row: 1 / span 2;
    color: var(--text-3);
  }

  .report.on {
    background: var(--selected-bg);
  }

  .report.on :global(.report-go) {
    color: var(--accent);
  }

  .report:focus-visible {
    outline: 2px solid var(--focus-ring);
    outline-offset: -2px;
  }

  @media (hover: hover) and (pointer: fine) {
    .report:hover {
      border-color: var(--border-strong);
    }

    .report:hover .report-name {
      color: var(--accent);
    }
  }

  h4 {
    margin: 0;
  }

  h4 {
    color: var(--text-1);
    font-size: var(--font-md);
    font-weight: 600;
    overflow-wrap: anywhere;
  }

  .mono {
    font-family: var(--font-mono);
  }

  .muted {
    color: var(--text-3);
    font-weight: 400;
  }

  .facts {
    display: grid;
    grid-template-columns: max-content minmax(0, 1fr);
    gap: var(--gap-sm) var(--gap-lg);
    margin: 0;
    font-size: var(--font-md);
  }

  .facts dt {
    color: var(--text-3);
  }

  .facts dd {
    margin: 0;
    color: var(--text-1);
    overflow-wrap: anywhere;
  }

  .variant {
    display: inline-flex;
    gap: var(--gap-sm);
    align-items: center;
    min-width: 0;
  }

  .swatch {
    display: inline-block;
    flex: none;
    width: 8px;
    height: 8px;
    border-radius: 2px;
  }

  .table-wrap {
    overflow-x: auto;
  }

  .cells tbody tr:last-child > * {
    border-bottom: 0;
  }

  .cells {
    width: 100%;
    border-collapse: collapse;
    font-size: var(--font-md);
  }

  .cells th,
  .cells td {
    padding: var(--gap-sm) var(--gap-md);
    border-bottom: 1px solid var(--border);
    text-align: start;
    vertical-align: top;
  }

  .cells thead th {
    color: var(--text-3);
    font-size: var(--font-sm);
    font-weight: 500;
    white-space: nowrap;
  }

  .key {
    color: var(--text-2);
    font-weight: 500;
  }

  /* A long value is cut at the cell's end; its whole text is the cell's title and the variant's
     init data below. */
  .value {
    max-width: 32ch;
    overflow: hidden;
    color: var(--text-1);
    text-overflow: ellipsis;
    white-space: nowrap;
  }

  /* Each variant and task its own row of the panel, ruled from the next. */
  .item {
    display: grid;
    gap: var(--gap-sm);
    padding: var(--gap-md);
  }

  .item + .item,
  .table-wrap + .item {
    border-top: 1px solid var(--border);
  }

  .note {
    margin: 0;
    color: var(--text-3);
    font-size: var(--font-md);
  }
</style>
