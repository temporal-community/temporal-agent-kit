<script lang="ts" module>
  import type { CheckFix, CheckHealth, FixStep } from "$lib/state/experimentStats";

  /* The waterfall's frame, in its own units. */
  const W = 520;
  const H = 220;
  const L = 36;
  const R = 8;
  const T = 18;
  const B = 4;
  const yOf = (v: number) => H - B - Math.max(0, Math.min(1, v)) * (H - T - B);

  interface Bar {
    step: FixStep;
    x: number;
    width: number;
    total: boolean;
    label: string;
    /* What the axis under the bar shows: the step's number in the key for a check, else its label. */
    mark: string;
    value: string;
  }

  function barsOf(steps: FixStep[]): Bar[] {
    const slot = (W - L - R) / Math.max(1, steps.length);
    return steps.map((step, i) => {
      const total = step.check === null;
      const label = total ? (i === 0 ? "Observed" : "All fixed") : step.check!;
      return {
        step,
        x: L + i * slot + slot * 0.18,
        width: slot * 0.64,
        total,
        label,
        mark: total ? label : String(i),
        value: total ? pctOf(step.to) : ptsOf(step.to - step.from)
      };
    });
  }

  /* The HTML axis under the waterfall sits inside the plot's frame, so its columns line up with the bars. */
  const axisInset = `padding-inline: ${((L / W) * 100).toFixed(2)}% ${((R / W) * 100).toFixed(2)}%`;

  const pctOf = (v: number) => `${Math.round(v * 100)}%`;
  const ptsOf = (v: number) => {
    const r = Math.round(v * 100);
    return `${r >= 0 ? "+" : "−"}${Math.abs(r)}`;
  };

  /* A histogram of one check's numeric values around its limit. */
  function histogram(values: number[], limit: number, band: number) {
    const lo = Math.min(...values, limit - band * 2);
    const hi = Math.max(...values, limit + band * 2);
    const bins = 16;
    const width = (hi - lo) / bins || 1;
    const counts = Array.from({ length: bins }, (_, i) => ({ from: lo + i * width, to: lo + (i + 1) * width, n: 0 }));
    for (const v of values) counts[Math.min(bins - 1, Math.floor((v - lo) / width))].n++;
    return { lo, hi, counts, max: Math.max(1, ...counts.map((c) => c.n)) };
  }

</script>

