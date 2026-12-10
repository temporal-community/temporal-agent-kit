<script lang="ts">
  import Chip from "$lib/components/primitives/Chip.svelte";

  /* What a registry entry keeps listed while retired, and loses when deleted. */
  const WORDS = {
    agent: { listed: "sessions", starts: "new ones", noun: "sessions" },
    suite: { listed: "runs", starts: "new ones", noun: "runs" }
  } as const;

  interface Props {
    /** An agent's or an eval suite's registry entry. */
    kind?: keyof typeof WORDS;
    retired: boolean;
    busy?: boolean;
    /** Delete was asked once: the button now asks for the second, consequential press. */
    confirmingDelete?: boolean;
    failure?: string | null;
    /** Opens the entry in the registration form; without it there is no Edit. */
    onEdit?: () => void;
    onRetire: () => void;
    onRestore: () => void;
    onDelete: () => void;
  }

  let { kind = "agent", retired, busy = false, confirmingDelete = false, failure = null, onEdit, onRetire, onRestore, onDelete }: Props = $props();
  const words = $derived(WORDS[kind]);

  const uid = $props.id();
</script>

<section class="manage" aria-labelledby={`${uid}-manage`}>
  <h4 class="kicker" id={`${uid}-manage`}>Manage</h4>
  <div class="manage-actions">
    {#if retired}
      <Chip size="xs" fill="quiet" disabled={busy} onclick={onRestore}>Restore</Chip>
    {:else}
      {#if onEdit}<Chip size="xs" fill="quiet" disabled={busy} onclick={onEdit}>Edit</Chip>{/if}
      <Chip size="xs" fill="quiet" disabled={busy} onclick={onRetire}>Retire</Chip>
    {/if}
    <Chip size="xs" fill={confirmingDelete ? "solid" : "quiet"} tone="error" disabled={busy} onclick={onDelete}>
      {confirmingDelete ? `Delete, and drop its ${words.noun} from the list` : "Delete"}
    </Chip>
  </div>
  {#if retired}
    <p class="note">Retired: its {words.listed} are still listed and usable, but it starts no {words.starts} until it is restored.</p>
  {/if}
  {#if failure}<p class="form-error" role="alert">{failure}</p>{/if}
</section>

<style>
  .manage {
    display: grid;
    gap: var(--gap-xs);
    margin-top: var(--gap-sm);
  }

  h4, p {
    margin: 0;
  }

  .manage-actions {
    display: flex;
    flex-wrap: wrap;
    gap: var(--gap-xs);
  }

  .note {
    color: var(--text-2);
    font-size: var(--font-sm);
    line-height: 1.5;
  }

  .form-error {
    color: var(--error);
    font-size: var(--font-sm);
    overflow-wrap: anywhere;
  }
</style>
