<script lang="ts" module>
  import type { ModelTotal, VariantCost } from "$lib/state/experimentStats";

  /** One agent variant's row: its cost, its score at k, and where it sits against the others. */
  export interface CostRow {
    cost: VariantCost;
    index: number;
    score: number | null;
    dominatedBy: string | null;
    reference: VariantCost;
    referenceScore: number | null;
    isReference: boolean;
  }

  /* The frontier chart's frame, in its own units. */
  const W = 520;
  const H = 240;
  const L = 44;
  const R = 16;
  const T = 16;
  const B = 36;
</script>

<script lang="ts">
  /* What an experiment's agent variants cost: model usage read from each trial's events after the
     agent closed, subagents included, priced when the trial ran, so what was spent never changes.
     Evaluator usage is not recorded yet, so every figure is the agent's alone. */
  import type { AgentApi } from "$lib/api/client";
  import DataTable, { type DataColumn } from "$lib/components/primitives/DataTable.svelte";
  import Reading from "$lib/components/primitives/Reading.svelte";
  import { cellsOf, dominatedBy, modelTotals, pricingSources, scoredOf, usageOf, variantCosts, variantScores } from "$lib/state/experimentStats";
  import { experiments } from "$lib/state/experiments.svelte";
  import ExperimentControls from "./ExperimentControls.svelte";
  import ExperimentSection from "./ExperimentSection.svelte";
  import ExperimentFrame, { type ExperimentView } from "./ExperimentFrame.svelte";
  import { count, pct, pts, signedUsd, tokens, usd, variantHue } from "./experimentFormat";
  import { SvelteSet } from "svelte/reactivity";

  let { api, onNewExperiment }: { api?: AgentApi; onNewExperiment?: () => void } = $props();

  function rowsOf(view: ExperimentView): CostRow[] {
    const options = { criterion: experiments.criterion, policy: experiments.policy };
    const costs = variantCosts(view.result, view.matrix, experiments.criterion);
    const scores = variantScores(cellsOf(view.result, view.matrix, options), view.matrix, view.k).map((s) => s.hatK[view.k - 1] ?? null);
    const dominated = dominatedBy(costs.map((c, i) => ({ cost: c.meanUsd, score: scores[i] })));
    const ref = Math.max(0, view.matrix.variants.indexOf(experiments.costReference ?? ""));
    return costs.map((cost, index) => ({
      cost,
      index,
      score: scores[index],
      dominatedBy: dominated[index] >= 0 ? costs[dominated[index]].variant : null,
      reference: costs[ref],
      referenceScore: scores[ref],
      isReference: index === ref
    }));
  }

  const frontierStatus = (row: CostRow) =>
    row.cost.meanUsd === null || row.score === null ? "—" : row.dominatedBy ? `Dominated by ${row.dominatedBy}` : "On the frontier";

  /* Sized so the four columns every reader needs fit a 500px table, then each of the others shows
     only once the table is wide enough for it: a column adds its size plus the gutter before it. */
  const VARIANT_COLUMNS = (k: number): DataColumn<CostRow>[] => [
    { id: "variant", header: "Agent variant", value: (r) => r.cost.variant, cell: variantCell, rowHeader: true, size: 140, minSize: 112 },
    { id: "calls", header: "Calls / trial", value: (r) => r.cost.calls, cell: callsCell, align: "end", size: 88, hideBelow: 950 },
    { id: "tokens", header: "Tokens / trial", value: (r) => r.cost.input + r.cost.cached + r.cost.output, cell: tokensCell, size: 180, minSize: 140, hideBelow: 700 },
    { id: "cost", header: "Cost / trial", value: (r) => r.cost.meanUsd ?? -1, cell: costCell, align: "end", size: 140 },
    { id: "perPass", header: "Cost / passing trial", value: (r) => r.cost.perPassUsd ?? -1, cell: perPassCell, align: "end", size: 120, hideBelow: 840 },
    { id: "failed", header: "On failed trials", value: (r) => (r.cost.failedUsd ?? 0) / (r.cost.totalUsd || 1), cell: failedCell, align: "end", size: 104, hideBelow: 1070 },
    { id: "score", header: `pass^${k}`, value: (r) => r.score ?? -1, cell: scoreCell, align: "end", size: 72 },
    { id: "total", header: "Total", value: (r) => r.cost.totalUsd ?? -1, cell: totalCell, align: "end", size: 88 }
  ];

  const COMPARE_COLUMNS = (k: number): DataColumn<CostRow>[] => [
    { id: "variant", header: "Agent variant", value: (r) => r.cost.variant, cell: variantCell, rowHeader: true, size: 168, minSize: 120 },
    { id: "dCost", header: "Δ cost / trial", value: (r) => (r.cost.meanUsd ?? 0) - (r.reference.meanUsd ?? 0), cell: deltaCostCell, align: "end", size: 140 },
    { id: "dScore", header: `Δ pass^${k}`, value: (r) => (r.score ?? 0) - (r.referenceScore ?? 0), cell: deltaScoreCell, align: "end", size: 96 },
    { id: "frontier", header: "Frontier", value: frontierStatus, cell: frontierCell, size: 200, tip: "Dominated: another agent variant costs no more per trial and scores at least as high, better on one of the two" }
  ];

  const MODEL_COLUMNS: DataColumn<ModelTotal>[] = [
    { id: "model", header: "Model", value: (m) => m.model ?? "", cell: modelCell, rowHeader: true, size: 180, minSize: 120 },
    { id: "calls", header: "Calls", value: (m) => m.calls, cell: modelCallsCell, align: "end", size: 72 },
    { id: "tokens", header: "Tokens", value: (m) => m.input + m.cached + m.output, cell: modelTokensCell, size: 140, hideBelow: 720 },
    { id: "cost", header: "Cost", value: (m) => m.costUsd ?? -1, cell: modelCostCell, align: "end", size: 88 },
    { id: "price", header: "Priced as", value: (m) => (m.price ? `${m.price.provider}/${m.price.model}` : (m.priceError ?? "")), cell: priceCell, sortable: false }
  ];

  /* Models opened under their rows, for their whole rates and why one wasn't priced. */
  const opened = new SvelteSet<string>();
  const toggle = (key: string) => (opened.has(key) ? opened.delete(key) : opened.add(key));

  /* The scatter's scales: cost from zero, score from zero to a little past the best. */
  function scales(rows: CostRow[]) {
    const costs = rows.flatMap((r) => (r.cost.meanUsd === null ? [] : [r.cost.meanUsd]));
    const scores = rows.flatMap((r) => (r.score === null ? [] : [r.score]));
    const xmax = Math.max(...costs, 1e-6) * 1.2;
    const ymax = Math.min(1, Math.ceil(Math.max(...scores, 0.1) * 1.25 * 10) / 10);
    return {
      xmax,
      ymax,
      x: (c: number) => L + (c / xmax) * (W - L - R),
      y: (s: number) => H - B - (s / ymax) * (H - T - B)
    };
  }