<script lang="ts">
  /* Why one agent variant's suite verdict fails: what its pass^k would be with each check's
     failures counted as passes, which checks fail together, and how far each evaluator's signal
     can be trusted. The recount assumes the checks are independent: a real fix can move other
     checks too, so every gain is an upper bound, not a prediction. Ranges are 90% bootstrap
     intervals over tasks and the trials within them. */
  import type { AgentApi } from "$lib/api/client";
  import DataTable, { type DataColumn } from "$lib/components/primitives/DataTable.svelte";
  import Reading from "$lib/components/primitives/Reading.svelte";
  import { checkHealth, checkValues, diagnosticsOf } from "$lib/state/experimentStats";
  import { experiments } from "$lib/state/experiments.svelte";
  import ExperimentControls from "./ExperimentControls.svelte";
  import ExperimentSection from "./ExperimentSection.svelte";
  import ExperimentFrame, { type ExperimentView } from "./ExperimentFrame.svelte";
  import { count, pct, pts } from "./experimentFormat";

  let { api, onNewExperiment }: { api?: AgentApi; onNewExperiment?: () => void } = $props();

  const variantOf = (view: ExperimentView) =>
    experiments.diagnosticsVariant && view.matrix.variants.includes(experiments.diagnosticsVariant) ? experiments.diagnosticsVariant : view.matrix.variants[0];

  const fixColumns = (k: number): DataColumn<CheckFix>[] => [
    { id: "check", header: "Check", value: (f) => f.check, cell: checkCell, rowHeader: true, size: 180, minSize: 120 },
    { id: "gain", header: `pass^${k} if fixed alone`, value: (f) => f.gain, cell: gainCell, align: "end", size: 150, tip: "This check's failures counted as passes, every other check as it was" },
    { id: "sole", header: "Sole blocker", value: (f) => f.sole, cell: soleCell, align: "end", size: 104, tip: "Failed trials this check alone failed", hideBelow: 520 },
    { id: "credit", header: "Credit", value: (f) => f.credit, cell: creditCell, align: "end", size: 88, tip: "Each failed trial split evenly among the checks that failed in it", hideBelow: 600 },
    { id: "top", header: "Top fix in", value: (f) => f.topShare, cell: topCell, align: "end", size: 96, tip: "How often this check is the single best fix across resampled experiments" }
  ];

  const HEALTH_COLUMNS: DataColumn<CheckHealth>[] = [
    { id: "check", header: "Check", value: (h) => h.check, cell: healthCheckCell, rowHeader: true, size: 180, minSize: 120 },
    { id: "rate", header: "Pass rate", value: (h) => h.passRate ?? -1, cell: rateCell, align: "end", size: 88, tip: "Passes over passes and fails, every agent variant: errors and skips left out" },
    { id: "spread", header: "Variant spread", value: (h) => h.spread ?? -1, cell: spreadCell, align: "end", size: 112, tip: "The best agent variant's pass rate less the worst's. Near zero: the check scores them alike" },
    { id: "near", header: "Near limit", value: (h) => h.nearShare ?? -1, cell: nearCell, align: "end", size: 96, tip: "Values within 10% of the check's limit: a small change in a reply can flip them" },
    { id: "errors", header: "Eval errors", value: (h) => h.errors, cell: errorsCell, align: "end", size: 96, tip: "Results whose evaluator or rule errored" },
    { id: "skips", header: "Skipped", value: (h) => h.skips, cell: skipsCell, align: "end", size: 88, tip: "Results whose evaluator found nothing to score, such as no reply: no fault, but no signal either" }
  ];
</script>

