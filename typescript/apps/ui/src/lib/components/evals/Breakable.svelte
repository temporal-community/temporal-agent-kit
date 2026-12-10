<script lang="ts">
  /* A code name (an evaluator's function name, a suite's class name) with line breaks allowed after
     each underscore and before each capital, so it wraps at its own word boundaries. */
  let { text }: { text: string } = $props();
  const parts = $derived(text.split(/(?<=_)|(?<=[a-z0-9])(?=[A-Z])/));
</script>

{#each parts as part, i (i)}{part}{#if i < parts.length - 1}<wbr />{/if}{/each}
