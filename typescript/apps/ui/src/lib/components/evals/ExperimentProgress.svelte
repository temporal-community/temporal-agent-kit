<script lang="ts">
  /* A running experiment's progress, from its event stream: how many trials have ended and how,
     how many run and are still to start, how it is passing so far, the time and cost left, and
     the same for each agent variant. When every counted trial so far has failed, it says so and
     offers the stop. Once it has closed, the same from its result: how far it got before it
     stopped or completed, how long it ran, and what it cost. */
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
    /** Stopping: asked to stop, nothing more starts. Stopped and completed: it has closed. */
    phase: "running" | "stopping" | "stopped" | "completed";
    /** The first section's number in the pane. */
    index: number;
    onStop?: (trigger: HTMLElement) => void;
  }

  let { run, figures, phase, index, onStop }: Props = $props();

  const live = $derived(phase === "running" || phase === "stopping");
  const stopping = $derived(phase === "stopping");

  const running = $derived(figures.agentRunning + figures.evalRunning);
  const left = $derived(figures.total - figures.ended);

  type Part = { key: string; label: string; n: number };
  type Counts = Pick<ProgressFigures, "outcomes" | "agentRunning" | "evalRunning" | "notStarted">;

  /* A bar's parts, in the order they fill from the start: ended, then running, then not started,
     which is the bar's own track. The overall bar and each agent variant's draw the same parts,
     keyed once by the overall bar's legend. */
  const waitingLabel = $derived(live ? (stopping ? "Won't run" : "Not started") : "Not run");
  const partsOf = (c: Counts): Part[] => [
    { key: "pass", label: "Passed", n: c.outcomes.pass },
    { key: "fail", label: "Failed", n: c.outcomes.fail },
    { key: "agentError", label: "Agent error", n: c.outcomes.agentError },
    { key: "evalError", label: "Eval error", n: c.outcomes.evalError },
    { key: "stopped", label: "Stopped", n: c.outcomes.stopped },
    { key: "agent", label: "Agent running", n: c.agentRunning },
    { key: "eval", label: "Eval suite running", n: c.evalRunning },
    { key: "waiting", label: waitingLabel, n: c.notStarted }
  ];
  const labelOf = (parts: Part[]) =>
    parts
      .filter((p) => p.n > 0)
      .map((p) => `${p.n} ${p.label.toLowerCase()}`)
      .join(", ");

  const parts = $derived(partsOf(figures));
  const legend = $derived(parts.filter((p) => p.n > 0 || p.key === "pass" || p.key === "fail" || p.key === "waiting"));

  const title = $derived(
    phase === "stopping"
      ? `Stopping: ${count(running, "trial")} still settling, ${count(figures.notStarted, "trial")} won't start`
      : phase === "stopped"
        ? `${figures.ended.toLocaleString()} of ${count(figures.total, "trial")} ran before it stopped, ${figures.outcomes.stopped.toLocaleString()} of them cut short; ${figures.notStarted.toLocaleString()} never started`
        : phase === "completed"
          ? `All ${count(figures.total, "trial")} ran`
          : `${figures.ended.toLocaleString()} of ${count(figures.total, "trial")} ended, ${running.toLocaleString()} running, ${figures.notStarted.toLocaleString()} not started`
  );

  const ranFor = $derived(figures.elapsedMs === null ? "—" : formatDuration(figures.elapsedMs / 1000));

  const metrics = $derived<Metric[]>(live ? liveMetrics() : endedMetrics());

  function endedMetrics(): Metric[] {
    return [
      {
        label: "Passed",
        value: figures.counted ? pct(figures.passed / figures.counted) : "—",
        tone: figures.counted ? "strong" : "pending",
        note: figures.counted ? `${figures.passed} of ${count(figures.counted, "counted trial")}, by what Pass counts on the reports` : "No trial was counted"
      },
      {
        label: "Ran for",
        value: ranFor,
        tone: figures.elapsedMs === null ? "pending" : "neutral",
        note: figures.perMinute === null ? "From its start to its close" : `From its start to its close, ${figures.perMinute.toFixed(1)} trials a minute`
      },
      {
        label: "Cost",
        value: usd(figures.costUsd),
        tone: figures.costUsd === null ? "pending" : "cost",
        note: phase === "stopped" ? "The agent's model calls in the trials that ran; trials that never started cost nothing" : "The agent's model calls in every trial"
      }
    ];
  }

  function liveMetrics(): Metric[] {
    return [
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
    ];
  }
</script>

{#if figures.allFailing && phase === "running"}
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
  {@render bar(parts, "bar")}
  <div class="legend" aria-hidden="true">
    {#each legend as item (item.key)}
      <span class="key"><span class={["swatch", item.key]}></span>{item.label} <span class="n">{item.n.toLocaleString()}</span></span>
    {/each}
  </div>
  <MetricStrip grid metrics={metrics} />
  {#snippet footer()}
    {#if live}Time left is the trials still to run at the rate trials have ended so far.{/if}
    Costs are the agent's model calls only, a trial whose usage couldn't be priced counted at its agent variant's mean; evaluator calls are not
    priced.{#if live} The reports beside this fill in as trials end.{/if}
  {/snippet}
</ExperimentSection>

<ExperimentSection
  index={index + 1}
  label="By agent variant"
  title={live ? "How far along each agent variant is, how it is passing, and where its cost is heading" : "How far each agent variant got, how it passed, and what it cost"}
  flush
>
  <div class="table-wrap">
    <table class="cells" aria-label={`Progress by agent variant in ${run.workflow_id}`}>
      <thead>
        <tr>
          <th scope="col">Agent variant</th>
          <th scope="col">Trials</th>
          <th scope="col" class="end">{live ? "Passing so far" : "Passed"}</th>
          <th scope="col" class="end">{live ? "Cost so far" : "Cost"}</th>
          {#if live}<th scope="col" class="end">Projected</th>{/if}
        </tr>
      </thead>
      <tbody>
        {#each figures.variants as p, i (p.variant)}
          <tr>
            <th scope="row"><span class="variant"><span class="swatch" style:background={variantHue(i)}></span><span class="mono name">{p.variant}</span></span></th>
            <td>
              <span class="trials">
                {@render bar(partsOf(p), "mini")}
                <span class="figure">{p.ended}/{p.trials}</span>
              </span>
            </td>
            <td class="end">
              <span class="figure" title={p.counted ? `${p.passed} of ${count(p.counted, "counted trial")}` : "None counted yet"}>{p.counted ? pct(p.passed / p.counted) : "—"}</span>
            </td>
            <td class="end"><span class="figure muted">{usd(p.costUsd)}</span></td>
            {#if live}<td class="end"><span class="figure muted">{usd(p.projectedUsd)}</span></td>{/if}
          </tr>
        {/each}
      </tbody>
    </table>
  </div>
</ExperimentSection>

{#snippet bar(parts: Part[], size: "bar" | "mini")}
  <span class={size} role="img" aria-label={labelOf(parts)}>
    {#each parts as part (part.key)}
      {#if part.n > 0}<span class={["segment", part.key]} style:flex-grow={part.n}></span>{/if}
    {/each}
  </span>
{/snippet}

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

  .pass {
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

  .segment.agent,
  .segment.eval {
    animation: running-breathe var(--duration-shimmer) var(--ease-in-out) infinite;
  }

  @keyframes running-breathe {
    50% {
      opacity: 0.45;
    }
  }

  @media (prefers-reduced-motion: reduce) {
    .segment.agent,
    .segment.eval {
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
