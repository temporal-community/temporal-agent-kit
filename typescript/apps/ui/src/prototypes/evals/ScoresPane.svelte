<script lang="ts" module>
  import { keptColumns } from "$lib/state/keptColumns";
  import type { EvaluatorResult } from "./evalRuns.svelte";

  export type Score = { name: string; result: EvaluatorResult };

  /* Kept across reloads, as the Agent Bay keeps its columns. */
  const SCORE_COLUMNS = keptColumns("temporal-agent-ui.eval-scores-columns");
</script>

<script lang="ts">
  /* A suite run's `EvalSuiteResult`: a Reading for the counts, then the evaluators in the
     console's DataTable, the way Eval suites lists suites. An evaluator with more to say opens it
     under its own row, as a Logs row does. Drawn by each result's shape; nothing reads an
     evaluator's name, and pass or fail is only ever the evaluator's or the suite's own verdict. */
  import { markdownToText } from "$lib/components/chat/MarkdownMessage.svelte";
  import DataTable, { type DataColumn } from "$lib/components/primitives/DataTable.svelte";
  import EmptyState from "$lib/components/primitives/EmptyState.svelte";
  import Reading from "$lib/components/primitives/Reading.svelte";
  import type { Metric } from "$lib/components/primitives/metrics";
  import StatusChip from "$lib/components/primitives/StatusChip.svelte";
  import { formatDuration, formatElapsedDuration } from "$lib/state/replayLog";
  import { sessionAge } from "$lib/state/sessionHistory";
  import { ChevronRight, FlaskConical, Timer } from "@lucide/svelte";
  import type { Attachment } from "svelte/attachments";
  import { SvelteSet } from "svelte/reactivity";
  import Breakable from "./Breakable.svelte";
  import OutcomeGlyph from "./OutcomeGlyph.svelte";
  import VerdictChip from "./VerdictChip.svelte";
  import { countsOf, evals, GLYPH_HUE, GLYPHS, glyphFor, rollup, scoreWord } from "./evalRuns.svelte";
  import type { AgentApi } from "$lib/api/client";
  import { onMount } from "svelte";

  let { api }: { api?: AgentApi } = $props();
  onMount(() => {
    if (api) void evals.connect(api);
  });

  const num = (n: number) => n.toLocaleString(undefined, { maximumFractionDigits: 3 });
  const took = (ms: number) => (ms < 10_000 ? formatElapsedDuration(ms) : formatDuration(ms / 1000));

  /** A value's reading: "87.5 / 100" when its range counts up from zero, else the value and its
      bounds. None when there's no value, as a verdict-only result has none. */
  function reading(r: EvaluatorResult): string | undefined {
    if (r.status !== "completed" || r.value === null) return undefined;
    if (typeof r.value !== "number") return r.value;
    if (!r.value_range) return num(r.value);
    const [lo, hi] = r.value_range;
    return lo === 0 ? `${num(r.value)} / ${num(hi)}` : `${num(r.value)} (${num(lo)} to ${num(hi)})`;
  }

  const firstLine = (text: string | null) => text?.split("\n").find((line) => line.trim()) ?? "";

  const COLUMNS: DataColumn<Score>[] = [
    { id: "evaluator", header: "Evaluator", value: (s) => s.name, cell: evaluatorCell, rowHeader: true, size: 224, minSize: 140 },
    { id: "result", header: "Result", value: (s) => reading(s.result) ?? scoreWord(s.result), cell: resultCell, size: 128, minSize: 88 },
    { id: "note", header: "Note", value: (s) => firstLine(s.result.reasoning), cell: noteCell, sortable: false }
  ];

  /* The counts read as Latency's do: the total time leads, then one figure per state the results
     report, in the glyph and hue the table draws it with. A state with none is left out, as
     Latency leaves out a kind that never ran, so a red cross never stands beside a zero. */
  const capital = (word: string) => word[0].toUpperCase() + word.slice(1);
  function readingFor(results: EvaluatorResult[], tookMs: number): Metric[] {
    return [
      { label: "Duration", value: took(tookMs), tone: "strong", icon: Timer, hue: "--text-3" },
      ...countsOf(results).map((c): Metric => ({ label: capital(c.word), value: num(c.count), icon: GLYPHS[c.glyph], hue: GLYPH_HUE[c.glyph] }))
    ];
  }

  /* The run whose scored turn is shown whole; another run starts short. */
  let turnOpen = $state("");
  /* Whether the short turn cuts anything: the request past its line, or the reply past its two.
     Measured, as LongContent measures, again when the text or the pane's width changes. */
  let turnCut = $state(false);
  function measureTurn(text: string): Attachment<HTMLElement> {
    void text;
    return (node) => {
      const read = () => {
        if (node.classList.contains("open")) return;
        const req = node.querySelector<HTMLElement>(".req");
        const rep = node.querySelector<HTMLElement>(".rep");
        turnCut = Boolean((req && req.scrollWidth > req.clientWidth) || (rep && rep.scrollHeight > rep.clientHeight + 1));
      };
      read();
      const observer = new ResizeObserver(read);
      observer.observe(node);
      return () => observer.disconnect();
    };
  }

  /* Open evaluators, by run and name, so another run starts with none open and a run keeps its own. */
  const open = new SvelteSet<string>();
  const toggle = (key: string) => (open.has(key) ? open.delete(key) : open.add(key));
  /* A row opens when it has more than its line shows: reasoning, details, or a label too long for its cell. */
  const hasDetails = (r: EvaluatorResult) => r.details != null && Object.keys(r.details).length > 0;
  const opens = (sc: Score) => Boolean(sc.result.reasoning?.trim()) || typeof sc.result.value === "string" || hasDetails(sc.result);