</script>

<ExperimentFrame {api} {onNewExperiment}>
  {#snippet children(view: ExperimentView)}
    {@const measured = view.result.trials.filter((t) => usageOf(t))}
    <ExperimentControls {view} show={["k", "criterion", "reference"]} />
    {#if !measured.length}
      {@const reasons = [...new Set(view.result.trials.flatMap((t) => scoredOf(t)?.usage_error ?? []))]}
      <div class="pad quiet">
        <p>No trial recorded its model usage, so there is nothing to price.</p>
        {#each reasons.slice(0, 3) as reason (reason)}<p class="mono reason">{reason}</p>{/each}
      </div>
    {:else}
      {@const rows = rowsOf(view)}
      {@const models = modelTotals(view.result)}
      {@const sources = pricingSources(view.result)}
      {@const agentTotal = rows.reduce((s, r) => s + (r.cost.totalUsd ?? 0), 0)}
      {@const failedTotal = rows.reduce((s, r) => s + (r.cost.failedUsd ?? 0), 0)}
      {@const inputTotal = models.reduce((s, m) => s + m.input + m.cached, 0)}
      {@const cachedTotal = models.reduce((s, m) => s + m.cached, 0)}
      {@const unpriced = models.filter((m) => m.costUsd === null && m.calls > 0)}
      {@const sc = scales(rows)}
      {@const front = rows.filter((r) => r.cost.meanUsd !== null && r.score !== null && !r.dominatedBy).sort((a, b) => a.cost.meanUsd! - b.cost.meanUsd!)}
      <div class="pad">
        <Reading
          label="Agent model usage, every trial"
          headline={[
            { label: "Agent cost", value: usd(agentTotal), tone: "cost", note: "At the prices read when each trial ran; trials without usage counted at their agent variant's mean" },
            { label: "Tokens", value: tokens(models.reduce((s, m) => s + m.input + m.cached + m.output, 0)), note: `${pct(inputTotal ? cachedTotal / inputTotal : null)} of input served from cache` },
            { label: "On failed trials", value: pct(agentTotal ? failedTotal / agentTotal : null), note: `${usd(failedTotal)} of agent cost went to trials that did not pass` },
            { label: "Usage read", value: `${measured.length}/${view.result.trials.length}`, tone: measured.length < view.result.trials.length ? "pending" : "neutral", note: "Trials whose model usage was read from their events" }
          ]}
        />
      </div>
      <p class="pad quiet">
        Evaluator cost isn't recorded yet: these are the agent's model calls alone, subagents included.
        {#if unpriced.length}{count(unpriced.length, "model")} could not be priced and {unpriced.length === 1 ? "is" : "are"} left out of the cost.{/if}
      </p>

      {@const reference = rows.find((r) => r.isReference)?.cost.variant ?? ""}
      <ExperimentSection index={1} label="Cost for reliability" title={`Suite pass^${view.k} against agent cost per trial, each agent variant`}>
        <figure class="chart">
          <svg viewBox={`0 0 ${W} ${H}`} role="img" aria-label={`Suite pass^${view.k} against agent cost per trial, each agent variant`}>
            {#each [0, sc.ymax / 2, sc.ymax] as v (v)}
              <line class="grid" x1={L} x2={W - R} y1={sc.y(v)} y2={sc.y(v)} />
              <text class="tick" x={L - 6} y={sc.y(v) + 3} text-anchor="end">{pct(v)}</text>
            {/each}
            {#each [0, sc.xmax / 2, sc.xmax] as c (c)}
              <text class="tick" x={sc.x(c)} y={H - B + 16} text-anchor="middle">{usd(c, 3)}</text>
            {/each}
            <text class="tick" x={W - R} y={H - 4} text-anchor="end">cost / trial</text>
            {#if front.length > 1}
              <polyline class="frontier" points={front.map((r) => `${sc.x(r.cost.meanUsd!)},${sc.y(r.score!)}`).join(" ")} />
            {/if}
            {#each rows.filter((r) => r.cost.meanUsd !== null && r.score !== null) as r (r.cost.variant)}
              {@const cx = sc.x(r.cost.meanUsd!)}
              {@const cy = sc.y(r.score!)}
              <circle class={["point", r.dominatedBy && "dominated"]} {cx} {cy} r="5" style:--hue={variantHue(r.index)}><title>{`${r.cost.variant}: ${usd(r.cost.meanUsd, 3)} / trial, pass^${view.k} ${pct(r.score)}`}</title></circle>
              <text class="point-label" x={cx > W - 140 ? cx - 9 : cx + 9} y={cy - 7} text-anchor={cx > W - 140 ? "end" : "start"}>{r.cost.variant}</text>
            {/each}
          </svg>
        </figure>
        {#snippet footer()}Up and to the left is more reliable for less. The line joins the agent variants no other beats on both; a hollow point is dominated.{/snippet}
      </ExperimentSection>

      <ExperimentSection index={2} label={`Compared with ${reference}`} title={`What each agent variant gains or loses in pass^${view.k}, and costs, against ${reference}`} flush>
        <DataTable
          label={`Compared with ${reference}`}
          {rows}
          columns={COMPARE_COLUMNS(view.k)}
          rowKey={(r) => r.cost.variant}
          fit
          selected={rows.find((r) => r.isReference)?.cost.variant ?? null}
          onRowClick={(r) => (experiments.costReference = r.cost.variant)}
          rowProps={(r) => ({ title: `Compare the others with ${r.cost.variant}` })}
        />
        {#snippet footer()}Pick an agent variant to compare the others with it.{/snippet}
      </ExperimentSection>

      <ExperimentSection index={3} label="Cost by agent variant" title="What each agent variant spent, per trial and in all, and on which tokens" flush>
        <DataTable
          label="Cost by agent variant"
          {rows}
          columns={VARIANT_COLUMNS(view.k)}
          rowKey={(r) => r.cost.variant}
          fit
          selected={experiments.diagnosticsVariant}
          onRowClick={(r) => (experiments.diagnosticsVariant = r.cost.variant)}
          rowProps={(r) => ({ title: `${r.cost.variant}: read it in Evaluator diagnostics` })}
        />
        {#snippet footer()}
          <span class="legend">
            <span class="key"><span class="swatch input"></span>input</span>
            <span class="key"><span class="swatch cached"></span>cached input</span>
            <span class="key"><span class="swatch output"></span>output, thinking included</span>
          </span>
          {#if rows.some((r) => r.cost.measured < r.cost.trials)}
            <p class="estimate-note"><span class="estimate" aria-hidden="true">*</span> A total that includes trials with no reported usage, such as a trial that timed out before its eval suite ran; each is counted at its agent variant's average cost per trial.</p>
          {/if}
        {/snippet}
      </ExperimentSection>

      <ExperimentSection index={4} label="Models and prices" title="Each model the agent called, its tokens, and the price it was read at" flush>
        <DataTable
          label="Models and prices"
          rows={models}
          columns={MODEL_COLUMNS}
          rowKey={(m) => m.model ?? ""}
          fit
          onRowClick={(m) => toggle(m.model ?? "")}
          expandable={() => true}
          expanded={(m) => opened.has(m.model ?? "")}
          details={modelDetails}
        />
        {#snippet footer()}
          Each trial's token totals for a model are priced with {sources.length ? sources.join(", ") : "no price table"} when the trial ran, so what was spent never changes.
          Prices that change with a request's size are approximate. Thinking tokens are billed as output where the provider counts them apart from it.
        {/snippet}
      </ExperimentSection>
    {/if}
  {/snippet}
</ExperimentFrame>

{#snippet variantCell(r: CostRow)}
  <span class="variant"><span class="swatch" style:background={variantHue(r.index)}></span><span class="mono name">{r.cost.variant}</span></span>
{/snippet}
{#snippet callsCell(r: CostRow)}<span class="figure muted">{r.cost.calls.toFixed(1)}</span>{/snippet}
{#snippet tokensCell(r: CostRow)}
  {@const total = r.cost.input + r.cost.cached + r.cost.output || 1}
  <span class="tokens">
    <span class="stack" aria-hidden="true">
      <span class="seg input" style:width={`${(r.cost.input / total) * 100}%`}></span>
      <span class="seg cached" style:width={`${(r.cost.cached / total) * 100}%`}></span>
      <span class="seg output" style:width={`${(r.cost.output / total) * 100}%`}></span>
    </span>
    <span class="figure muted small" title={`${tokens(r.cost.input)} in · ${tokens(r.cost.cached)} cached · ${tokens(r.cost.output)} out`}>{tokens(r.cost.input + r.cost.cached + r.cost.output)}</span>
  </span>
{/snippet}
{#snippet costCell(r: CostRow)}
  <span class="stacked" title={`Mean ${usd(r.cost.meanUsd, 4)} · p50 ${usd(r.cost.p50Usd, 4)} · p90 ${usd(r.cost.p90Usd, 4)}`}><span class="figure strong">{usd(r.cost.meanUsd, 4)}</span><span class="figure muted small">p90 {usd(r.cost.p90Usd, 4)}</span></span>
{/snippet}
{#snippet perPassCell(r: CostRow)}<span class="figure muted">{usd(r.cost.perPassUsd, 4)}</span>{/snippet}
{#snippet failedCell(r: CostRow)}<span class="figure muted">{r.cost.totalUsd ? pct((r.cost.failedUsd ?? 0) / r.cost.totalUsd) : "—"}</span>{/snippet}
{#snippet scoreCell(r: CostRow)}<span class="figure muted">{pct(r.score)}</span>{/snippet}
<!-- A total with trials that reported no usage counts them at the variant's mean, so it says so. -->
{#snippet totalCell(r: CostRow)}
  {@const estimated = r.cost.trials - r.cost.measured}
  {#if estimated > 0 && r.cost.totalUsd !== null}
    <span class="figure muted" title={`Includes ${count(estimated, "trial")} with no reported usage, each estimated at this agent variant's average of ${usd(r.cost.meanUsd, 4)} per trial`}>{usd(r.cost.totalUsd)}<span class="estimate" aria-label="estimated">*</span></span>
  {:else}
    <span class="figure muted">{usd(r.cost.totalUsd)}</span>
  {/if}
{/snippet}
{#snippet deltaCostCell(r: CostRow)}
  {#if r.isReference}
    <span class="figure muted">{usd(r.cost.meanUsd, 4)} · reference</span>
  {:else if r.cost.meanUsd !== null && r.reference.meanUsd !== null}
    {@const d = r.cost.meanUsd - r.reference.meanUsd}
    <span class="figure muted">{signedUsd(d, 4)}{r.reference.meanUsd ? ` (${d >= 0 ? "+" : "−"}${Math.abs(Math.round((d / r.reference.meanUsd) * 100))}%)` : ""}</span>
  {:else}<span class="figure muted">—</span>{/if}
{/snippet}
{#snippet deltaScoreCell(r: CostRow)}
  <span class="figure muted">{r.isReference ? pct(r.score) : r.score === null || r.referenceScore === null ? "—" : pts(r.score - r.referenceScore)}</span>
{/snippet}
{#snippet frontierCell(r: CostRow)}<span class={["status", r.dominatedBy ? "dominated" : "front"]}>{frontierStatus(r)}</span>{/snippet}

{#snippet modelCell(m: ModelTotal)}<span class="name mono">{m.model ?? "Unnamed model"}</span>{/snippet}
{#snippet modelCallsCell(m: ModelTotal)}
  <span class="figure muted" title={m.unreportedCalls ? `${m.unreportedCalls} reported no usage` : undefined}>{m.calls}{m.unreportedCalls ? ` +${m.unreportedCalls}` : ""}</span>
{/snippet}
{#snippet modelTokensCell(m: ModelTotal)}<span class="figure muted small" title={`${tokens(m.input)} in · ${tokens(m.cached)} cached · ${tokens(m.output)} out`}>{tokens(m.input + m.cached + m.output)}</span>{/snippet}
{#snippet modelCostCell(m: ModelTotal)}<span class="figure muted">{usd(m.costUsd)}</span>{/snippet}
{#snippet priceCell(m: ModelTotal)}
  {#if m.price}
    <span class="mono small one-line">{m.price.provider}/{m.price.model}</span>
  {:else}
    <span class="warn small one-line">Not priced</span>
  {/if}
{/snippet}
{#snippet modelDetails(m: ModelTotal)}
  <div class="details">
    {#if m.price}<p class="muted small">{m.price.rates}</p>{/if}
    {#if m.priceError}<p class="warn small">{m.priceError}</p>{/if}
    {#if m.unreportedCalls}<p class="muted small">{count(m.unreportedCalls, "call")} reported no usage and {m.unreportedCalls === 1 ? "is" : "are"} left out of its tokens and cost.</p>{/if}
  </div>
{/snippet}

<style>

  .pad {
    padding-inline: var(--gutter);
  }


  .mono {
    font-family: var(--font-mono);
  }

  .variant {
    display: inline-flex;
    gap: var(--gap-sm);
    align-items: center;
    min-width: 0;
  }

  .name {
    overflow: hidden;
    color: var(--text-1);
    font-size: var(--font-md);
    font-weight: 650;
    text-overflow: ellipsis;
    white-space: nowrap;
  }

  .swatch {
    display: inline-block;
    flex: none;
    width: 8px;
    height: 8px;
    border-radius: 2px;
  }

  .figure {
    font-family: var(--font-mono);
    font-size: var(--font-md);
    font-variant-numeric: tabular-nums;
  }

  .strong {
    color: var(--text-1);
  }

  .muted {
    color: var(--text-2);
  }

  .small {
    font-size: var(--font-sm);
  }

  .warn {
    color: var(--warning);
  }

  .stacked {
    display: inline-grid;
    gap: 2px;
    min-width: 0;
  }

  .quiet {
    margin: 0;
    color: var(--text-3);
    font-size: var(--font-sm);
    line-height: 1.6;
  }

  .quiet p {
    margin: 0 0 var(--gap-xs);
  }

  .one-line {
    display: block;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }

  .details {
    display: grid;
    gap: var(--gap-xs);
  }

  .details p {
    margin: 0;
    overflow-wrap: anywhere;
  }

  .reason {
    overflow-wrap: anywhere;
  }

  .tokens {
    display: grid;
    gap: 3px;
    min-width: 0;
  }

  .stack {
    display: flex;
    height: 6px;
    overflow: hidden;
    border-radius: var(--radius-xs);
    background: var(--surface-2);
  }

  .seg.input,
  .swatch.input {
    background: var(--model);
  }

  .seg.cached,
  .swatch.cached {
    background: color-mix(in srgb, var(--model) 35%, var(--surface-1));
  }

  .seg.output,
  .swatch.output {
    background: var(--reasoning);
  }

  .legend {
    display: flex;
    flex-wrap: wrap;
    gap: var(--gap-xs) var(--gap-lg);
    margin: 0;
    color: var(--text-3);
    font-size: var(--font-sm);
  }

  /* Marks a figure that is part estimate: quiet, but never read as part of the amount. */
  .estimate {
    color: var(--warning);
    font-size: var(--font-xs);
    font-weight: 500;
  }

  .estimate-note {
    margin: var(--gap-xs) 0 0;
  }

  .key {
    display: inline-flex;
    gap: var(--gap-xs);
    align-items: center;
  }

  .status.front {
    color: var(--success);
  }

  .status.dominated {
    color: var(--text-3);
  }

  .chart {
    margin: 0;
    display: grid;
    gap: var(--gap-sm);
  }

  .chart svg {
    display: block;
    width: 100%;
    max-width: 680px;
    height: auto;
  }


  .grid {
    stroke: var(--border);
  }

  .tick {
    fill: var(--text-3);
    font-size: 10px;
    font-variant-numeric: tabular-nums;
  }

  .frontier {
    fill: none;
    stroke: var(--text-3);
    stroke-width: 1.25;
    stroke-dasharray: 4 3;
  }

  .point {
    fill: var(--hue);
    stroke: var(--hue);
    stroke-width: 2;
  }

  .point.dominated {
    fill: var(--surface-1);
  }

  .point-label {
    fill: var(--text-2);
    font-family: var(--font-mono);
    font-size: 10px;
  }
</style>
