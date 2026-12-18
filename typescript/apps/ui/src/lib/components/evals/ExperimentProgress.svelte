<script lang="ts">
  /* A running experiment's progress, from its event stream: how many trials have ended and how,
     how many run and are still to start, how it is passing so far, the time and cost left, and
     the same for each agent variant. When every counted trial so far has failed, it says so and
     offers the stop. */
  import type { ExperimentRun } from "$lib/api/types";
  import Chip from "$lib/components/primitives/Chip.svelte";
  import MetricStrip from "$lib/components/primitives/MetricStrip.svelte";
  import type { Metric } from "$lib/components/primitives/metrics";
  import { ESTIMATE_AFTER, type ProgressFigures } from "$lib/state/experimentProgress";
  import { formatDuration } from "$lib/state/replayLog";
  import ExperimentSection from "./ExperimentSection.svelte";
  import { count, pct, usd, variantHue } from "./experimentFormat";

  interface Props {
    run: ExperimentRun;
    figures: ProgressFigures;
    /** Whether the experiment has been asked to stop: nothing more will start. */
    stopping: boolean;
    /** The first section's number in the pane. */
    index: number;
    onStop?: (trigger: HTMLElement) => void;
  }

  let { run, figures, stopping, index, onStop }: Props = $props();

  const running = $derived(figures.agentRunning + figures.evalRunning);
  const left = $derived(figures.total - figures.ended);

  /* The bar's parts, in the order they fill from the start: ended, then running, then not
     started, which is the bar's own track. */
  const segments = $derived([
    { key: "pass", label: "Passed", n: figures.outcomes.pass },
    { key: "fail", label: "Failed", n: figures.outcomes.fail },
    { key: "agentError", label: "Agent error", n: figures.outcomes.agentError },
    { key: "evalError", label: "Eval error", n: figures.outcomes.evalError },
    { key: "stopped", label: "Stopped", n: figures.outcomes.stopped },
    { key: "agent", label: "Agent running", n: figures.agentRunning },
    { key: "eval", label: "Eval suite running", n: figures.evalRunning }
  ]);
  const legend = $derived([
    ...segments.filter((s) => s.n > 0 || s.key === "pass" || s.key === "fail"),
    { key: "waiting", label: stopping ? "Won't run" : "Not started", n: figures.notStarted }
  ]);
  const barLabel = $derived(legend.map((s) => `${s.n} ${s.label.toLowerCase()}`).join(", "));

  const title = $derived(
    stopping
      ? `Stopping: ${count(running, "trial")} still settling, ${count(figures.notStarted, "trial")} won't start`
      : `${figures.ended.toLocaleString()} of ${count(figures.total, "trial")} ended, ${running.toLocaleString()} running, ${figures.notStarted.toLocaleString()} not started`
  );

  const metrics = $derived<Metric[]>([
    {
      label: "Passing so far",
      value: figures.counted ? pct(figures.passed / figures.counted) : "—",
      tone: figures.counted ? "strong" : "pending",
      note: figures.counted ? `${figures.passed} of ${count(figures.counted, "counted trial")}, by what Pass counts on the reports` : "No trial has ended yet"
    },
    {
      label: "Time left",
      value: stopping ? "Stopping" : figures.leftMs === null ? "—" : `≈ ${formatDuration(figures.leftMs / 1000)}`,
      tone: figures.leftMs === null ? "pending" : "neutral",
      note: stopping
        ? "No further trial starts"
        : figures.leftMs === null || figures.perMinute === null || figures.elapsedMs === null
          ? `Estimated once ${ESTIMATE_AFTER} trials have ended`
          : `${count(left, "trial")} left at ${figures.perMinute.toFixed(1)} a minute, the rate in its ${formatDuration(figures.elapsedMs / 1000)} so far`
    },
    {
      label: "Cost so far",
      value: usd(figures.costUsd),
      tone: figures.costUsd === null ? "pending" : "cost",
      note: `The agent's model calls in ${count(figures.ended, "ended trial")}`
    },
    {
      label: stopping ? "Final cost" : "Projected cost",
      value: usd(figures.projectedUsd),
      tone: figures.projectedUsd === null ? "pending" : "cost",
      note: figures.projectedUsd === null ? "Projected once each agent variant has a priced trial" : stopping ? "Trials that won't run cost nothing" : "If each trial left costs its agent variant's mean so far"
    }
  ]);
