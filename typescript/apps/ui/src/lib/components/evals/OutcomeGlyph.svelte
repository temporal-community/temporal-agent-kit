<script lang="ts">
  /* A completed run's glyph: the state's own glyph when every evaluator ended the same way, as the
     chat and Logs draw a finished step, and the rollup ring only when there's a mix to split.
     All completed, the check takes the Completed word's hue beside it (one status, one hue); a
     single problem keeps its own hue, as the ring keeps the evaluators'. */
  import { STATUS_TONES } from "$lib/components/primitives/StatusChip.svelte";
  import RingRollup from "./RingRollup.svelte";
  import { GLYPH_HUE, GLYPHS, type Outcome } from "$lib/state/evalRuns.svelte";

  let { outcome }: { outcome: Outcome } = $props();
</script>

{#if outcome.glyph}
  <span class="glyph" style:color={`var(${outcome.glyph === "scored" ? `--${STATUS_TONES.complete}` : GLYPH_HUE[outcome.glyph]})`} role="img" aria-label={outcome.tally} data-tip={outcome.tally}>
    <!-- Keyed, so a pane that moves to another run swaps the icon, not only its hue. -->
    {#key outcome.glyph}
      {@const Icon = GLYPHS[outcome.glyph]}
      <Icon size={13} aria-hidden="true" />
    {/key}
  </span>
{:else}
  <RingRollup segments={outcome.segments} label={outcome.tally} />
{/if}

<style>
  .glyph {
    display: inline-flex;
    flex: none;
  }
</style>
