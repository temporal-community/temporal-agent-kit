<script lang="ts">
  /* One part of an experiment pane: a numbered kicker naming it, a sentence saying what it shows,
     and its chart or table on a ruled panel, so where one part ends and the next begins reads at a
     glance. Square, like the rest of the console. A footer under the panel keys or qualifies it. */
  import type { Snippet } from "svelte";

  interface Props {
    /** The section's place in its pane, from 1. */
    index: number;
    /** What the section is, in a few words: the kicker. */
    label: string;
    /** What it shows, as a sentence. */
    title: string;
    /** No padding inside the panel: a table rules its own rows to the panel's edges. */
    flush?: boolean;
    children: Snippet;
    footer?: Snippet;
  }

  let { index, label, title, flush = false, children, footer }: Props = $props();
  const id = $props.id();
</script>

<section class="exp-section" aria-labelledby={`${id}-title`}>
  <header class="head">
    <span class="kicker index"><span class="number">{String(index).padStart(2, "0")}</span>{label}</span>
    <h3 id={`${id}-title`}>{title}</h3>
  </header>
  <div class={["panel", flush && "flush"]}>
    {@render children()}
    {#if footer}<div class="footer">{@render footer()}</div>{/if}
  </div>
</section>

<style>
  .exp-section {
    display: grid;
    gap: var(--gap-md);
    padding-inline: var(--gutter);
  }

  .head {
    display: grid;
    gap: var(--gap-xs);
  }

  .index {
    display: inline-flex;
    gap: var(--gap-sm);
    color: var(--accent);
  }

  .number {
    font-variant-numeric: tabular-nums;
  }

  h3 {
    margin: 0;
    color: var(--text-1);
    font-size: var(--font-xl);
    font-weight: 500;
    line-height: 1.4;
    overflow-wrap: anywhere;
  }

  .panel {
    display: grid;
    gap: var(--gap-md);
    min-width: 0;
    padding: var(--gap-md);
    border: 1px solid var(--border);
    background: var(--surface-2);
  }

  .panel.flush {
    gap: 0;
    padding: 0;
  }

  .footer {
    margin: 0 calc(-1 * var(--gap-md)) calc(-1 * var(--gap-md));
    padding: var(--gap-sm) var(--gap-md);
    border-top: 1px solid var(--border);
    color: var(--text-3);
    font-size: var(--font-sm);
    line-height: 1.5;
  }

  .panel.flush .footer {
    margin: 0;
  }
</style>
