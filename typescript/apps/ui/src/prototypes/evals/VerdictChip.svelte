<script lang="ts">
  /* A suite's verdict as the SDK reports it. The words #334 defines take their status hue; any
     other word still shows, as reported, in the neutral one. */
  import StatusChip, { type StatusKind } from "$lib/components/primitives/StatusChip.svelte";

  let { verdict }: { verdict: string } = $props();

  const KINDS: Record<string, StatusKind> = { pass: "complete", fail: "error", incomplete: "stuck", unscored: "idle" };
  const label = $derived(verdict ? verdict[0].toUpperCase() + verdict.slice(1) : verdict);
</script>

<StatusChip plain {label} kind={Object.hasOwn(KINDS, verdict) ? KINDS[verdict] : "idle"} />
