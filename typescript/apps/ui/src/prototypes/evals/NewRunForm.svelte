<script lang="ts">
  /* The one way to start an eval run: the suite, then the session, then one of its turns, in the
     order they get filled in. It lives in Eval runs; anything else that starts a run opens it with
     `evals.newRun()`, maybe with the suite chosen, and the first field still empty takes focus. */
  import Chip from "$lib/components/primitives/Chip.svelte";
  import Select from "$lib/components/primitives/Select.svelte";
  import { evals } from "./evalRuns.svelte";

  let sessionId = $state("");
  let turn = $state("");
  const suite = $derived(evals.draft.suite);
  const session = $derived(evals.sessions.find((s) => s.workflowId === sessionId));

  const hint = $derived(
    !suite ? "Pick the suite to run." : !session ? "Pick the session to evaluate." : !turn ? "Pick a completed turn." : `Evaluates turn ${turn}, with the session's events up to it.`
  );

  /** On opening, focus the first field still to fill: Session, when a suite opened it. */
  function focusFirstEmpty(form: HTMLFormElement): void {
    queueMicrotask(() => [...form.querySelectorAll("select")].find((field) => !field.value && !field.disabled)?.focus());
  }

  /** A live session's turns load from its status when it is picked; a fixture's are already here. */
  async function pickSession(): Promise<void> {
    turn = "";
    if (session && session.turns.length === 0) await evals.loadTurns(session.workflowId);
    turn = session && session.turns.length === 1 ? "1" : "";
  }

  function run(event: SubmitEvent): void {
    event.preventDefault();
    if (!session || !turn || !suite) return;
    evals.start(session, Number(turn), suite);
    sessionId = turn = "";
    evals.draft = { open: false, suite: "" };
  }
</script>

<div class="new">
  <form onsubmit={run} aria-label="New eval run" {@attach focusFirstEmpty}>
      <span class="kicker">New eval run</span>
      <Select bind:value={evals.draft.suite} placeholder="Suite" options={evals.suites.map((s) => ({ value: s.key, label: s.name }))} aria-label="Suite" />
      <Select bind:value={sessionId} onchange={pickSession} placeholder="Session" options={evals.sessions.map((s) => ({ value: s.workflowId, label: s.agent ? `${s.title} · ${s.agent}` : s.title }))} aria-label="Session" />
      <Select
        bind:value={turn}
        placeholder={session ? "Turn" : "Pick a session first"}
        disabled={!session}
        options={(session?.turns ?? []).map((t) => ({ value: String(t.number), label: t.request ? `Turn ${t.number} · ${t.request}` : `Turn ${t.number}` }))}
        aria-label="Turn"
      />
      <div class="go">
        <span class="hint" aria-live="polite">{hint}</span>
        <Chip type="submit" size="xs" fill="solid" tone="accent" disabled={!session || !turn || !suite}>Run</Chip>
      </div>
  </form>
</div>

<style>
  .new {
    border-bottom: 1px solid var(--border);
    background: var(--surface-2);
  }

  form {
    display: grid;
    gap: var(--gap-sm);
    padding: var(--gap-md) var(--gutter) var(--gap-lg);
  }

  .go {
    display: flex;
    justify-content: space-between;
    gap: var(--gap-md);
    align-items: center;
  }

  .hint {
    color: var(--text-3);
    font-size: var(--font-sm);
  }
</style>
