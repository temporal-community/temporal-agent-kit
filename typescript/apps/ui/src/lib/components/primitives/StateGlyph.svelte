<script lang="ts">
  import {
    AlertTriangle,
    CheckCircle2,
    ShieldAlert,
    XCircle
  } from "@lucide/svelte";
  import type { StatusKind } from "$lib/components/primitives/StatusChip.svelte";

  /**
   * The glyph that leads a title, and only where the glyph is the state:
   * finished, waiting on a person, failed, or in motion. Live in-motion and
   * queued states use Ring v2 circular motion glyphs so thinking, streaming,
   * tool calls, delegation, and queued work read distinctly at a glance.
   */
  interface Props {
    kind: StatusKind;
    running?: boolean;
    size?: number;
  }

  let { kind, running = false, size = 14 }: Props = $props();

  type RingMode = "thinking" | "streaming" | "tool" | "delegating" | "queued";

  const ringMode = $derived.by((): RingMode | null => {
    if (kind === "queued") return "queued";
    if (!running) return null;
    if (kind === "reasoning" || kind === "thinking") return "thinking";
    if (kind === "model") return "streaming";
    if (kind === "tool") return "tool";
    if (kind === "delegating") return "delegating";
    return "streaming";
  });

  const STATIC_GLYPHS: Partial<Record<StatusKind, typeof CheckCircle2>> = {
    available: CheckCircle2,
    complete: CheckCircle2,
    approval: ShieldAlert,
    stuck: AlertTriangle,
    blocked: AlertTriangle,
    error: XCircle
  };

  const StaticGlyph = $derived(ringMode ? null : STATIC_GLYPHS[kind]);
</script>

{#if ringMode}
  <span
    class={["state-glyph", "ring-glyph", `ring-${ringMode}`]}
    style:width={`${size}px`}
    style:height={`${size}px`}
    aria-hidden="true"
  >
    <svg viewBox="0 0 48 48">
      {#if ringMode === "thinking"}
        <circle class="outer" cx="24" cy="24" r="18" pathLength="100" />
        <circle class="inner" cx="24" cy="24" r="11" pathLength="100" />
      {:else if ringMode === "streaming"}
        <circle class="ring" cx="24" cy="24" r="18" pathLength="100" />
        <g class="run">
          <circle class="tail" cx="24" cy="24" r="18" pathLength="100" />
          <circle class="comet" cx="24" cy="24" r="18" pathLength="100" />
        </g>
      {:else if ringMode === "tool"}
        <circle class="ring" cx="24" cy="24" r="18" pathLength="100" />
        <circle class="echo" cx="24" cy="24" r="18" pathLength="100" />
        <circle class="dot" cx="24" cy="24" r="4" />
      {:else if ringMode === "delegating"}
        <circle class="ring" cx="24" cy="24" r="18" pathLength="100" />
        <g class="orbit">
          <circle class="dot" cx="24" cy="6" r="3.5" />
          <circle class="dot sat2" cx="24" cy="42" r="3.5" />
        </g>
        <circle class="dot" cx="24" cy="24" r="3.5" />
      {:else if ringMode === "queued"}
        <circle class="ring" cx="24" cy="24" r="18" pathLength="100" />
        <circle class="dot" cx="24" cy="24" r="3.5" />
      {/if}
    </svg>
  </span>
{:else if StaticGlyph}
  <span class="state-glyph" aria-hidden="true">
    <StaticGlyph {size} />
  </span>
{/if}

<style>
  .state-glyph {
    flex: 0 0 auto;
    display: inline-flex;
    align-items: center;
    justify-content: center;
    color: var(--status-color, currentColor);
  }

  .ring-glyph {
    --ring-cycle: 1s;
  }

  .ring-glyph svg {
    width: 100%;
    height: 100%;
    display: block;
    overflow: visible;
  }

  .ring-glyph circle,
  .ring-glyph g {
    fill: none;
    stroke: currentColor;
    stroke-width: 4.2;
    stroke-linecap: round;
    stroke-linejoin: round;
    transform-box: view-box;
    transform-origin: 24px 24px;
  }

  .ring-glyph .dot {
    fill: currentColor;
    stroke: none;
  }

  .ring-thinking .outer {
    stroke-dasharray: 75 25;
    animation: ring-spin calc(var(--ring-cycle) * 1.4) linear infinite;
  }

  .ring-thinking .inner {
    stroke-dasharray: 34 66;
    opacity: 0.55;
    animation: ring-spin-rev calc(var(--ring-cycle) * 2.2) linear infinite;
  }

  .ring-streaming .ring {
    opacity: 0.38;
  }

  .ring-streaming .run {
    animation: ring-spin calc(var(--ring-cycle) * 1.6) linear infinite;
  }

  .ring-streaming .tail {
    stroke-dasharray: 34 66;
    stroke-dashoffset: 12;
    opacity: 0.35;
  }

  .ring-streaming .comet {
    stroke-dasharray: 22 78;
  }

  .ring-tool .ring {
    opacity: 0.35;
  }

  .ring-tool .dot {
    transform: translateY(-15px);
    animation: ring-tool-dot calc(var(--ring-cycle) * 2) ease-in-out infinite;
  }

  .ring-tool .echo {
    stroke-dasharray: 12 88;
    stroke-dashoffset: 6;
    transform: rotate(-90deg);
    animation: ring-tool-echo calc(var(--ring-cycle) * 2) ease-in-out infinite;
  }

  .ring-delegating .ring {
    opacity: 0.25;
  }

  .ring-delegating .orbit {
    animation: ring-spin calc(var(--ring-cycle) * 3.2) ease-in-out infinite;
  }

  .ring-delegating .sat2 {
    opacity: 0.5;
  }

  .ring-queued .ring {
    stroke-dasharray: 0.01 9.99;
    animation: ring-spin calc(var(--ring-cycle) * 8) linear infinite;
  }

  .ring-queued .dot {
    opacity: 0.5;
  }

  @keyframes ring-spin {
    to {
      transform: rotate(360deg);
    }
  }

  @keyframes ring-spin-rev {
    to {
      transform: rotate(-360deg);
    }
  }

  @keyframes ring-tool-dot {
    0%,
    90%,
    100% {
      transform: translateY(0);
    }
    35%,
    55% {
      transform: translateY(-15px);
    }
  }

  @keyframes ring-tool-echo {
    0%,
    30% {
      opacity: 0;
    }
    40%,
    60% {
      opacity: 1;
    }
    75%,
    100% {
      opacity: 0;
    }
  }

  @media (prefers-reduced-motion: reduce) {
    .ring-glyph circle,
    .ring-glyph g {
      animation: none;
    }
  }
</style>
