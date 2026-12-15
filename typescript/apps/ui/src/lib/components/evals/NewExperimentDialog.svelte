<script lang="ts">
  /* Start an experiment: every task with every agent variant, repeated, each trial scored by one
     eval suite. The forms are generated from the schemas the agent registered with the server: a
     task's payload from its handler's input, an agent variant's from the agent's init data. */
  import type { AgentDescriptor } from "$lib/api/types";
  import SchemaForm from "$lib/components/chat/SchemaForm.svelte";
  import Chip from "$lib/components/primitives/Chip.svelte";
  import Select from "$lib/components/primitives/Select.svelte";
  import type { Suite } from "$lib/state/evalRuns.svelte";
  import {
    draftRequest,
    draftSize,
    formatDuration,
    handlerFields,
    initFields,
    newDraft,
    newTask,
    newVariant,
    withHandler,
    type DraftProblems,
    type ExperimentDraft
  } from "$lib/state/experimentForm";
  import { experiments } from "$lib/state/experiments.svelte";
  import { Plus, Trash2, X } from "@lucide/svelte";
  import { untrack } from "svelte";

  let { agents, suites, onClose, onStarted }: { agents: AgentDescriptor[]; suites: Suite[]; onClose: () => void; onStarted?: () => void } = $props();

  const uid = $props.id();
  let dialogElement = $state<HTMLDialogElement | null>(null);
  let busy = $state(false);
  let failure = $state<string | null>(null);
  /* Problems show once a start has been tried, and then keep up with the form. */
  let tried = $state(false);

  const runnable = $derived(agents.filter((a) => !a.retired && (a.handlers?.length ?? 0) > 0));
  const activeSuites = $derived(suites.filter((s) => !s.retired));
  let draft = $state<ExperimentDraft>(untrack(() => newDraft(runnable[0], activeSuites[0]?.key ?? "")));
  const agent = $derived(runnable.find((a) => a.key === draft.agent));
  const checked = $derived(draftRequest(draft, agent));
  const problems = $derived<DraftProblems | null>("problems" in checked ? checked.problems : null);
  const size = $derived(draftSize(draft));

  $effect(() => {
    dialogElement?.showModal();
  });

  function pickAgent(key: string): void {
    draft = { ...newDraft(runnable.find((a) => a.key === key), draft.suite), repetitions: draft.repetitions, concurrency: draft.concurrency, timeout: draft.timeout };
  }

  async function start(): Promise<void> {
    tried = true;
    if (!("request" in checked) || busy) return;
    busy = true;
    failure = null;
    try {
      await experiments.start(checked.request);
      onStarted?.();
      dialogElement?.close();
    } catch (error) {
      failure = error instanceof Error ? error.message : "Could not start the experiment.";
    } finally {
      busy = false;
    }
  }

  function close(): void {
    if (!busy) dialogElement?.close();
  }
</script>

<dialog
  bind:this={dialogElement}
  class="sheet"
  aria-labelledby={`${uid}-title`}
  aria-describedby={`${uid}-subtitle`}
  onkeydown={(event) => event.stopPropagation()}
  onclose={onClose}
  oncancel={(event) => { if (busy) event.preventDefault(); }}
  onclick={(event) => { if (event.target === dialogElement) close(); }}
