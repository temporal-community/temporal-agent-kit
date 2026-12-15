<script lang="ts" module>
  import type { AgentDescriptor, Session } from "$lib/api/types";

  /** The agents' session list, as the agents page's sidebar reads it, for picking the session a
      suite runs on: the same list, filters and paging, so a session is found the same way. */
  export type SessionList = {
    sessions: Session[];
    agents: AgentDescriptor[];
    loaded: boolean;
    refreshing: boolean;
    error: string | null;
    hasOlder: boolean;
    loadingOlder: boolean;
    refresh: () => void | Promise<void>;
    loadOlder: () => void | Promise<void>;
    /** Read the list again unless it was just read: the sessions sidebar does this as it opens. */
    ensure: () => void | Promise<void>;
  };
</script>

<script lang="ts">
  /* The eval suites the server's registry holds, as the New session dialog shows its agents: the
     suites on the left, the picked one's details on the right, where it is managed and run on a
     session's turn. Opened from Home's Eval suites, and from evals' New eval run. */
  import { ChevronDown, FlaskConical, Plus, Search, SearchX, X } from "@lucide/svelte";
  import { onMount, tick } from "svelte";
  import type { AgentApi } from "$lib/api/client";
  import AgentManagement from "$lib/components/chat/AgentManagement.svelte";
  import { markdownToText } from "$lib/components/chat/MarkdownMessage.svelte";
  import MarkdownMessage from "$lib/components/chat/MarkdownMessage.svelte";
  import RegisterAgentsDialog from "$lib/components/chat/RegisterAgentsDialog.svelte";
  import Chip from "$lib/components/primitives/Chip.svelte";
  import Copyable from "$lib/components/primitives/Copyable.svelte";
  import EmptyState from "$lib/components/primitives/EmptyState.svelte";
  import IconButton from "$lib/components/primitives/IconButton.svelte";
  import Select from "$lib/components/primitives/Select.svelte";
  import SessionControls from "$lib/components/chat/SessionControls.svelte";
  import StatusChip, { type StatusKind } from "$lib/components/primitives/StatusChip.svelte";
  import type { AgentRegistryActions } from "$lib/state/agentRegistration";
  import { plural } from "$lib/state/replayLog";
  import { sessionAge } from "$lib/state/sessionHistory";
  import { evals, type Suite } from "$lib/state/evalRuns.svelte";

  interface Props {
    api: AgentApi;
    /** The suite picked when it opens; the first active one otherwise. */
    suite?: string | null;
    sessionList: SessionList;
    /** A run started: the dialog has closed, and the caller shows it. */
    onStarted: () => void;
    onClose: () => void;
  }

  let { api, suite: initialSuite = null, sessionList, onStarted, onClose }: Props = $props();

  const uid = $props.id();
  let dialogElement = $state<HTMLDialogElement | null>(null);
  let query = $state("");
  let showRetired = $state(false);
  let pickedKey = $state<string | null>(null);
  let adding = $state(false);

  onMount(() => {
    pickedKey = initialSuite;
    dialogElement?.showModal();
    void evals.connect(api);
  });

  const words = (suite: Suite) => `${suite.name} ${suite.key} ${suite.description ?? ""}`.toLowerCase();
  const filtered = $derived(
    evals.suites.filter((suite) => (showRetired || !suite.retired) && words(suite).includes(query.trim().toLowerCase()))
  );
  const hasRetired = $derived(evals.suites.some((suite) => suite.retired));
  const picked = $derived(evals.suites.find((suite) => suite.key === pickedKey) ?? filtered.find((suite) => !suite.retired) ?? filtered[0] ?? null);

  const WORKER: Record<string, { label: string; kind: StatusKind }> = {
    ready: { label: "Ready", kind: "available" },
    no_worker: { label: "No worker", kind: "stuck" },
    unknown: { label: "Unknown", kind: "idle" }
  };
  const statusOf = (suite: Suite) => (suite.retired ? { label: "Retired", kind: "idle" as StatusKind } : suite.worker ? WORKER[suite.worker.status] : null);
  const tally = (suite: Suite) => {
    const checks = suite.evaluators.filter((ev) => ev.check).length;
    return `${plural(checks, "check")} · ${plural(suite.evaluators.length - checks, "observation")}`;
  };

  /* Registering, retiring, restoring and deleting, as the agents' dialog manages an agent. */
  const registry: AgentRegistryActions = {
    register: (registrations) => evals.registerSuites(api, registrations),
    registration: (key) => api.evalSuiteRegistration(key),
    retire: (key) => evals.retireSuite(api, key),
    remove: (key) => evals.deleteSuite(api, key)
  };
  let managing = $state(false);
  let confirmingDelete = $state<string | null>(null);
  let manageFailure = $state<{ key: string; message: string } | null>(null);
  async function manage(key: string, action: () => Promise<void>): Promise<void> {
    if (busy) return;
    managing = true;
    manageFailure = null;
    try {
      await action();
    } catch (error) {
      manageFailure = { key, message: error instanceof Error ? error.message : "That did not work. Try again." };
    } finally {
      managing = false;
      confirmingDelete = null;
    }
  }
  function remove(key: string): void {
    if (confirmingDelete !== key) {
      confirmingDelete = key;
      return;
    }
    void manage(key, () => registry.remove(key));
  }

  /* Running the picked suite: a session, then one of its completed turns. */
  let sessionId = $state("");
  let turn = $state("");
  let starting = $state(false);
  let runFailure = $state<string | null>(null);
  const session = $derived(sessionList.sessions.find((s) => s.workflow_id === sessionId));
  /* A session's completed turns, read from its status when it is picked. */
  let turnCount = $state(0);
  const busy = $derived(managing || starting);

  /* Why the picked session offers no turn, said under the pickers: still reading its status, the
     read failed, or it has no completed turn. */
  let turnsNote = $state<{ text: string; failed?: boolean } | null>(null);

  /* The session list opens under its field like a dropdown, and closes on a pick, so the turn
     picker below it stays in view. */
  let choosingSession = $state(false);
  let sessionButton = $state<HTMLButtonElement | null>(null);
  function toggleSessions(): void {
    choosingSession = !choosingSession;
    if (choosingSession) void sessionList.ensure();
  }
  async function closeSessions(): Promise<void> {
    choosingSession = false;
    await tick();
    sessionButton?.focus();
  }
  const sessionShown = $derived.by(() => {
    if (!session) return null;
    const age = sessionAge(session.created_at, Date.now()).long;
    return [markdownToText(session.title || "") || session.workflow_id, session.label, age].filter(Boolean).join(" · ");
  });

  async function pickSession(picking: string): Promise<void> {
    if (busy) return;
    void closeSessions();
    sessionId = picking;
    turn = "";
    turnCount = 0;
    turnsNote = { text: "Reading this session's turns…" };
    let completed: number;
    try {
      completed = await evals.completedTurns(picking);
    } catch (error) {
      if (sessionId === picking) turnsNote = { text: `Couldn't read this session's turns: ${error instanceof Error ? error.message : String(error)}`, failed: true };
      return;
    }
    if (sessionId !== picking) return;
    turnCount = completed;
    turn = completed ? String(completed) : "";
    turnsNote = completed ? null : { text: "This session has no completed turns yet." };
  }

  async function run(): Promise<void> {
    if (!picked || picked.retired || !session || !turn || busy) return;
    starting = true;
    runFailure = null;
    try {
      await evals.start(
        { workflowId: session.workflow_id, runId: "", agent: session.label, title: session.title || session.workflow_id, turns: [] },
        Number(turn),
        picked.key
      );
      dialogElement?.close();
      onStarted();
    } catch (error) {
      runFailure = error instanceof Error ? error.message : "Could not start this run. Try again.";
    } finally {
      starting = false;
    }
  }

  function close(): void {
    if (!busy) dialogElement?.close();
  }
