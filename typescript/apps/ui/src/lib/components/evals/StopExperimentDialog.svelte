<script lang="ts" module>
  export interface StopTarget {
    workflowId: string;
    /** What a stop does now: the trials it cancels, the ones it keeps from starting, and the
        ones that ended and are kept. */
    running: number;
    notStarted: number;
    ended: number;
    total: number;
    /** Where focus goes when the dialog closes, whichever way it closes. */
    trigger: HTMLElement | null;
  }
</script>

<script lang="ts">
  /* Asks before stopping a running experiment, saying what the stop does to its trials, and takes
     an optional reason the experiment records with the stop. */
  import Chip from "$lib/components/primitives/Chip.svelte";
  import { count } from "./experimentFormat";

  interface Props {
    /** The experiment to confirm stopping; null keeps the dialog shut. */
    target: StopTarget | null;
    /** Rejects with the reason the experiment could not be stopped, which is shown here. */
    onConfirm: (reason: string | null) => Promise<void>;
    onClose: () => void;
  }

  let { target, onConfirm, onClose }: Props = $props();

  const id = $props.id();
  let dialogElement = $state<HTMLDialogElement | null>(null);
  let reason = $state("");
  let stopping = $state(false);
  let failure = $state<string | null>(null);

  /* showModal() for the top layer's focus trap and Escape. Keep running takes focus first: the
     safe answer is the one Enter gives. */
  $effect(() => {
    const element = dialogElement;
    if (!element) return;
    if (target && !element.open) {
      reason = "";
      element.showModal();
      element.querySelector<HTMLElement>(".stop-cancel")?.focus();
    }
    if (!target && element.open) element.close();
  });

  async function confirm(): Promise<void> {
    if (!target || stopping) return;
    stopping = true;
    failure = null;
    try {
      await onConfirm(reason.trim() || null);
      dialogElement?.close();
    } catch (error) {
      failure = error instanceof Error ? error.message : "Could not stop the experiment.";
    } finally {
      stopping = false;
    }
  }

  function handleClose(): void {
    const trigger = target?.trigger;
    failure = null;
    onClose();
    if (trigger?.isConnected) trigger.focus();
  }
</script>

<dialog
  bind:this={dialogElement}
  class="stop-dialog"
  aria-labelledby={`${id}-title`}
  aria-describedby={`${id}-body`}
  onclose={handleClose}
  oncancel={(event) => {
    if (stopping) event.preventDefault();
  }}
>
  {#if target}
    <h2 id={`${id}-title`}>Stop this experiment?</h2>
    <p class="stop-name">{target.workflowId}</p>
    <p id={`${id}-body`}>
      {count(target.running, "running trial")} {target.running === 1 ? "is" : "are"} cancelled, agents and eval suites alike, and
      {count(target.notStarted, "trial")} won't start. The {count(target.ended, "ended trial")} {target.ended === 1 ? "is" : "are"} kept, and the
      experiment returns a result that lists all {target.total.toLocaleString()}.
    </p>
    <label class="labelled">
      <span class="label">Reason <span class="optional">(optional)</span></span>
      <input class="form-control" bind:value={reason} disabled={stopping} autocomplete="off" placeholder="Every trial is failing the same check" />
    </label>
    {#if failure}
      <p class="stop-failure" role="alert">{failure}</p>
    {/if}
    <div class="stop-actions">
      <Chip class="stop-cancel" size="sm" fill="quiet" onclick={() => dialogElement?.close()}>Keep running</Chip>
      <Chip class="stop-confirm" size="sm" fill="solid" tone="error" disabled={stopping} onclick={() => void confirm()}>
        {stopping ? "Stopping…" : "Stop experiment"}
      </Chip>
    </div>
  {/if}
</dialog>

<style>
  .stop-dialog {
    width: min(460px, calc(100% - var(--gutter) * 4));
    max-height: calc(100% - var(--gutter) * 4);
    overflow: auto;
    padding: var(--gutter);
    border: 1px solid color-mix(in srgb, var(--error) 45%, var(--border-strong));
    border-radius: var(--radius-lg);
    background: var(--surface-2);
    color: var(--text-1);
    box-shadow: var(--shadow-modal);
  }

  .stop-dialog::backdrop {
    background: var(--overlay-scrim);
  }

  h2 {
    margin: 0 0 var(--gap-sm);
    font-size: var(--font-lg);
    font-weight: 650;
  }

  p {
    margin: 0 0 var(--gutter-tight);
    color: var(--text-2);
    font-size: var(--font-md);
    overflow-wrap: anywhere;
  }

  .stop-name {
    color: var(--text-1);
    font-family: var(--font-mono);
    font-weight: 600;
  }

  .labelled {
    display: grid;
    gap: var(--gap-xs);
    margin-bottom: var(--gutter-tight);
  }

  .label {
    color: var(--text-2);
    font-size: var(--font-sm);
  }

  .optional {
    color: var(--text-3);
  }

  .stop-failure {
    color: var(--error);
  }

  .stop-actions {
    display: flex;
    justify-content: flex-end;
    gap: var(--gap-sm);
  }
</style>
