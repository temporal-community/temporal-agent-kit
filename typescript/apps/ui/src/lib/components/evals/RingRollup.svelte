<script lang="ts">
  /* The Ring icon set's group rollup: one ring, a segment per hue sized by its count, in the
     order it's given. Still: a rollup never animates. */
  let { segments, label }: { segments: { hue: string; count: number }[]; label: string } = $props();

  /* No segment under 12% of the ring when there's more than one, so one evaluator in fifty still
     reads as an arc, not a dot past the gaps; the rest give up the difference in proportion. */
  const MIN_SHARE = 12;

  const drawn = $derived.by(() => {
    const used = segments.filter((s) => s.count > 0);
    const total = used.reduce((n, s) => n + s.count, 0);
    const raw = used.map((s) => (s.count / total) * 100);
    const small = used.length > 1 ? raw.filter((r) => r < MIN_SHARE) : [];
    const spare = 100 - small.length * MIN_SHARE;
    const large = raw.filter((r) => !(used.length > 1 && r < MIN_SHARE)).reduce((n, r) => n + r, 0);
    const shares = raw.map((r) => (used.length > 1 && r < MIN_SHARE ? MIN_SHARE : (r / large) * spare));
    let at = 0;
    return used.map((s, i) => {
      const share = shares[i];
      /* 6% leaves a gap past the round caps. */
      const length = used.length === 1 ? 100 : Math.max(0.01, share - 6);
      const turn = -90 + (at + (used.length === 1 ? 0 : 3)) * 3.6;
      at += share;
      return { hue: s.hue, dash: `${length.toFixed(2)} 110`, turn: `rotate(${turn.toFixed(1)}deg)` };
    });
  });
</script>

<span class="ring-rollup" role="img" aria-label={label} data-tip={label}>
  <svg viewBox="0 0 48 48">
    {#if drawn.length}
      {#each drawn as seg, i (i)}
        <circle cx="24" cy="24" r="18" pathLength="100" style:color={`var(${seg.hue})`} style:stroke-dasharray={seg.dash} style:transform={seg.turn} />
      {/each}
    {:else}
      <circle class="empty" cx="24" cy="24" r="18" pathLength="100" />
    {/if}
  </svg>
</span>

<style>
  .ring-rollup {
    display: inline-block;
    flex: none;
    /* A trace glyph's 13px, so a ring sits level with the check beside it. */
    width: 13px;
    height: 13px;
    line-height: 0;
  }

  svg {
    display: block;
    width: 100%;
    height: 100%;
    overflow: visible;
  }

  circle {
    fill: none;
    stroke: currentColor;
    stroke-width: 4.5;
    stroke-linecap: round;
    transform-box: view-box;
    transform-origin: 24px 24px;
  }

  .empty {
    color: var(--text-3);
    opacity: 0.35;
  }
</style>