</script>

<dialog
  bind:this={dialogElement}
  class="start-sheet"
  aria-labelledby={`${uid}-title`}
  aria-describedby={`${uid}-subtitle`}
  onkeydown={(event) => event.stopPropagation()}
  onclose={onClose}
  oncancel={(event) => { if (busy) event.preventDefault(); }}
  onclick={(event) => { if (event.target === dialogElement) close(); }}
>
  <form onsubmit={(event) => { event.preventDefault(); void run(); }}>
    <header class="surface-head">
      <div class="head-name">
        <h2 class="head-title" id={`${uid}-title`}>Eval suites</h2>
        <p class="head-subtitle" id={`${uid}-subtitle`}>Browse the registered eval suites and run one on a session, up to a turn.</p>
      </div>
      <Chip class="head-add" size="xs" fill="solid" tone="accent" disabled={busy} onclick={() => (adding = true)}>
        {#snippet lead()}<Plus size={12} aria-hidden="true" />{/snippet}
        Add eval suites
      </Chip>
      <button
        type="button"
        class="head-button"
        aria-label="Close"
        data-tip="Close"
        data-tip-below
        data-tip-align="end"
        disabled={busy}
        onclick={close}
      ><X size={14} aria-hidden="true" /></button>
    </header>

    <div class="toolbar">
      <div class="search-row">
        <div class="field">
          <Search size={14} aria-hidden="true" />
          <input bind:value={query} placeholder="Search eval suites" aria-label="Search eval suites" autocomplete="off" spellcheck="false" />
          {#if query}
            <IconButton class="clear-search" label="Clear search" onclick={() => (query = "")}>
              <X size={13} aria-hidden="true" />
            </IconButton>
          {/if}
        </div>
        {#if evals.suites.length > 0}
          <span class="kicker count" aria-live="polite">{plural(filtered.length, "suite")}</span>
        {/if}
      </div>
      {#if hasRetired}
        <div class="filters" role="group" aria-label="Filter eval suites">
          <Chip size="xs" fill="quiet" active={showRetired} aria-pressed={showRetired} onclick={() => (showRetired = !showRetired)}>Retired</Chip>
        </div>
      {/if}
    </div>

    <div class="market">
      <div class="grid-area">
        {#if filtered.length === 0}
          <div class="grid-empty">
            {#if evals.suites.length === 0}
              {#if evals.suitesError}
                <EmptyState title="Couldn't read the eval suites" icon={FlaskConical}>
                  <p>{evals.suitesError}</p>
                  <Chip size="sm" fill="quiet" onclick={() => void evals.refreshSuites(api)}>Try again</Chip>
                </EmptyState>
              {:else}
                <EmptyState title={evals.suitesLoaded ? "No eval suites are registered yet." : "Loading eval suites…"} icon={FlaskConical}>
                  {#if evals.suitesLoaded}<Chip size="sm" fill="quiet" onclick={() => (adding = true)}>Add eval suites</Chip>{/if}
                </EmptyState>
              {/if}
            {:else}
              <EmptyState title="No eval suites match" icon={SearchX}>Try another word.</EmptyState>
            {/if}
          </div>
        {:else}
          <ul class="suite-grid" aria-label="Eval suites">
            {#each filtered as suite (suite.key)}
              {@const status = statusOf(suite)}
              <li>
                <button type="button" class={["agent-card", picked?.key === suite.key && "selected"]} aria-pressed={picked?.key === suite.key} onclick={() => (pickedKey = suite.key)}>
                  <span class="card-head">
                    <span class="agent-name fade-end" dir="auto">{suite.name}</span>
                    {#if status}<StatusChip plain label={status.label} kind={status.kind} />{/if}
                  </span>
                  <span class="agent-description" dir="auto">{(suite.description && markdownToText(suite.description)) || suite.key}</span>
                  <span class="agent-tags"><span class="tag">{tally(suite)}</span></span>
                </button>
              </li>
            {/each}
          </ul>
        {/if}
      </div>

      <section class="detail" aria-labelledby={`${uid}-detail-name`}>
        <div class="detail-body">
          {#if picked}
            {@const status = statusOf(picked)}
            <h3 class="detail-head">
              <span class="detail-name" id={`${uid}-detail-name`} dir="auto">{picked.name}</span>
              {#if status}<StatusChip plain label={status.label} kind={status.kind} />{/if}
            </h3>
            {#if picked.workflowType}<code class="detail-type">{picked.workflowType}</code>{/if}
            {#if picked.description?.trim()}
              <div class="detail-description"><MarkdownMessage text={picked.description} compact /></div>
            {/if}
            <section class="detail-section" aria-labelledby={`${uid}-evaluators`}>
              <h4 class="kicker" id={`${uid}-evaluators`}>{plural(picked.evaluators.length, "evaluator")}</h4>
              <ul class="handlers">
                {#each picked.evaluators as ev (ev.name)}
                  <li>
                    <code class="handler-name" dir="auto">{ev.name}</code>
                    <span class="handler-description">{ev.check ? "Check: the suite passes or fails its result" : "Observation: reported as is"}</span>
                  </li>
                {/each}
              </ul>
            </section>
            {#if !picked.retired && picked.taskQueue}
              {#if picked.worker?.status === "no_worker"}
                <p class="callout-warning worker-hint">No worker is polling <Copyable value={picked.taskQueue} label="Copy task queue name"><code>{picked.taskQueue}</code></Copyable>. Start one before you run this suite.</p>
              {:else if picked.worker && picked.worker.status !== "ready"}
                <p class="worker-hint">Worker availability could not be checked. You can still try running this suite.</p>
              {/if}
            {/if}
            <AgentManagement
              kind="suite"
              retired={picked.retired === true}
              {busy}
              confirmingDelete={confirmingDelete === picked.key}
              failure={manageFailure?.key === picked.key ? manageFailure.message : null}
              onRetire={() => void manage(picked.key, () => registry.retire(picked.key))}
              onRestore={() => void manage(picked.key, async () => registry.register([await registry.registration(picked.key)]))}
              onDelete={() => remove(picked.key)}
            />
            {#if !picked.retired}
              <section class="setup-fields" aria-labelledby={`${uid}-run`}>
                <h4 id={`${uid}-run`}>Run on a session</h4>
                <span class="field select">
                  <button
                    bind:this={sessionButton}
                    type="button"
                    class="select-button"
                    aria-label="Session"
                    aria-expanded={choosingSession}
                    aria-controls={`${uid}-sessions`}
                    data-empty={!session || undefined}
                    disabled={busy}
                    onclick={toggleSessions}
                  ><span class="select-value">{sessionShown ?? "Session"}</span></button>
                  <ChevronDown class="select-chevron" size={12} aria-hidden="true" />
                </span>
                {#if choosingSession}
                <!-- The agents page's session list, so a session is found here as it is there. -->
                <!-- svelte-ignore a11y_no_static_element_interactions -->
                <div
                  class="session-picker"
                  id={`${uid}-sessions`}
                  onkeydown={(event) => {
                    if (event.key !== "Escape" || event.defaultPrevented) return;
                    event.preventDefault();
                    void closeSessions();
                  }}
                >
                  <SessionControls
                    display="pane"
                    sessions={sessionList.sessions}
                    agents={sessionList.agents}
                    sessionId={sessionId}
                    sessionsLoaded={sessionList.loaded}
                    refreshingSessions={sessionList.refreshing}
                    sessionsError={sessionList.error}
                    hasOlderSessions={sessionList.hasOlder}
                    loadingOlderSessions={sessionList.loadingOlder}
                    onRefreshSessions={sessionList.refresh}
                    onLoadOlderSessions={sessionList.loadOlder}
                    onSelectSession={pickSession}
                  />
                </div>
                {/if}
                <div class="run-fields">
                  <Select
                    bind:value={turn}
                    placeholder={session ? "Turn" : "Pick a session first"}
                    disabled={busy || !session || turnCount === 0}
                    options={Array.from({ length: turnCount }, (_, i) => ({ value: String(i + 1), label: `Turn ${i + 1}` }))}
                    aria-label="Turn"
                  />
                </div>
                {#if turnsNote}<p class={["turns-note", turnsNote.failed && "form-error"]} role={turnsNote.failed ? "alert" : "status"}>{turnsNote.text}</p>{/if}
              </section>
            {/if}
          {:else}
            <p class="detail-none" id={`${uid}-detail-name`}>No eval suite selected.</p>
          {/if}
        </div>
        <footer class="detail-actions">
          {#if runFailure}<p class="form-error" role="alert">{runFailure}</p>{/if}
          <div class="actions">
            <Chip fill="quiet" disabled={busy} onclick={close}>Cancel</Chip>
            <Chip
              type="submit"
              fill="solid"
              tone="accent"
              aria-label={picked ? `Run ${picked.name}` : undefined}
              disabled={busy || !picked || picked.retired === true || !session || !turn}
            >{starting ? "Starting…" : "Run"}</Chip>
          </div>
        </footer>
      </section>
    </div>
  </form>
  {#if adding}
    <RegisterAgentsDialog kind="eval_suites" actions={registry} onClose={() => (adding = false)} />
  {/if}
</dialog>

<style>
  /* The New session dialog's sheet, grid and detail, for suites. */
  .start-sheet {
    container: start-sheet / inline-size;
    width: min(1040px, calc(100% - var(--gutter) * 2));
    height: min(86dvh, 760px);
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

  .start-sheet[open] {
    display: flex;
    flex-direction: column;
  }

  .start-sheet::backdrop {
    background: var(--overlay-scrim);
  }

  form {
    flex: 1 1 auto;
    display: flex;
    flex-direction: column;
    min-width: 0;
    min-height: 0;
  }

  h2, h3, h4, p, ul {
    margin: 0;
  }

  .head-title {
    flex: none;
  }

  .toolbar {
    flex: none;
    display: grid;
    gap: var(--gap-sm);
    padding: var(--pane-inset);
    border-bottom: 1px solid var(--border);
  }

  .search-row {
    display: flex;
    align-items: center;
    gap: var(--gap-sm);
  }

  .search-row .field {
    flex: 1;
  }

  .count {
    flex: none;
    font-variant-numeric: tabular-nums;
  }

  .filters {
    display: flex;
    flex-wrap: wrap;
    gap: var(--gap-xs);
  }

  .form-error {
    color: var(--error);
    font-size: var(--font-sm);
    overflow-wrap: anywhere;
  }

  .market {
    flex: 1 1 auto;
    display: flex;
    flex-direction: column;
    min-height: 0;
  }

  .grid-area {
    flex: 1 1 0;
    display: flex;
    flex-direction: column;
    min-width: 0;
    min-height: min(9rem, 26dvh);
    overflow-y: auto;
    overscroll-behavior: contain;
  }

  .grid-empty {
    padding: var(--pane-inset);
  }

  .suite-grid {
    display: grid;
    grid-template-columns: repeat(auto-fill, minmax(220px, 1fr));
    grid-auto-rows: 104px;
    gap: 8px;
    margin: var(--pane-inset);
    padding: 0;
    list-style: none;
  }

  .agent-card {
    box-sizing: border-box;
    width: 100%;
    height: 100%;
    min-width: 0;
    display: grid;
    grid-template-rows: auto auto minmax(0, 1fr);
    gap: 4px;
    padding: 10px 12px;
    border: 1px solid var(--border);
    border-radius: 0;
    background: var(--surface-2);
    color: inherit;
    font: inherit;
    text-align: start;
    cursor: pointer;
  }

  .agent-card.selected {
    background: var(--selected-bg);
  }

  .agent-card:focus-visible {
    outline: 2px solid var(--focus-ring);
    outline-offset: 1px;
  }

  .card-head {
    display: flex;
    align-items: center;
    gap: var(--gap-sm);
    min-width: 0;
  }

  .card-head :global(.chip),
  .detail-head :global(.chip) {
    flex: none;
    height: auto;
  }

  .agent-name {
    flex: 1;
    min-width: 0;
    color: var(--text-1);
    font-size: var(--font-md);
    font-weight: 550;
    line-height: 1.4;
  }

  .agent-description {
    display: -webkit-box;
    -webkit-box-orient: vertical;
    -webkit-line-clamp: 2;
    line-clamp: 2;
    overflow: hidden;
    color: var(--text-2);
    font-size: var(--font-sm);
    line-height: 1.4;
    overflow-wrap: anywhere;
  }

  .agent-tags {
    align-self: end;
    display: flex;
    flex-wrap: wrap;
    gap: 0 1.5ch;
    min-width: 0;
    overflow: hidden;
    color: var(--text-3);
    font-family: var(--font-mono);
    font-size: var(--label-size);
    font-weight: var(--label-weight);
    letter-spacing: var(--label-tracking);
    line-height: 1.3;
    text-transform: uppercase;
  }

  .tag {
    white-space: nowrap;
  }

  .detail {
    flex: 0 1 auto;
    display: flex;
    flex-direction: column;
    min-width: 0;
    min-height: 0;
    max-height: 58%;
    border-top: 1px solid var(--border);
  }

  .detail-body {
    flex: 1 1 auto;
    display: grid;
    grid-auto-rows: max-content;
    align-content: start;
    gap: var(--gap-sm);
    min-height: 0;
    overflow-y: auto;
    padding: var(--pane-inset);
    overflow-wrap: anywhere;
  }

  .detail-head {
    display: flex;
    align-items: baseline;
    gap: var(--gap-sm);
    min-width: 0;
    font-size: var(--font-lg);
    font-weight: 600;
  }

  .detail-name {
    flex: 1;
    min-width: 0;
  }

  .detail-type {
    color: var(--text-3);
    font-family: var(--font-mono);
    font-size: var(--font-xs);
  }

  .detail-description {
    color: var(--text-2);
    font-size: var(--font-sm);
    line-height: 1.5;
  }

  .detail-section {
    display: grid;
    gap: var(--gap-xs);
    margin-top: var(--gap-sm);
  }

  .handlers {
    display: grid;
    gap: var(--gap-sm);
    padding: 0;
    list-style: none;
  }

  .handlers li {
    display: grid;
    gap: 2px;
    min-width: 0;
  }

  .handler-name {
    color: var(--text-1);
    font-family: var(--font-mono);
    font-size: var(--font-xs);
    overflow-wrap: anywhere;
  }

  .handler-description {
    color: var(--text-2);
    font-size: var(--font-sm);
    line-height: 1.4;
  }

  .detail-none {
    color: var(--text-3);
    font-size: var(--font-sm);
  }

  .worker-hint {
    color: var(--text-2);
    font-size: var(--font-sm);
    line-height: 1.5;
  }

  .worker-hint code {
    font-family: var(--font-mono);
    font-size: inherit;
  }

  .worker-hint :global(.copy) {
    opacity: 1;
  }

  .setup-fields {
    margin-top: var(--gap-sm);
    padding-top: var(--pane-inset);
    border-top: 1px solid var(--border);
  }

  .setup-fields h4 {
    margin-bottom: var(--gutter-tight);
    font-size: var(--font-md);
    font-weight: 550;
  }

  .session-picker {
    display: flex;
    height: 20rem;
    margin-top: var(--gap-sm);
    overflow: hidden;
    border: 1px solid var(--border);
    border-radius: var(--radius-md);
  }

  .run-fields {
    display: grid;
    gap: var(--gap-sm);
    margin-top: var(--gap-sm);
  }

  .turns-note {
    margin: var(--gap-sm) 0 0;
    color: var(--text-3);
    font-size: var(--font-sm);
    overflow-wrap: anywhere;
  }

  .turns-note.form-error {
    color: var(--error);
  }

  .detail-actions {
    flex: none;
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: var(--gap-sm);
    padding: var(--gap-sm) var(--pane-inset);
    border-top: 1px solid var(--border);
    background: var(--surface-2);
  }

  .detail-actions .form-error {
    flex: 1 1 12rem;
  }

  .actions {
    display: flex;
    flex-wrap: wrap;
    justify-content: flex-end;
    gap: var(--gap-sm);
    margin-inline-start: auto;
  }

  @container start-sheet (min-width: 760px) {
    .market {
      flex-direction: row;
    }

    .grid-area {
      min-height: 0;
    }

    .detail {
      flex: 0 0 clamp(280px, 34%, 360px);
      max-height: none;
      border-top: 0;
      border-inline-start: 1px solid var(--border);
    }
  }

  @media (hover: hover) and (pointer: fine) {
    .agent-card:hover {
      border-color: var(--border-strong);
    }
  }
</style>