>
  <form onsubmit={(event) => { event.preventDefault(); void start(); }}>
    <header class="surface-head">
      <div class="head-name">
        <h2 class="head-title" id={`${uid}-title`}>New experiment</h2>
        <p class="head-subtitle" id={`${uid}-subtitle`}>Run every task with every agent variant, repeated, and score each trial with one eval suite.</p>
      </div>
      <button type="button" class="head-button" aria-label="Close" data-tip="Close" data-tip-below data-tip-align="end" disabled={busy} onclick={close}>
        <X size={14} aria-hidden="true" />
      </button>
    </header>

    <div class="body">
      {#if !runnable.length || !activeSuites.length}
        <p class="quiet">
          {#if !runnable.length}No registered agent declares its handlers: register one with its schema document to give it tasks.{/if}
          {#if !activeSuites.length}No eval suite is registered to score the trials.{/if}
        </p>
      {/if}

      <section class="part" aria-labelledby={`${uid}-what`}>
        <h3 class="kicker" id={`${uid}-what`}>Agent and eval suite</h3>
        <div class="row">
          <label class="labelled">
            <span class="kicker">Agent</span>
            <Select value={draft.agent} options={runnable.map((a) => ({ value: a.key, label: a.label || a.key }))} placeholder="Pick an agent" disabled={busy} onchange={pickAgent} />
          </label>
          <label class="labelled">
            <span class="kicker">Eval suite</span>
            <Select bind:value={draft.suite} options={activeSuites.map((s) => ({ value: s.key, label: s.name }))} placeholder="Pick an eval suite" disabled={busy} />
          </label>
        </div>
        {#if agent}
          {@const suite = activeSuites.find((s) => s.key === draft.suite)}
          <p class="quiet">
            The agent runs on <span class="mono">{agent.task_queue}</span>.
            {#if suite}The experiment runs on <span class="mono">{suite.taskQueue}</span>, the suite's task queue.{/if}
          </p>
        {/if}
      </section>

      <section class="part" aria-labelledby={`${uid}-tasks`}>
        <h3 class="kicker" id={`${uid}-tasks`}>Tasks · {draft.tasks.length}</h3>
        <p class="quiet">Each task is the first message a fresh agent gets.</p>
        {#each draft.tasks as task, i (task.key)}
          {@const handler = agent?.handlers?.find((h) => h.name === task.handler)}
          <div class="entry">
            <div class="row">
              <label class="labelled">
                <span class="kicker">Task ID</span>
                <input class="form-control mono" bind:value={draft.tasks[i].id} disabled={busy} autocomplete="off" spellcheck="false" />
              </label>
              <label class="labelled">
                <span class="kicker">Handler</span>
                <Select
                  value={task.handler}
                  options={(agent?.handlers ?? []).map((h) => h.name)}
                  disabled={busy}
                  onchange={(name) => (draft.tasks[i] = withHandler(agent, task, name))}
                />
              </label>
              <button type="button" class="head-button remove" aria-label={`Remove task ${task.id || i + 1}`} data-tip="Remove" disabled={busy || draft.tasks.length === 1} onclick={() => (draft.tasks = draft.tasks.filter((t) => t.key !== task.key))}>
                <Trash2 size={13} aria-hidden="true" />
              </button>
            </div>
            {#if handlerFields(handler).length}
              <SchemaForm fields={handlerFields(handler)} bind:values={draft.tasks[i].values} disabled={busy} idPrefix={`${uid}-task-${task.key}`} errors={tried ? (problems?.fields[task.key] ?? {}) : {}} />
            {/if}
          </div>
        {/each}
        <div>
          <Chip size="xs" fill="quiet" disabled={busy || !agent} onclick={() => (draft.tasks = [...draft.tasks, newTask(agent, draft.tasks.length + 1)])}>
            {#snippet lead()}<Plus size={12} aria-hidden="true" />{/snippet}
            Add task
          </Chip>
        </div>
      </section>

      <section class="part" aria-labelledby={`${uid}-variants`}>
        <h3 class="kicker" id={`${uid}-variants`}>Agent variants · {draft.variants.length}</h3>
        <p class="quiet">Each agent variant is the whole init data a trial's agent starts with.</p>
        {#each draft.variants as variant, i (variant.key)}
          {@const required = agent?.init_data?.required === true}
          <div class="entry">
            <div class="row">
              <label class="labelled">
                <span class="kicker">Agent variant ID</span>
                <input class="form-control mono" bind:value={draft.variants[i].id} disabled={busy} autocomplete="off" spellcheck="false" />
              </label>
              {#if agent?.init_data && !required}
                <label class="check">
                  <input type="checkbox" bind:checked={draft.variants[i].useDefaults} disabled={busy} />
                  <span>Start it as a session starts, with no init data</span>
                </label>
              {/if}
              <button type="button" class="head-button remove" aria-label={`Remove agent variant ${variant.id || i + 1}`} data-tip="Remove" disabled={busy || draft.variants.length === 1} onclick={() => (draft.variants = draft.variants.filter((v) => v.key !== variant.key))}>
                <Trash2 size={13} aria-hidden="true" />
              </button>
            </div>
            {#if initFields(agent).length && (required || !variant.useDefaults)}
              <SchemaForm fields={initFields(agent)} bind:values={draft.variants[i].values} disabled={busy} idPrefix={`${uid}-variant-${variant.key}`} errors={tried ? (problems?.fields[variant.key] ?? {}) : {}} />
            {/if}
          </div>
        {/each}
        <div>
          <Chip size="xs" fill="quiet" disabled={busy || !agent} onclick={() => (draft.variants = [...draft.variants, newVariant(agent, draft.variants.length + 1)])}>
            {#snippet lead()}<Plus size={12} aria-hidden="true" />{/snippet}
            Add agent variant
          </Chip>
        </div>
      </section>

      <section class="part" aria-labelledby={`${uid}-settings`}>
        <h3 class="kicker" id={`${uid}-settings`}>Run settings</h3>
        <div class="row">
          <label class="labelled">
            <span class="kicker">Repetitions</span>
            <input class="form-control" type="number" min="1" step="1" bind:value={draft.repetitions} disabled={busy} />
          </label>
          <label class="labelled">
            <span class="kicker">Trials in flight</span>
            <input class="form-control" type="number" min="1" step="1" bind:value={draft.concurrency} disabled={busy} />
          </label>
          <label class="labelled">
            <span class="kicker">Trial timeout, seconds</span>
            <input class="form-control" type="number" min="1" step="1" bind:value={draft.timeout} disabled={busy} />
          </label>
          <label class="labelled wide">
            <span class="kicker">Experiment ID, optional</span>
            <input class="form-control mono" bind:value={draft.experimentId} placeholder="agent-experiment-…" disabled={busy} autocomplete="off" spellcheck="false" />
          </label>
        </div>
        <p class="quiet">
          pass@k and pass^k can be read for k up to the repetitions; more repetitions narrow their intervals. The timeout covers a trial's agent and its eval together.
        </p>
      </section>
    </div>

    <footer class="foot">
      <p class="summary" aria-live="polite">
        <b>{size.trials.toLocaleString()} trials</b> = {draft.tasks.length} × {draft.variants.length} × {draft.repetitions || "?"} · {size.waves} waves · at most {formatDuration(size.longestSeconds)}
      </p>
      {#if tried && problems}
        <ul class="problems" role="alert">
          {#each problems.messages.slice(0, 6) as message (message)}<li>{message}</li>{/each}
          {#if problems.messages.length > 6}<li>And {problems.messages.length - 6} more</li>{/if}
        </ul>
      {/if}
      {#if failure}<p class="failure" role="alert">{failure}</p>{/if}
      <div class="actions">
        <Chip size="sm" fill="quiet" disabled={busy} onclick={close}>Cancel</Chip>
        <Chip type="submit" size="sm" fill="solid" tone="accent" disabled={busy || !runnable.length || !activeSuites.length}>
          {busy ? "Starting…" : "Start experiment"}
        </Chip>
      </div>
    </footer>
  </form>
</dialog>

<style>
  .sheet {
    width: min(860px, calc(100% - var(--gutter) * 2));
    height: min(88dvh, 820px);
    box-sizing: border-box;
    max-height: none;
    padding: 0;
    border: 1px solid var(--border-strong);
    border-radius: 0;
    background: var(--surface-1);
    color: var(--text-1);
    box-shadow: var(--shadow-modal);
    overflow: hidden;
  }

  .sheet[open] {
    display: flex;
    flex-direction: column;
  }

  .sheet::backdrop {
    background: var(--overlay-scrim);
  }

  form {
    flex: 1 1 auto;
    display: flex;
    flex-direction: column;
    min-width: 0;
    min-height: 0;
  }

  h2,
  h3,
  p,
  ul {
    margin: 0;
  }

  .body {
    flex: 1 1 auto;
    display: grid;
    align-content: start;
    gap: calc(var(--gap-lg) * 2);
    min-height: 0;
    overflow: auto;
    padding: var(--gutter);
  }

  .part {
    display: grid;
    gap: var(--gap-md);
  }

  .entry {
    display: grid;
    gap: var(--gap-md);
    padding: var(--gutter-tight);
    border: 1px solid var(--border);
    background: var(--surface-0);
  }

  .row {
    display: flex;
    flex-wrap: wrap;
    gap: var(--gap-md);
    align-items: flex-end;
  }

  .labelled {
    display: grid;
    flex: 1 1 160px;
    gap: var(--gap-xs);
    min-width: 0;
  }

  .labelled.wide {
    flex-basis: 240px;
  }

  .check {
    display: flex;
    flex: 1 1 220px;
    gap: var(--gap-sm);
    align-items: center;
    min-height: var(--control-height);
    color: var(--text-2);
    font-size: var(--font-md);
    cursor: pointer;
  }

  .remove {
    flex: none;
  }

  .mono {
    font-family: var(--font-mono);
  }

  .quiet {
    color: var(--text-3);
    font-size: var(--font-sm);
    line-height: 1.6;
  }

  .foot {
    display: grid;
    gap: var(--gap-sm);
    padding: var(--gutter-tight) var(--gutter);
    border-top: 1px solid var(--border);
    background: var(--surface-head);
  }

  .summary {
    color: var(--text-2);
    font-size: var(--font-md);
    font-variant-numeric: tabular-nums;
  }

  .summary b {
    color: var(--text-1);
    font-weight: 650;
  }

  .problems {
    padding-inline-start: 1.2em;
    color: var(--error);
    font-size: var(--font-sm);
  }

  .failure {
    color: var(--error);
    font-size: var(--font-md);
    overflow-wrap: anywhere;
  }

  .actions {
    display: flex;
    justify-content: flex-end;
    gap: var(--gap-sm);
  }
</style>