<ExperimentFrame {api} {onNewExperiment}>
  {#snippet children(view: ExperimentView)}
    {@const variant = variantOf(view)}
    {@const diag = diagnosticsOf(view.result, view.matrix, variant, view.checks, view.k, experiments.policy)}
    {@const health = checkHealth(view.result, view.matrix, view.checks)}
    {@const top = diag.fixes[0]}
    <ExperimentControls {view} show={["variant", "k", "policy"]} />

    {#if !view.checks.length}
      <p class="pad quiet">This suite has no checks, so its verdict is never pass or fail: there is nothing to recount.</p>
    {:else}
      <div class="pad">
        <Reading
          label={`Suite pass^${view.k}, ${variant}`}
          headline={[
            { label: "Observed", value: pct(diag.observed), tone: "strong", note: `90% interval ${pct(diag.observedInterval.low)}–${pct(diag.observedInterval.high)}` },
            { label: "Every check fixed", value: pct(diag.steps.at(-1)?.to ?? diag.observed) },
            ...(top && top.gain > 0 ? [{ label: `Fix ${top.check} first`, value: pts(top.gain), note: `Top fix in ${pct(top.topShare)} of resampled experiments` }] : [])
          ]}
        />
      </div>

      <ExperimentSection index={1} label="What to fix first: fixed in order" title={`Suite pass^${view.k} for ${variant} as checks are fixed one after another, each bar adding to the fixes before it`}>
        {@const bars = barsOf(diag.steps)}
        {@const fixes = bars.filter((bar) => !bar.total)}
        <figure class="chart">
          <div class="plot">
            <svg viewBox={`0 0 ${W} ${H}`} role="img" aria-label={`Suite pass^${view.k} observed, then with each check's failures counted as passes in order of greatest gain${fixes.length ? `: ${fixes.map((bar) => bar.label).join(", ")}` : ""}`}>
              {#each [0, 0.5, 1] as v (v)}
                <line class="grid" x1={L} x2={W - R} y1={yOf(v)} y2={yOf(v)} />
                <text class="tick" x={L - 6} y={yOf(v) + 3} text-anchor="end">{pctOf(v)}</text>
              {/each}
              {#each bars as bar, i (i)}
                {@const top = yOf(Math.max(bar.step.from, bar.step.to))}
                {@const height = Math.max(1.5, Math.abs(yOf(bar.step.from) - yOf(bar.step.to)))}
                {@const mid = bar.x + bar.width / 2}
                <rect class={["bar", bar.total ? "total" : "gain"]} x={bar.x} y={top} width={bar.width} {height}><title>{bar.label}</title></rect>
                <line class="whisker" x1={mid} x2={mid} y1={yOf(bar.step.interval.high)} y2={yOf(bar.step.interval.low)} />
                <text class="value" x={mid} y={Math.min(top, yOf(bar.step.interval.high)) - 5} text-anchor="middle">{bar.value}</text>
              {/each}
            </svg>
            <ol class="axis" style={`grid-template-columns: repeat(${bars.length}, minmax(0, 1fr)); ${axisInset}`} aria-hidden="true">
              {#each bars as bar, i (i)}
                <li class={["mark", !bar.total && "mono"]} title={bar.label}>{bar.mark}</li>
              {/each}
            </ol>
          </div>
          {#if fixes.length}
            <ol class="key" aria-label="Checks in the order fixed">
              {#each fixes as bar (bar.label)}
                <li>
                  <span class="key-mark mono">{bar.mark}</span>
                  <span class="key-name mono" title={bar.label}>{bar.label}</span>
                  <span class="key-gain mono">{bar.value}</span>
                </li>
              {/each}
            </ol>
          {/if}
        </figure>
        {#snippet footer()}
          Each bar adds one check's failures counted as passes, in order of greatest gain; the line on a bar spans its 90% interval over {count(diag.resamples, "resampled experiment")}. Upper bounds: a real fix can move the other checks too.
        {/snippet}
      </ExperimentSection>

      <ExperimentSection index={2} label="Checks by gain: each fixed alone" title={`What fixing each check alone, with every other check as it was, would add to pass^${view.k}, and how sure that is`} flush>
        <DataTable
          label="Checks by gain"
          rows={diag.fixes}
          columns={fixColumns(view.k)}
          rowKey={(f) => f.check}
          fit
          selected={experiments.criterion.kind === "check" ? experiments.criterion.name : null}
          onRowClick={(f) => (experiments.criterion = { kind: "check", name: f.check })}
          rowProps={(f) => ({ title: `${f.check}: score Results by this check` })}
        />
        {#snippet footer()}
          {#if diag.lost}
            {count(diag.lost, "failed trial")} of {diag.failedTrials} ended before any check could pass or fail it ({experiments.policy === "fail" ? "agent errors and eval errors" : "agent errors"}); fixing checks can't recover {diag.lost === 1 ? "it" : "them"}.
          {:else}
            Pick a check to score Results by it alone.
          {/if}
        {/snippet}
      </ExperimentSection>

      <ExperimentSection index={3} label="Failing together" title={`Failed trials of ${variant}, by the set of checks that failed in each`}>
        {#if diag.combos.length || diag.lost}
          {@const most = Math.max(1, ...diag.combos.map((c) => c.trials), diag.lost)}
          <ul class="combos">
            {#each diag.combos as combo (combo.checks.join("+"))}
              <li>
                <span class="combo-name mono" title={combo.checks.join(" + ")}>{combo.checks.join(" + ")}</span>
                <span class="track"><span class="fill" style:width={`${(combo.trials / most) * 100}%`}></span></span>
                <span class="figure">{combo.trials}</span>
              </li>
            {/each}
            {#if diag.lost}
              <li>
                <span class="combo-name">Lost before any check</span>
                <span class="track"><span class="fill lost" style:width={`${(diag.lost / most) * 100}%`}></span></span>
                <span class="figure">{diag.lost}</span>
              </li>
            {/if}
          </ul>
        {:else}
          <p class="quiet">No counted trial of {variant} failed.</p>
        {/if}
        {#snippet footer()}A one-check row is a trial that check alone failed.{/snippet}
      </ExperimentSection>

      <ExperimentSection index={4} label="Can you trust the signal" title="Each check's pass rate, how far it separates the agent variants, how many values sit near its limit, and its errors and skips" flush>
        <DataTable label="Evaluator health" rows={health} columns={HEALTH_COLUMNS} rowKey={(h) => h.check}
          fit
          selected={experiments.criterion.kind === "check" ? experiments.criterion.name : null}
          onRowClick={(h) => (experiments.criterion = { kind: "check", name: h.check })}
          rowProps={(h) => ({ title: `${h.check}: score Results by this check` })}
        />
      </ExperimentSection>

      {@const limited = health.filter((h) => h.limit !== null).map((h) => ({ h, values: checkValues(view.result, variant, h.check) })).filter((c) => c.values.length)}
      {#if limited.length}
        <ExperimentSection index={5} label="Values against the limit" title={`${variant}'s values for each check with a limit`}>
          {#each limited as { h, values } (h.check)}
            {@const hist = histogram(values, h.limit!, h.nearBand!)}
            {@const x = (v: number) => 8 + ((v - hist.lo) / (hist.hi - hist.lo || 1)) * (W - 16)}
            <figure class="chart">
              <figcaption class="kicker">{h.check} values, {variant}</figcaption>
              <svg viewBox={`0 0 ${W} 96`} role="img" aria-label={`${h.check} values for ${variant}, against its limit of ${h.limit}`}>
                <rect class="band" x={x(h.limit! - h.nearBand!)} y="4" width={x(h.limit! + h.nearBand!) - x(h.limit! - h.nearBand!)} height="68" />
                {#each hist.counts as bin, i (i)}
                  {@const height = (bin.n / hist.max) * 64}
                  <rect class={["bin", bin.from >= h.limit! && "over"]} x={x(bin.from) + 1} y={72 - height} width={Math.max(1, x(bin.to) - x(bin.from) - 2)} {height}><title>{`${Math.round(bin.from)}–${Math.round(bin.to)}: ${bin.n}`}</title></rect>
                {/each}
                <line class="limit" x1={x(h.limit!)} x2={x(h.limit!)} y1="0" y2="76" />
                <text class="tick" x={x(h.limit!)} y="90" text-anchor="middle">limit {h.limit}</text>
                <text class="tick" x="8" y="90">{Math.round(hist.lo)}</text>
                <text class="tick" x={W - 8} y="90" text-anchor="end">{Math.round(hist.hi)}</text>
              </svg>
            </figure>
          {/each}
          {#snippet footer()}The shaded band is within 10% of each limit, where a small change in a reply can flip the check; bars past the limit are values over it.{/snippet}
        </ExperimentSection>
      {/if}
    {/if}
  {/snippet}
</ExperimentFrame>

{#snippet checkCell(f: CheckFix)}<span class="name mono">{f.check}</span>{/snippet}
{#snippet gainCell(f: CheckFix)}
  <span class="figure strong">{pts(f.gain)}</span>
  <span class="figure muted interval">{pts(f.interval.low)} to {pts(f.interval.high)}</span>
{/snippet}
{#snippet soleCell(f: CheckFix)}<span class="figure muted">{f.sole}</span>{/snippet}
{#snippet creditCell(f: CheckFix)}<span class="figure muted">{Math.round(f.credit * 10) / 10}</span>{/snippet}
{#snippet topCell(f: CheckFix)}<span class={["figure", f.topShare >= 0.9 ? "strong" : "muted"]}>{pct(f.topShare)}</span>{/snippet}

{#snippet healthCheckCell(h: CheckHealth)}<span class="name mono">{h.check}</span>{/snippet}
{#snippet errorsCell(h: CheckHealth)}<span class={["figure", h.errors ? "warn" : "muted"]}>{h.errors} / {h.ran}</span>{/snippet}
{#snippet skipsCell(h: CheckHealth)}<span class="figure muted">{h.skips} / {h.ran}</span>{/snippet}
{#snippet rateCell(h: CheckHealth)}<span class="figure muted">{pct(h.passRate)}</span>{/snippet}
{#snippet spreadCell(h: CheckHealth)}<span class="figure muted">{h.spread === null ? "—" : pts(h.spread).replace("+", "")}</span>{/snippet}
{#snippet nearCell(h: CheckHealth)}<span class="figure muted">{h.limit === null ? "no limit" : pct(h.nearShare)}</span>{/snippet}

<style>

  .pad {
    padding-inline: var(--gutter);
  }


  .mono {
    font-family: var(--font-mono);
  }

  .name {
    overflow: hidden;
    color: var(--text-1);
    font-size: var(--font-md);
    font-weight: 650;
    text-overflow: ellipsis;
    white-space: nowrap;
  }

  .figure {
    font-family: var(--font-mono);
    font-size: var(--font-md);
    font-variant-numeric: tabular-nums;
  }

  .strong {
    color: var(--text-1);
    font-weight: 650;
  }

  .muted {
    color: var(--text-2);
  }

  .warn {
    color: var(--warning);
  }

  .interval {
    margin-inline-start: var(--gap-sm);
    color: var(--text-3);
    font-size: var(--font-sm);
  }

  .quiet {
    margin: 0;
    color: var(--text-3);
    font-size: var(--font-sm);
    line-height: 1.6;
  }

  .chart {
    margin: 0;
    display: grid;
    gap: var(--gap-sm);
  }

  .plot {
    max-width: 680px;
  }

  .plot svg {
    display: block;
    width: 100%;
    height: auto;
  }

  /* One column per bar, so a label can only shorten inside its own column, never run into the next. */
  .axis {
    display: grid;
    margin: 0;
    list-style: none;
  }

  .mark {
    overflow: hidden;
    padding-inline: var(--gap-2xs);
    color: var(--text-3);
    font-size: var(--font-xs);
    text-align: center;
    text-overflow: ellipsis;
    white-space: nowrap;
  }

  .key {
    display: grid;
    grid-template-columns: repeat(auto-fill, minmax(14rem, 1fr));
    gap: var(--gap-2xs) var(--gap-lg);
    margin: 0;
    padding: 0;
    list-style: none;
    font-size: var(--font-sm);
  }

  .key li {
    display: grid;
    grid-template-columns: 2ch minmax(0, 1fr) auto;
    gap: var(--gap-sm);
    align-items: baseline;
  }

  .key-mark {
    color: var(--text-3);
    text-align: end;
  }

  .key-name {
    overflow: hidden;
    color: var(--text-1);
    text-overflow: ellipsis;
    white-space: nowrap;
  }

  .key-gain {
    color: var(--text-2);
    font-variant-numeric: tabular-nums;
  }


  .grid {
    stroke: var(--border);
  }

  .tick {
    fill: var(--text-3);
    font-size: 10px;
  }

  .value {
    fill: var(--text-2);
    font-family: var(--font-mono);
    font-size: 10px;
  }

  .bar.total {
    fill: color-mix(in srgb, var(--accent) 70%, var(--surface-1));
  }

  .bar.gain {
    fill: color-mix(in srgb, var(--success) 55%, var(--surface-1));
  }

  .whisker {
    stroke: var(--text-1);
    stroke-width: 1.25;
  }

  .combos {
    display: grid;
    gap: var(--gap-xs);
    margin: 0;
    list-style: none;
  }

  .combos li {
    display: grid;
    grid-template-columns: minmax(0, 14rem) minmax(0, 1fr) 3ch;
    gap: var(--gap-md);
    align-items: center;
    font-size: var(--font-md);
  }

  .combo-name {
    overflow: hidden;
    color: var(--text-2);
    text-overflow: ellipsis;
    white-space: nowrap;
  }

  .track {
    height: 8px;
    border-radius: var(--radius-xs);
    background: var(--surface-2);
  }

  .fill {
    display: block;
    height: 100%;
    border-radius: var(--radius-xs);
    background: color-mix(in srgb, var(--accent) 70%, var(--surface-1));
  }

  .fill.lost {
    background: var(--error);
  }

  .band {
    fill: color-mix(in srgb, var(--warning) 14%, transparent);
  }

  .bin {
    fill: color-mix(in srgb, var(--accent) 60%, var(--surface-1));
  }

  .bin.over {
    fill: color-mix(in srgb, var(--error) 60%, var(--surface-1));
  }

  .limit {
    stroke: var(--text-1);
    stroke-dasharray: 3 3;
  }
</style>
