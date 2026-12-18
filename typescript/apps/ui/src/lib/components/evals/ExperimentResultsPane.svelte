<script lang="ts" module>
  import type { ExperimentTrialResult } from "$lib/api/types";
  import { passAtK, passHatK, type Cell } from "$lib/state/experimentStats";
  import type { ExperimentView } from "./ExperimentFrame.svelte";

  function estimate(cell: Cell, k: number, which: "at" | "hat"): number | null {
    return which === "at" ? passAtK(cell.n, cell.c, k) : passHatK(cell.n, cell.c, k);
  }

  function bestIn(row: Cell[], k: number): { at: number; hat: number } {
    return {
      at: Math.max(...row.map((c) => estimate(c, k, "at") ?? -1)),
      hat: Math.max(...row.map((c) => estimate(c, k, "hat") ?? -1))
    };
  }

  function trialsOf(view: ExperimentView, cell: Cell): ExperimentTrialResult[] {
    return view.result.trials.filter((t) => t.trial.task_id === cell.task && t.trial.variant_id === cell.variant).sort((a, b) => a.trial.repetition - b.trial.repetition);
  }

  /* While the experiment runs, the cell's repetitions that have not ended, in order. */
  function pendingOf(view: ExperimentView, cell: Cell): number[] {
    if (!view.live) return [];
    const ended = new Set(trialsOf(view, cell).map((t) => t.trial.repetition));
    return Array.from({ length: view.matrix.repetitions }, (_, i) => i + 1).filter((r) => !ended.has(r));
  }
</script>