</script>

{#if evals.current}
  {@const run = evals.current}
  {@const turn = run.session.turns.find((t) => t.number === run.turn)}
  {@const entries = run.result ? Object.entries(run.result.results) : []}
  {@const age = sessionAge(run.startedAt / 1000, Date.now())}
  {@const outcome = run.status === "completed" && run.result ? rollup(run.result.results) : null}
  <div class="scores">
    <div class="pad">
      <header>
        {#if run.status === "running"}
          <StatusChip plain label="Running" kind="thinking" />
        {:else if outcome}
          <span class="outcome">
            <OutcomeGlyph {outcome} />
            <StatusChip plain label="Completed" kind="complete" />
            {#if run.result?.verdict}<span class="verdict"><span class="kicker">Verdict</span><VerdictChip verdict={run.result.verdict} /></span>{/if}
          </span>
        {:else}
          <StatusChip plain label={run.status === "completed" ? "Completed" : "Failed"} kind={run.status === "completed" ? "complete" : "error"} />
        {/if}
        <h2><Breakable text={evals.suiteName(run.suite)} /></h2>
        <p class="sub">Turn {run.turn} · <span title={age.long}>{age.short === "now" ? "just now" : `${age.short} ago`}</span></p>
      </header>

      <!-- What the scores judge, before them: the request on one line, the reply clamped. -->
      <!-- Only a turn whose text is known: a live session's turns are numbers until its
           transcript is read. -->
      {#if turn?.request}
        {@const whole = turnOpen === run.id}
        <!-- Short by default, so the scores stay near the top; a disclosure, as an evaluator row is,
             so the whole turn is a click or Enter away at any zoom, not only a pointer's tip. -->
        {@const opens = whole || turnCut}
        <!-- Only a turn that is cut short opens: a caret on one that is already whole promises
             more than there is. -->
        <section class={["turn", whole && "open"]} aria-label="Evaluated turn" {@attach measureTurn(turn.request + turn.reply)}>
          {#snippet lines()}
            <span class="turn-head">
              <span class="kicker">Evaluated turn</span>
              {#if opens}<span class="trace-glyph"><ChevronRight class="disclosure-chevron" size={13} aria-hidden="true" /></span>{/if}
            </span>
            <span class={["req", !whole && "fade-end"]} dir="auto">{markdownToText(turn.request)}</span>
            {#if turn.reply}<span class="rep" dir="auto">{turn.reply}</span>{/if}
          {/snippet}
          {#if opens}
            <button type="button" class="turn-line disclosure" aria-expanded={whole} onclick={() => (turnOpen = whole ? "" : run.id)}>{@render lines()}</button>
          {:else}
            <div class="turn-line">{@render lines()}</div>
          {/if}
        </section>
      {/if}

      {#if run.status === "running"}
        <p class="waiting" aria-live="polite">The suite reports its results when it finishes.</p>
      {:else if run.status === "failed"}
        <p class="failure" role="alert">
          {#if run.failure}<span class="failure-type mono">{run.failure.type}</span>{run.failure.message}{:else}The suite failed before reporting results.{/if}
        </p>
      {:else}
        <Reading
          label="Evaluators"
          headline={readingFor(entries.map(([, r]) => r), run.tookMs ?? 0)}
        />
      {/if}
    </div>
    {#if run.status === "completed" && entries.length}
      {@const scores = entries.map(([name, result]) => ({ name, result }))}
      <!-- Draw the glyphs in once, only when this run finished while the page watched it. -->
      {@const settle = run.finishedAt !== undefined && Date.now() - run.finishedAt < 1_000}
      <div class={["table", settle && "settle"]}>
      <DataTable
        label="Evaluators"
        rows={scores}
        columns={COLUMNS}
        rowKey={(sc) => sc.name}
        fit
        rowProps={(sc) => ({ title: sc.name })}
        onRowClick={(sc) => opens(sc) && toggle(`${run.id}:${sc.name}`)}
        expandable={opens}
        expanded={(sc) => open.has(`${run.id}:${sc.name}`)}
        details={scoreDetails}
        columnOrder={SCORE_COLUMNS.order}
        columnSizing={SCORE_COLUMNS.sizing}
      />
      </div>
    {/if}

    <dl class="pad ids">
      <div><dt class="kicker">Eval run</dt><dd>{run.id}</dd></div>
      <div><dt class="kicker">Session</dt><dd>{run.session.workflowId}</dd></div>
      {#if run.session.runId || run.result}<div><dt class="kicker">Session run</dt><dd>{run.session.runId || run.result?.source.run_id}</dd></div>{/if}
    </dl>
  </div>
{:else}
  <EmptyState title="No results to show" icon={FlaskConical}>
    <p>Run a suite on a turn, or pick a run.</p>
  </EmptyState>
{/if}

{#snippet evaluatorCell(sc: Score)}
  {@const glyph = glyphFor(sc.result)}
  <span class={["evaluator", `g-${glyph}`]}>
    <!-- The trace's glyph cell: the shared .disclosure rules swap the glyph for the caret on hover
         and keep the caret, turned down, while the row is open. -->
    <span class="trace-glyph">
      <span class="glyph">
        <!-- Keyed: the table keeps an evaluator's row across runs, and a dynamic icon would keep
             the last run's glyph while its hue moved on. -->
        {#key glyph}
          {@const Icon = GLYPHS[glyph]}
          <Icon size={13} aria-hidden="true" />
        {/key}
      </span>
      {#if opens(sc)}<ChevronRight class="disclosure-chevron" size={13} aria-hidden="true" />{/if}
    </span>
    <span class="title mono fade-end">{sc.name}</span>
  </span>
{/snippet}

{#snippet scoreDetails(sc: Score)}
  <!-- What the row's line cuts short: the whole label, the whole reasoning, and any details,
       drawn as the JSON they are, since the console can't know their shape. -->
  <div class="details">
    {#if typeof sc.result.value === "string"}<p class="value mono">{sc.result.value}</p>{/if}
    {#if sc.result.reasoning}<p class="reason" dir="auto">{sc.result.reasoning}</p>{/if}
    {#if hasDetails(sc.result)}<pre class="json mono">{JSON.stringify(sc.result.details, null, 2)}</pre>{/if}
  </div>
{/snippet}

{#snippet resultCell(sc: Score)}
  {@const figure = reading(sc.result)}
  {@const word = scoreWord(sc.result)}
  <!-- The value when there is one; the verdict beside it in its hue, so a value never stands
       for pass or fail on its own; else the state in words. -->
  <span class="title result fade-end">
    {#if figure !== undefined}<span class="mono figure">{figure}</span>{/if}
    {#if figure === undefined || sc.result.verdict}<span class={["status", `g-${glyphFor(sc.result)}`]}>{word}</span>{/if}
  </span>
{/snippet}

{#snippet noteCell(sc: Score)}
  <span class="title note fade-end" dir="auto">{firstLine(sc.result.reasoning)}</span>
{/snippet}

<style>
  /* The table brings its own inset; what sits above and below it takes the gutter. */
  /* A column, not a grid: a grid would let the table's row shrink under content taller than the
     pane, and the detail would draw over it. */
  .scores {
    display: flex;
    flex-direction: column;
    gap: calc(var(--gap-lg) * 2);
    height: 100%;
    overflow: auto;
    padding: var(--gap-md) 0 96px;
  }

  .pad {
    display: grid;
    gap: calc(var(--gap-lg) * 2);
    padding-inline: var(--gutter);
  }

  header {
    display: grid;
    gap: var(--gap-sm);
  }

  h2 {
    margin: 0;
    color: var(--text-1);
    font-size: var(--font-display);
    font-weight: 500;
    overflow-wrap: anywhere;
  }

  .sub {
    margin: 0;
    color: var(--text-3);
    font-size: var(--font-md);
    overflow-wrap: anywhere;
  }

  /* A chip's height, so a row with a status chip and one with text stand the same. */
  .title {
    display: block;
    overflow: hidden;
    line-height: var(--control-height-xs);
    white-space: nowrap;
  }

  /* The glyph's slot is kept when a state draws none, as a trace row keeps it, so names line up;
     hue as the trace's: muted when scored, red for an error, accent otherwise. */
  .evaluator {
    --status-color: var(--accent);
    display: grid;
    grid-template-columns: 13px minmax(0, 1fr);
    gap: 8px;
    align-items: center;
  }

  .status {
    --status-color: var(--accent);
    color: var(--status-color);
  }

  /* Lucide glyphs in the trace's hues, and the status word in its glyph's. */
  .g-error,
  .g-failed { --status-color: var(--error); }
  .g-passed { --status-color: var(--success); }
  .g-scored,
  .g-skipped { --status-color: var(--text-2); }
  .g-blocked { --status-color: var(--warning); }

  .evaluator .glyph {
    color: var(--status-color);
  }

  .table {
    display: contents;
  }

  /* A finished run draws its glyphs in, once: the stroke runs out along each path. */
  .settle :global(.glyph svg *) {
    stroke-dasharray: 64;
    animation: glyph-draw var(--duration-settle) var(--ease-out) both;
  }

  @keyframes glyph-draw {
    from {
      stroke-dashoffset: 64;
    }
  }

  @media (prefers-reduced-motion: reduce) {
    .settle :global(.glyph svg *) {
      animation: none;
    }
  }

  .glyph {
    display: inline-flex;
  }

  .outcome {
    display: inline-flex;
    gap: var(--gap-sm);
    align-items: center;
  }

  /* The name, not the glyph, is the cell's baseline, so it lines up with the row's other cells. */
  .evaluator .title {
    align-self: baseline;
  }

  .result {
    display: flex;
    gap: var(--gap-sm);
  }

  .mono {
    font-family: var(--font-mono);
    font-size: var(--font-md);
  }

  .title.mono:not(.figure) {
    color: var(--text-1);
    font-weight: 650;
  }

  .figure {
    color: var(--text-2);
    font-variant-numeric: tabular-nums;
  }

  .note {
    color: var(--text-3);
  }

  /* The glyph and the caret share one cell, as in a trace row, so the swap doesn't move the name. */
  .trace-glyph {
    display: grid;
  }

  .trace-glyph > :global(*) {
    grid-area: 1 / 1;
  }

  /* Opened under its row, starting on the row's name, past the glyph's column. */
  .details {
    display: grid;
    gap: var(--gap-sm);
    padding-inline-start: calc(13px + 8px);
  }

  .value {
    margin: 0;
    color: var(--text-2);
    overflow-wrap: anywhere;
  }

  .reason {
    margin: 0;
    color: var(--text-2);
    font-size: var(--font-md);
    line-height: 1.5;
    overflow-wrap: anywhere;
    white-space: pre-wrap;
  }

  .json {
    margin: 0;
    color: var(--text-2);
    overflow-wrap: anywhere;
    white-space: pre-wrap;
  }

  .verdict {
    display: inline-flex;
    gap: var(--gap-xs);
    align-items: center;
    margin-inline-start: var(--gap-md);
  }

  .failure-type {
    display: block;
    margin-bottom: var(--gap-xs);
    color: var(--error);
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

  /* Tinted as a selected row is: the tint from the pane's inset, the text on the gutter. */
  .turn {
    margin-inline: calc(var(--pane-inset) - var(--gutter));
    background: var(--surface-2);
  }

  .turn-line {
    display: grid;
    gap: var(--gap-xs);
    width: 100%;
    padding: var(--gap-md) calc(var(--gutter) - var(--pane-inset));
    border: 0;
    background: none;
    color: inherit;
    font: inherit;
    text-align: start;
  }

  /* Inside the box: its edge is the pane's inset, where an outward ring is clipped. */
  .turn-line:focus-visible {
    outline: 2px solid var(--focus-ring);
    outline-offset: -2px;
  }

  .turn-head {
    display: flex;
    gap: var(--gap-sm);
    align-items: center;
  }

  .req,
  .rep {
    display: block;
    font-size: var(--font-md);
    overflow-wrap: anywhere;
  }

  .turn:not(.open) .req {
    overflow: hidden;
    white-space: nowrap;
  }

  /* Two lines until opened, as the Agent Bay clamps a description. */
  .turn:not(.open) .rep {
    display: -webkit-box;
    overflow: hidden;
    -webkit-box-orient: vertical;
    -webkit-line-clamp: 2;
    line-clamp: 2;
  }

  .req {
    color: var(--text-1);
  }

  .rep {
    color: var(--text-3);
  }

  .ids {
    display: grid;
    gap: var(--gap-sm);
    margin: 0;
  }

  .ids dd {
    margin: var(--gap-2xs) 0 0;
    color: var(--text-3);
    font-family: var(--font-mono);
    font-size: var(--font-sm);
    overflow-wrap: anywhere;
  }
</style>