</script>

{#if figures.allFailing && !stopping}
  <div class="pad">
    <div class="callout-warning failing" role="alert">
      <div class="failing-text">
        <strong>None of the {count(figures.counted, "counted trial")} so far passed.</strong>
        {count(left, "trial")}
        {left === 1 ? "is" : "are"} still to run{#if figures.leftMs !== null}, about {formatDuration(figures.leftMs / 1000)}{/if}{#if figures.projectedUsd !== null && figures.costUsd !== null}
          and {usd(Math.max(0, figures.projectedUsd - figures.costUsd))} more{/if}. Stopping keeps every trial that has ended.
      </div>
      {#if onStop}
        <Chip size="sm" fill="solid" tone="error" onclick={(event) => onStop(event.currentTarget as HTMLElement)}>Stop experiment</Chip>
      {/if}
    </div>
  </div>
{/if}

<ExperimentSection {index} label="Progress" {title}>
  <div class="bar" role="img" aria-label={barLabel}>
    {#each segments as segment (segment.key)}
      {#if segment.n > 0}
        <span class={["segment", segment.key]} style:flex-grow={segment.n}></span>
      {/if}
    {/each}
    {#if figures.notStarted > 0}<span class="segment waiting" style:flex-grow={figures.notStarted}></span>{/if}
  </div>
  <div class="legend" aria-hidden="true">
    {#each legend as item (item.key)}
      <span class="key"><span class={["swatch", item.key]}></span>{item.label} <span class="n">{item.n.toLocaleString()}</span></span>
    {/each}
  </div>
  <MetricStrip grid metrics={metrics} />
  {#snippet footer()}
    Time left is the trials still to run at the rate trials have ended so far. Costs are the agent's model calls only, a trial whose usage
    couldn't be priced counted at its agent variant's mean; evaluator calls are not priced. The reports beside this fill in as trials end.
  {/snippet}
</ExperimentSection>

<ExperimentSection index={index + 1} label="By agent variant" title="How far along each agent variant is, how it is passing, and where its cost is heading" flush>
  <div class="table-wrap">
    <table class="cells" aria-label={`Progress by agent variant in ${run.workflow_id}`}>
      <thead>
        <tr>
          <th scope="col">Agent variant</th>
          <th scope="col">Trials</th>
          <th scope="col" class="end">Passing so far</th>
          <th scope="col" class="end">Cost so far</th>
          <th scope="col" class="end">Projected</th>
        </tr>
      </thead>
      <tbody>
        {#each figures.variants as p, i (p.variant)}
          <tr>
            <th scope="row"><span class="variant"><span class="swatch" style:background={variantHue(i)}></span><span class="mono name">{p.variant}</span></span></th>
            <td>
              <span class="trials">
                <span class="mini" aria-hidden="true">
                  <span class="segment ended" style:flex-grow={p.ended}></span>
                  <span class="segment agent" style:flex-grow={p.running}></span>
                  <span class="segment waiting" style:flex-grow={Math.max(0, p.trials - p.ended - p.running)}></span>
                </span>
                <span class="figure">{p.ended}/{p.trials}</span>
              </span>
            </td>
            <td class="end">
              <span class="figure" title={p.counted ? `${p.passed} of ${count(p.counted, "counted trial")}` : "None counted yet"}>{p.counted ? pct(p.passed / p.counted) : "—"}</span>
            </td>
            <td class="end"><span class="figure muted">{usd(p.costUsd)}</span></td>
            <td class="end"><span class="figure muted">{usd(p.projectedUsd)}</span></td>
          </tr>
        {/each}
      </tbody>
    </table>
  </div>
</ExperimentSection>

<style>
  .pad {
    padding-inline: var(--gutter);
  }

  .mono {
    font-family: var(--font-mono);
  }

  .failing {
    display: flex;
    flex-wrap: wrap;
    gap: var(--gap-md);
    align-items: center;
    justify-content: space-between;
    font-size: var(--font-md);
  }

  .failing-text {
    flex: 1 1 24rem;
    min-width: 0;
  }

  .failing strong {
    color: var(--text-1);
    font-weight: 600;
  }

  /* Square, like the rest of the console; a ruled track the ended trials fill from the start. */
  .bar,
  .mini {
    display: flex;
    overflow: hidden;
    background: var(--surface-3);
  }

  .bar {
    height: 12px;
  }

  .mini {
    flex: 1 1 auto;
    min-width: 40px;
    height: 6px;
  }

  .segment {
    flex-basis: 0;
    min-width: 0;
  }

  .pass,
  .ended {
    background: var(--success);
  }

  .fail {
    background: var(--text-3);
  }

  .agentError {
    background: var(--error);
  }

  .evalError {
    background: color-mix(in srgb, var(--text-3) 45%, var(--surface-3));
  }

  .stopped {
    background: var(--warning);
  }

  .agent {
    background: var(--accent);
  }

  .eval {
    background: var(--accent-soft);
  }

  .waiting {
    background: var(--surface-3);
  }

  .bar .agent,
  .bar .eval,
  .mini .agent {
    animation: running-breathe var(--duration-shimmer) var(--ease-in-out) infinite;
  }

  @keyframes running-breathe {
    50% {
      opacity: 0.45;
    }
  }

  @media (prefers-reduced-motion: reduce) {
    .bar .agent,
    .bar .eval,
    .mini .agent {
      animation: none;
    }
  }

  .legend {
    display: flex;
    flex-wrap: wrap;
    gap: var(--gap-xs) var(--gap-lg);
    color: var(--text-2);
    font-size: var(--font-sm);
  }

  .key {
    display: inline-flex;
    gap: var(--gap-sm);
    align-items: center;
  }

  .legend .swatch {
    display: inline-block;
    flex: none;
    width: 10px;
    height: 10px;
  }

  .legend .swatch.waiting {
    box-shadow: inset 0 0 0 1px var(--border-strong);
  }

  .n {
    color: var(--text-1);
    font-family: var(--font-mono);
    font-variant-numeric: tabular-nums;
  }

  .table-wrap {
    overflow-x: auto;
  }

  .cells {
    width: 100%;
    min-width: 32rem;
    border-collapse: collapse;
    font-size: var(--font-md);
  }

  .cells th,
  .cells td {
    padding: var(--gap-sm) var(--gap-md);
    border-bottom: 1px solid var(--border);
    text-align: start;
    vertical-align: middle;
  }

  .cells tbody tr:last-child > * {
    border-bottom: 0;
  }

  .cells thead th {
    color: var(--text-3);
    font-size: var(--font-sm);
    font-weight: 500;
    white-space: nowrap;
  }

  .cells .end {
    text-align: end;
  }

  .variant {
    display: inline-flex;
    gap: var(--gap-sm);
    align-items: center;
    min-width: 0;
  }

  .variant .swatch {
    display: inline-block;
    flex: none;
    width: 8px;
    height: 8px;
    border-radius: 2px;
  }

  .name {
    overflow: hidden;
    color: var(--text-1);
    font-size: var(--font-md);
    font-weight: 650;
    text-overflow: ellipsis;
    white-space: nowrap;
  }

  .trials {
    display: flex;
    gap: var(--gap-sm);
    align-items: center;
    min-width: 0;
  }

  .figure {
    font-family: var(--font-mono);
    font-size: var(--font-md);
    font-variant-numeric: tabular-nums;
    white-space: nowrap;
  }

  .muted {
    color: var(--text-2);
  }
</style>