<script lang="ts">
  /* An experiment's results: each agent variant's pass@k and pass^k, how both move as k grows,
     and every task under every agent variant down to its trials. pass@k is the chance that at
     least one of k tries passes; pass^k that all k do. The gap between them is how flaky a
     variant is. */
  import type { AgentApi } from "$lib/api/client";
  import DataTable, { type DataColumn } from "$lib/components/primitives/DataTable.svelte";
  import {
    cellsByCriterion,
    cellsOf,
    criteriaOf,
    criterionKey,
    variantScores,
    type Outcome,
    type VariantScore
  } from "$lib/state/experimentStats";
  import { ChevronDown, ChevronRight } from "@lucide/svelte";
  import { pendingStep, trialKey, type PendingStep } from "$lib/state/experimentProgress";
  import { experiments } from "$lib/state/experiments.svelte";
  import ExperimentControls from "./ExperimentControls.svelte";
  import ExperimentSection from "./ExperimentSection.svelte";
  import ExperimentFrame from "./ExperimentFrame.svelte";
  import { pct, pts, variantHue } from "./experimentFormat";

  let { api, onNewExperiment, onOpenSession }: { api?: AgentApi; onNewExperiment?: () => void; onOpenSession?: (sessionId: string) => void } = $props();

  type Row = { score: VariantScore; index: number; at: number | null; hat: number | null; best: { at: boolean; hat: boolean } };

  function rowsOf(scores: VariantScore[], k: number): Row[] {
    const at = scores.map((s) => s.atK[k - 1] ?? null);
    const hat = scores.map((s) => s.hatK[k - 1] ?? null);
    const top = (xs: (number | null)[]) => Math.max(...xs.map((x) => x ?? -1));
    return scores.map((score, index) => ({
      score,
      index,
      at: at[index],
      hat: hat[index],
      best: { at: scores.length > 1 && at[index] !== null && at[index] === top(at), hat: scores.length > 1 && hat[index] !== null && hat[index] === top(hat) }
    }));
  }

  const OUTCOME_WORD: Record<Outcome, string> = { pass: "pass", fail: "fail", agentError: "agent error", evalError: "eval error", stopped: "stopped", notRun: "not run" };
  const PENDING_WORD: Record<PendingStep, string> = { agent: "agent running", eval: "eval suite running", waiting: "not started" };
  /* The agent's session, once it started, and why the trial failed. */
  const sessionOf = (trial: ExperimentTrialResult) => (trial.outcome.status === "not_run" ? null : trial.outcome.agent?.workflow_id ?? null);
  const errorOf = (trial: ExperimentTrialResult) => (trial.outcome.status === "agent_failed" || trial.outcome.status === "eval_failed" ? trial.outcome.error : null);

  /* The session's own link, so a new tab opens it too; a plain click opens it here. */
  const sessionHref = (id: string) => `?v=agents&s=${encodeURIComponent(id)}`;
  function openSession(event: MouseEvent, id: string): void {
    if (!onOpenSession || event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    onOpenSession(id);
  }

  /* The chart's frame, in its own units. */
  const W = 480;
  const H = 196;
  const L = 36;
  const R = 12;
  const T = 12;
  const B = 28;
  const xOf = (k: number, maxK: number) => (maxK <= 1 ? (L + W - R) / 2 : L + ((k - 1) / (maxK - 1)) * (W - L - R));
  const yOf = (v: number) => H - B - v * (H - T - B);
  const line = (values: (number | null)[], maxK: number) =>
    values.flatMap((v, i) => (v === null ? [] : [`${xOf(i + 1, maxK).toFixed(1)},${yOf(v).toFixed(1)}`])).join(" ");
  const tickKs = (maxK: number) => {
    const step = Math.ceil(maxK / 10);
    return Array.from({ length: maxK }, (_, i) => i + 1).filter((k) => k === 1 || k === maxK || (k - 1) % step === 0);
  };

  function columnsFor(k: number): DataColumn<Row>[] {
    return [
      { id: "variant", header: "Agent variant", value: (r) => r.score.variant, cell: variantCell, rowHeader: true, size: 180, minSize: 120 },
      { id: "at", header: `pass@${k}`, value: (r) => r.at ?? -1, cell: atCell, align: "end", size: 72, tip: `At least one of ${k} tries passes` },
      { id: "hat", header: `pass^${k}`, value: (r) => r.hat ?? -1, cell: hatCell, align: "end", size: 72, tip: `All ${k} tries pass` },
      { id: "gap", header: "Gap", value: (r) => (r.at ?? 0) - (r.hat ?? 0), cell: gapCell, align: "end", size: 72, tip: "pass@k − pass^k: how flaky the agent variant is" },
      { id: "passed", header: "Passed", value: (r) => r.score.passed, cell: passedCell, align: "end", size: 80, hideBelow: 480 },
      { id: "agentErrors", header: "Agent errors", value: (r) => r.score.agentErrors, cell: agentErrCell, align: "end", size: 96, hideBelow: 560 },
      { id: "evalErrors", header: "Eval errors", value: (r) => r.score.evalErrors, cell: evalErrCell, align: "end", size: 88, hideBelow: 640 }
    ];
  }
</script>

<ExperimentFrame {api} {onNewExperiment}>
  {#snippet children(view: ExperimentView)}
    {@const options = { criterion: experiments.criterion, policy: experiments.policy }}
    {@const cells = cellsOf(view.result, view.matrix, options)}
    {@const anyOpen = view.matrix.tasks.some((task) => experiments.openTasks.has(task))}
    {@const criteria = anyOpen ? cellsByCriterion(view.result, view.matrix, criteriaOf(view.checks), experiments.policy) : []}
    {@const shownK = Math.min(view.maxK, 20)}
    {@const scores = variantScores(cells, view.matrix, shownK)}
    {@const rows = rowsOf(scores, view.k)}
    {@const columns = columnsFor(view.k)}
    <ExperimentControls {view} show={["k", "criterion", "policy"]} />

    <ExperimentSection index={1} label="Agent variants" title={`pass@${view.k} and pass^${view.k} for each agent variant, the mean across tasks`} flush>
      <DataTable
        label="Agent variants"
        rows={rows}
        {columns}
        rowKey={(row) => row.score.variant}
        fit
        selected={experiments.diagnosticsVariant ?? view.matrix.variants[0]}
        onRowClick={(row) => (experiments.diagnosticsVariant = row.score.variant)}
        rowProps={(row) => ({ title: `${row.score.variant}: read it in Evaluator diagnostics` })}
      />
    </ExperimentSection>

    <ExperimentSection index={2} label="As k grows" title={`How pass@k and pass^k move from k = 1 to ${shownK}, each agent variant`}>
      <figure class="chart">
        <svg viewBox={`0 0 ${W} ${H}`} role="img" aria-label={`pass@k and pass^k for k from 1 to ${shownK}, each agent variant`}>
          {#each [0, 0.5, 1] as v (v)}
            <line class="grid" x1={L} x2={W - R} y1={yOf(v)} y2={yOf(v)} />
            <text class="tick" x={L - 6} y={yOf(v) + 3} text-anchor="end">{pct(v)}</text>
          {/each}
          {#each tickKs(shownK) as k (k)}
            <text class="tick" x={xOf(k, shownK)} y={H - B + 16} text-anchor="middle">{k}</text>
          {/each}
          <line class="marker" x1={xOf(view.k, shownK)} x2={xOf(view.k, shownK)} y1={T} y2={H - B} />
          {#each scores as score, i (score.variant)}
            <polyline class="series" style:stroke={variantHue(i)} points={line(score.atK, shownK)} />
            <polyline class="series hat" style:stroke={variantHue(i)} points={line(score.hatK, shownK)} />
          {/each}
        </svg>
        <figcaption class="legend">
          {#each scores as score, i (score.variant)}
            <span class="key"><span class="swatch" style:background={variantHue(i)}></span><span class="mono">{score.variant}</span></span>
          {/each}
          <span class="key"><svg width="20" height="6" aria-hidden="true"><line class="series" x1="0" x2="20" y1="3" y2="3" /></svg>pass@k</span>
          <span class="key"><svg width="20" height="6" aria-hidden="true"><line class="series hat" x1="0" x2="20" y1="3" y2="3" /></svg>pass^k</span>
          <span>k on the x axis; the rule marks k = {view.k}</span>
        </figcaption>
      </figure>
    </ExperimentSection>

    <ExperimentSection index={3} label="Tasks × agent variants" title="Every task under every agent variant, down to its trials" flush>
      <div class="grid-wrap">
        <table class="cells">
          <thead>
            <tr>
              <th scope="col">Task</th>
              {#each view.matrix.variants as variant, i (variant)}
                <th scope="col"><span class="swatch" style:background={variantHue(i)}></span><span class="mono">{variant}</span></th>
              {/each}
            </tr>
          </thead>
          {#each cells as row, t (view.matrix.tasks[t])}
            {@const task = view.matrix.tasks[t]}
            {@const open = experiments.openTasks.has(task)}
            <tbody class={[open && "open"]}>
              {#if open}
                <tr class="task-head">
                  <th scope="rowgroup" colspan={view.matrix.variants.length + 1}>{@render toggle(task, true)}</th>
                </tr>
                {#each criteria as { criterion, cells: byTask } (criterionKey(criterion))}
                  {@const chosen = criterionKey(criterion) === criterionKey(experiments.criterion)}
                  {@const subRow = byTask[t]}
                  {@const subBest = bestIn(subRow, view.k)}
                  <tr class={["sub", chosen && "selected"]}>
                    <th scope="row" class="sub-label">
                      <button
                        type="button"
                        class="pick"
                        aria-pressed={chosen}
                        title={chosen ? "What Pass counts" : "Count this as the pass"}
                        onclick={() => (experiments.criterion = criterion)}
                      >{#if criterion.kind === "verdict"}Suite verdict{:else}<span class="mono">{criterion.name}</span>{/if}</button>
                    </th>
                    {#each subRow as cell (cell.variant)}
                      <td>{@render passCell(view, cell, subBest)}</td>
                    {/each}
                  </tr>
                {/each}
              {:else}
                {@const best = bestIn(row, view.k)}
                <tr>
                  <th scope="row" class="mono task">{@render toggle(task, false)}</th>
                  {#each row as cell (cell.variant)}
                    <td>{@render passCell(view, cell, best)}</td>
                  {/each}
                </tr>
              {/if}
            </tbody>
          {/each}
        </table>
      </div>
      {#snippet footer()}
        Each cell: <span class="at">pass@{view.k}</span> · <span class="hat">pass^{view.k}</span> · passes / trials counted, bold where it leads its row.
        A cell with fewer than k counted trials has no estimate. Each dot is a trial in repetition order:
        <span class="key"><span class="dot pass"></span>pass</span>
        <span class="key"><span class="dot fail"></span>fail</span>
        <span class="key"><span class="dot agentError"></span>agent error, a fail</span>
        <span class="key"><span class="dot evalError"></span>eval error, {experiments.policy === "fail" ? "a fail" : "left out"}</span>
        {#if view.live}
          <span class="key"><span class="dot agent"></span>agent running</span>
          <span class="key"><span class="dot eval"></span>eval suite running</span>
          <span class="key"><span class="dot waiting"></span>not started</span>
        {/if}
        <span class="line">
          A task's row opens to show every evaluator: a row for the suite verdict and one for each check, the one Pass counts tinted (pick another by its name).
        </span>
      {/snippet}
    </ExperimentSection>

    <section class="pad notes" aria-label="How these are computed">
      <p>pass@k = 1 − C(n − c, k) / C(n, k) and pass^k = C(c, k) / C(n, k), for n trials counted and c passing, per task and agent variant. An agent variant's score is the unweighted mean over tasks with at least k counted trials.</p>
    </section>
  {/snippet}
</ExperimentFrame>

{#snippet toggle(task: string, open: boolean)}
  <button type="button" class="toggle" aria-expanded={open} onclick={() => experiments.toggleTask(task)}>
    {#if open}<ChevronDown size={13} aria-hidden="true" />{:else}<ChevronRight size={13} aria-hidden="true" />{/if}
    <span class="mono task-name">{task}</span>
  </button>
{/snippet}

{#snippet passCell(view: ExperimentView, cell: Cell, best: { at: number; hat: number })}
  {@const at = estimate(cell, view.k, "at")}
  {@const hat = estimate(cell, view.k, "hat")}
  <div class="cell">
    <span class="figures">
      <span class={["at", at !== null && at === best.at && "best"]}>{pct(at)}</span>
      <span class={["hat", hat !== null && hat === best.hat && best.hat > 0 && "best"]}>{pct(hat)}</span>
      <span class="count">{cell.c}/{cell.n}</span>
    </span>
    <span class="dots">
      {#each trialsOf(view, cell) as trial, r (r)}
        {@const outcome = cell.outcomes[r]}
        {@const session = sessionOf(trial)}
        {@const error = errorOf(trial)}
        {@const tip = `Repetition ${trial.trial.repetition}: ${OUTCOME_WORD[outcome]}${error ? ` (${error})` : ""}`}
        {#if session}
          <a class={["dot", outcome]} href={sessionHref(session)} title={`${tip}. Open its session.`} aria-label={`${tip}. Open its session.`} onclick={(event) => openSession(event, session)}></a>
        {:else}
          <span class={["dot", outcome]} title={tip} role="img" aria-label={tip}></span>
        {/if}
      {/each}
      {#if view.live}
        {@const live = view.live}
        {#each pendingOf(view, cell) as repetition (repetition)}
          {@const step = pendingStep(live, cell.task, cell.variant, repetition)}
          {@const session = live.running.get(trialKey({ task_id: cell.task, variant_id: cell.variant, repetition }))?.agent.workflow_id ?? null}
          {@const tip = `Repetition ${repetition}: ${PENDING_WORD[step]}`}
          {#if session}
            <a class={["dot", step]} href={sessionHref(session)} title={`${tip}. Open its session.`} aria-label={`${tip}. Open its session.`} onclick={(event) => openSession(event, session)}></a>
          {:else}
            <span class={["dot", step]} title={tip} role="img" aria-label={tip}></span>
          {/if}
        {/each}
      {/if}
    </span>
  </div>
{/snippet}

{#snippet variantCell(row: Row)}
  <span class="variant"><span class="swatch" style:background={variantHue(row.index)}></span><span class="mono name">{row.score.variant}</span></span>
{/snippet}
{#snippet atCell(row: Row)}<span class={["figure", "at", row.best.at && "best"]}>{pct(row.at)}</span>{/snippet}
{#snippet hatCell(row: Row)}<span class={["figure", "hat", row.best.hat && "best"]}>{pct(row.hat)}</span>{/snippet}
{#snippet gapCell(row: Row)}<span class="figure muted">{row.at === null || row.hat === null ? "—" : pts(row.at - row.hat).replace("+", "")}</span>{/snippet}
{#snippet passedCell(row: Row)}<span class="figure muted">{row.score.passed}/{row.score.counted}</span>{/snippet}
{#snippet agentErrCell(row: Row)}<span class="figure muted">{row.score.agentErrors}</span>{/snippet}
{#snippet evalErrCell(row: Row)}<span class="figure muted">{row.score.evalErrors}</span>{/snippet}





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
    margin-inline-end: var(--gap-xs);
    border-radius: 2px;
  }

  .figure {
    font-family: var(--font-mono);
    font-size: var(--font-md);
    font-variant-numeric: tabular-nums;
  }

  .at {
    color: var(--accent);
  }

  .hat {
    color: var(--reasoning);
  }

  .muted {
    color: var(--text-2);
  }

  .best {
    font-weight: 700;
  }

  .chart {
    margin: 0;
    display: grid;
    gap: var(--gap-sm);
  }

  .chart svg {
    display: block;
    width: 100%;
    max-width: 640px;
    height: auto;
  }

  .grid {
    stroke: var(--border);
    stroke-width: 1;
  }

  .tick {
    fill: var(--text-3);
    font-size: 10px;
    font-variant-numeric: tabular-nums;
  }

  .marker {
    stroke: var(--text-3);
    stroke-width: 1;
    stroke-dasharray: 2 3;
  }

  .series {
    fill: none;
    stroke: var(--text-2);
    stroke-width: 2;
    stroke-linejoin: round;
  }

  .series.hat {
    stroke-dasharray: 5 3;
  }

  .legend {
    display: flex;
    flex-wrap: wrap;
    gap: var(--gap-xs) var(--gap-lg);
    color: var(--text-3);
    font-size: var(--font-sm);
  }

  .key {
    display: inline-flex;
    gap: var(--gap-xs);
    align-items: center;
  }

  .grid-wrap {
    overflow-x: auto;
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

  .task {
    color: var(--text-1);
    font-weight: 500;
    overflow-wrap: anywhere;
  }

  .toggle {
    display: inline-flex;
    gap: var(--gap-xs);
    align-items: baseline;
    max-width: 100%;
    margin: 0;
    padding: 0;
    border: 0;
    border-radius: 0;
    background: none;
    color: inherit;
    font: inherit;
    text-align: start;
    cursor: pointer;
  }

  .toggle :global(svg) {
    flex: none;
    align-self: center;
    color: var(--text-3);
  }

  .task-name {
    min-width: 0;
    overflow-wrap: anywhere;
  }

  .toggle:focus-visible,
  .pick:focus-visible {
    outline: 2px solid var(--focus-ring);
    outline-offset: 2px;
  }

  @media (hover: hover) {
    .toggle:hover .task-name,
    .pick:hover {
      text-decoration: underline;
      text-underline-offset: 2px;
    }
  }

  .open .task-head th {
    padding-bottom: var(--gap-xs);
    border-bottom: 0;
    color: var(--text-1);
    font-family: var(--font-mono);
    font-weight: 500;
  }

  .sub th,
  .sub td {
    border-bottom-color: color-mix(in srgb, var(--border) 50%, transparent);
  }

  .sub-label {
    padding-inline-start: calc(var(--gap-md) + 13px + var(--gap-xs));
    color: var(--text-2);
    font-size: var(--font-sm);
    font-weight: 400;
    overflow-wrap: anywhere;
  }

  .pick {
    margin: 0;
    padding: 0;
    border: 0;
    border-radius: 0;
    background: none;
    color: inherit;
    font: inherit;
    text-align: start;
    cursor: pointer;
  }

  .sub.selected > th,
  .sub.selected > td {
    background: var(--selected-bg);
  }

  .sub.selected .pick {
    color: var(--text-1);
    font-weight: 500;
  }






  .open > tr:last-child > * {
    border-bottom: 1px solid var(--border);
  }

  .line {
    display: block;
    margin-top: var(--gap-xs);
  }

  .cell {
    display: grid;
    gap: var(--gap-xs);
    min-width: 120px;
  }

  .figures {
    display: flex;
    gap: var(--gap-md);
    font-family: var(--font-mono);
    font-variant-numeric: tabular-nums;
  }

  .count {
    margin-inline-start: auto;
    color: var(--text-3);
  }

  .dots {
    display: flex;
    flex-wrap: wrap;
    gap: 3px;
  }

  .dot {
    display: inline-block;
    box-sizing: border-box;
    width: 10px;
    height: 10px;
    border-radius: 2px;
  }

  .dot.pass {
    background: var(--success);
  }

  .dot.fail {
    border: 1px solid var(--border-strong);
    background: var(--surface-3);
  }

  .dot.agentError {
    background: var(--error);
  }

  .dot.evalError {
    border: 1.5px dashed var(--text-3);
  }

  .dot.stopped,
  .dot.notRun {
    border: 1px dotted var(--text-3);
    opacity: 0.6;
  }

  .dot.agent,
  .dot.eval {
    animation: dot-breathe var(--duration-shimmer) var(--ease-in-out) infinite;
  }

  .dot.agent {
    background: var(--accent);
  }

  .dot.eval {
    background: var(--accent-soft);
  }

  .dot.waiting {
    border: 1px solid var(--border);
  }

  @keyframes dot-breathe {
    50% {
      opacity: 0.45;
    }
  }

  @media (prefers-reduced-motion: reduce) {
    .dot.agent,
    .dot.eval {
      animation: none;
    }
  }

  a.dot:focus-visible {
    outline: 2px solid var(--focus-ring);
    outline-offset: 1px;
  }

  @media (hover: hover) {
    a.dot:hover {
      outline: 1px solid var(--text-2);
      outline-offset: 1px;
    }
  }

  .note,
  .notes p {
    margin: 0;
    color: var(--text-3);
    font-size: var(--font-sm);
    line-height: 1.6;
  }
</style>
