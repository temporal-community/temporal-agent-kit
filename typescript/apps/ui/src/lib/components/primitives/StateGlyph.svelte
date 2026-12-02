<script lang="ts">
  import { AlertTriangle } from "@lucide/svelte";
  import type { StatusKind } from "$lib/components/primitives/StatusChip.svelte";

  /**
   * The glyph that leads a title, and only where the glyph is the state: finished, waiting on a
   * person or a client, failed, or in motion. Every state is drawn on the same Ring v2 circle, so a
   * glyph holds its place as its state changes and only its marks and motion differ. Rotation is
   * busy, a pulse is waiting on someone outside the agent, and a mark drawn once is settled.
   */
  interface Props {
    kind: StatusKind;
    running?: boolean;
    size?: number;
    /** Known progress, 0–100: live work whose total is known fills the ring instead of spinning. */
    progress?: number;
    /** A finished group that ended mixed: one ring split by how many succeeded and failed. */
    rollup?: { done: number; failed: number };
  }

  let { kind, running = false, size = 14, progress, rollup }: Props = $props();

  /* Rollup segments in a fixed order, done then failed; 6% of the lap leaves a gap past each cap. */
  const segments = $derived.by(() => {
    if (!rollup) return [];
    const total = rollup.done + rollup.failed;
    let at = 0;
    return (["done", "failed"] as const).map((tone) => {
      const share = (rollup[tone] / total) * 100;
      const segment = { tone, length: Math.max(0.01, share - 6), turn: -90 + (at + 3) * 3.6 };
      at += share;
      return segment;
    });
  });

  type RingMode =
    | "starting"
    | "planning"
    | "thinking"
    | "streaming"
    | "tool"
    | "toolwait"
    | "progress"
    | "delegating"
    | "idle"
    | "offline"
    | "unknown"
    | "interrupted"
    | "expired"
    | "rollup"
    | "queued"
    | "retrying"
    | "stalled"
    | "approval"
    | "callback"
    | "autoreview"
    | "steer"
    | "steered"
    | "steerdrop"
    | "succeeded"
    | "failed"
    | "rejected"
    | "closed";

  /* States that are a fact whatever `running` says. */
  const FIXED: Partial<Record<StatusKind, RingMode>> = {
    queued: "queued",
    retrying: "retrying",
    stuck: "stalled",
    starting: "starting",
    connecting: "starting",
    offline: "offline",
    unknown: "unknown",
    interrupted: "interrupted",
    expired: "expired",
    approval: "approval",
    callback: "callback",
    autoreview: "autoreview",
    steer: "steer",
    steered: "steered",
    steerdrop: "steerdrop",
    available: "succeeded",
    complete: "succeeded",
    error: "failed",
    rejected: "rejected",
    closed: "closed"
  };

  const ringMode = $derived.by((): RingMode | null => {
    if (rollup && rollup.done > 0 && rollup.failed > 0) return "rollup";
    const fixed = FIXED[kind];
    if (fixed) return fixed;
    if (!running) return null;
    if (progress != null) return "progress";
    if (kind === "idle") return "idle";
    if (kind === "toolwait") return "toolwait";
    if (kind === "planning") return "planning";
    if (kind === "reasoning" || kind === "thinking") return "thinking";
    if (kind === "tool") return "tool";
    if (kind === "delegating") return "delegating";
    return "streaming";
  });

  /* A settled mark draws itself only when this glyph changes into it. Mounted already settled, as a
     row scrolled back into a long list is, it rests on its final frame instead of replaying. */
  let lastMode: RingMode | null | undefined;
  const settling = $derived.by(() => {
    const changed = lastMode !== undefined && lastMode !== ringMode;
    lastMode = ringMode;
    return changed;
  });

  /* Every looping ring starts as if at page load, so parallel spinners move together. */
  const syncPhase = (el: HTMLElement) => el.style.setProperty("--ring-sync", `-${Math.round(performance.now())}ms`);
</script>

{#if ringMode}
  <span
    {@attach syncPhase}
    class={["state-glyph", "ring-glyph", `ring-${ringMode}`, settling && "settling"]}
    style:width={`${size}px`}
    style:height={`${size}px`}
    aria-hidden="true"
  >
    <svg viewBox="0 0 48 48">
      {#if ringMode === "starting"}
        <circle class="ring" cx="24" cy="24" r="18" pathLength="100" />
      {:else if ringMode === "planning"}
        <circle class="arc" cx="24" cy="24" r="18" pathLength="100" />
        <circle class="arc" cx="24" cy="24" r="18" pathLength="100" />
        <circle class="arc" cx="24" cy="24" r="18" pathLength="100" />
      {:else if ringMode === "thinking"}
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
      {:else if ringMode === "toolwait"}
        <circle class="ring" cx="24" cy="24" r="18" pathLength="100" />
        <circle class="hollow" cx="24" cy="24" r="5" />
      {:else if ringMode === "progress"}
        <circle class="ring" cx="24" cy="24" r="18" pathLength="100" />
        <circle class="arc" cx="24" cy="24" r="18" pathLength="100" style:stroke-dasharray={`${Math.min(100, Math.max(0, progress ?? 0))} 110`} />
      {:else if ringMode === "idle"}
        <circle class="ring" cx="24" cy="24" r="18" pathLength="100" />
        <circle class="dot" cx="24" cy="24" r="4" />
      {:else if ringMode === "offline"}
        <circle class="ring" cx="24" cy="24" r="18" pathLength="100" />
        <path d="M17 24H31" />
      {:else if ringMode === "unknown"}
        <circle class="ring" cx="24" cy="24" r="18" pathLength="100" />
      {:else if ringMode === "interrupted"}
        <circle class="ring" cx="24" cy="24" r="18" pathLength="100" />
        <circle class="dot" cx="24" cy="24" r="4" />
      {:else if ringMode === "expired"}
        <circle class="ring" cx="24" cy="24" r="18" pathLength="100" />
        <circle class="disc" cx="24" cy="24" r="6" />
      {:else if ringMode === "rollup"}
        {#each segments as segment (segment.tone)}
          <circle
            class={["seg", segment.tone]}
            cx="24"
            cy="24"
            r="18"
            pathLength="100"
            style:stroke-dasharray={`${segment.length} 110`}
            style:transform={`rotate(${segment.turn}deg)`}
          />
        {/each}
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
      {:else if ringMode === "retrying"}
        <circle class="ring" cx="24" cy="24" r="18" pathLength="100" />
        <circle class="arc" cx="24" cy="24" r="18" pathLength="100" />
        <path class="head" d="M21 2.2L25 6L21 9.8" />
      {:else if ringMode === "stalled"}
        <circle class="ring" cx="24" cy="24" r="18" pathLength="100" />
        <circle class="dot d1" cx="16" cy="24" r="2.8" />
        <circle class="dot d2" cx="24" cy="24" r="2.8" />
        <circle class="dot d3" cx="32" cy="24" r="2.8" />
      {:else if ringMode === "approval"}
        <circle class="halo" cx="24" cy="24" r="18" pathLength="100" />
        <circle class="ring" cx="24" cy="24" r="18" pathLength="100" />
        <circle class="dot" cx="24" cy="24" r="6" />
      {:else if ringMode === "callback"}
        <circle class="ring" cx="24" cy="24" r="18" pathLength="100" />
        <circle class="hollow" cx="24" cy="24" r="5" />
        <circle class="dot" cx="24" cy="43" r="3.5" />
      {:else if ringMode === "autoreview"}
        <circle class="ring" cx="24" cy="24" r="18" pathLength="100" />
        <circle class="judge" cx="24" cy="24" r="18" pathLength="100" />
        <circle class="dot" cx="24" cy="24" r="6" />
      {:else if ringMode === "steer"}
        <circle class="outer" cx="24" cy="24" r="18" pathLength="100" />
        <circle class="dot bead" cx="24" cy="6" r="5" />
      {:else if ringMode === "steered"}
        <circle class="ring" cx="24" cy="24" r="18" pathLength="100" />
        <circle class="dot bead" cx="24" cy="24" r="5" />
      {:else if ringMode === "steerdrop"}
        <circle class="ring" cx="24" cy="24" r="18" pathLength="100" />
        <circle class="bead" cx="40" cy="8" r="4" />
      {:else if ringMode === "succeeded"}
        <circle class="ring draw" cx="24" cy="24" r="18" pathLength="100" />
        <path class="check draw" d="M15.5 24.5L21.5 30.5L33 18" pathLength="100" />
      {:else if ringMode === "failed"}
        <circle class="ring draw" cx="24" cy="24" r="18" pathLength="100" />
        <path class="x draw" d="M18 18L30 30" pathLength="100" />
        <path class="x draw" d="M30 18L18 30" pathLength="100" />
      {:else if ringMode === "rejected"}
        <circle class="ring" cx="24" cy="24" r="18" pathLength="100" />
        <path class="no" d="M16 24H32" />
      {:else if ringMode === "closed"}
        <circle class="ring" cx="24" cy="24" r="18" pathLength="100" />
      {/if}
    </svg>
  </span>
{:else if kind === "blocked"}
  <span class="state-glyph" aria-hidden="true">
    <AlertTriangle {size} />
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
    --ring-settle: calc(var(--ring-cycle) * 0.9);
  }

  .ring-glyph svg {
    width: 100%;
    height: 100%;
    display: block;
    overflow: visible;
  }

  .ring-glyph circle,
  .ring-glyph path,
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

  /* A mark that draws in: one dash as long as the shape, and a gap longer than it so a round cap
     never leaks a stray dot. At rest it is fully drawn. */
  .ring-glyph .draw {
    stroke-dasharray: 100 110;
  }

  .ring-starting .ring {
    stroke-dasharray: 5 5;
    animation: ring-start calc(var(--ring-cycle) * 2.4) ease-in-out var(--ring-sync, 0s) infinite;
  }

  .ring-planning .arc {
    stroke-dasharray: 26.5 110;
    animation: ring-plan calc(var(--ring-cycle) * 2.4) ease-out var(--ring-sync, 0s) infinite backwards;
  }

  .ring-planning .arc:nth-child(1) {
    transform: rotate(-90deg);
  }

  .ring-planning .arc:nth-child(2) {
    transform: rotate(30deg);
    animation-delay: calc(var(--ring-sync, 0s) + var(--ring-cycle) * 0.34);
  }

  .ring-planning .arc:nth-child(3) {
    transform: rotate(150deg);
    animation-delay: calc(var(--ring-sync, 0s) + var(--ring-cycle) * 0.67);
  }

  .ring-thinking .outer,
  .ring-steer .outer {
    stroke-dasharray: 75 25;
    animation: ring-spin calc(var(--ring-cycle) * 1.4) linear var(--ring-sync, 0s) infinite;
  }

  .ring-thinking .inner {
    stroke-dasharray: 34 66;
    opacity: 0.55;
    animation: ring-spin-rev calc(var(--ring-cycle) * 2.2) linear var(--ring-sync, 0s) infinite;
  }

  .ring-streaming .ring {
    opacity: 0.38;
  }

  .ring-streaming .run {
    animation: ring-spin calc(var(--ring-cycle) * 1.6) linear var(--ring-sync, 0s) infinite;
  }

  .ring-streaming .tail {
    stroke-dasharray: 34 66;
    stroke-dashoffset: 12;
    opacity: 0.35;
  }

  .ring-streaming .comet {
    stroke-dasharray: 22 78;
  }

  .ring-tool .ring,
  .ring-steerdrop .ring {
    opacity: 0.35;
  }

  .ring-tool .dot {
    transform: translateY(-15px);
    animation: ring-tool-dot calc(var(--ring-cycle) * 2) ease-in-out var(--ring-sync, 0s) infinite;
  }

  .ring-tool .echo {
    stroke-dasharray: 12 88;
    stroke-dashoffset: 6;
    transform: rotate(-90deg);
    animation: ring-tool-echo calc(var(--ring-cycle) * 2) ease-in-out var(--ring-sync, 0s) infinite;
  }

  /* Awaiting tool: the call went out and the model is blocked on its result. The dashed ring
     drifts and the hollow centre, the missing result, pulses. */
  .ring-toolwait .ring {
    stroke-dasharray: 7 5.5;
    animation: ring-spin calc(var(--ring-cycle) * 8) linear var(--ring-sync, 0s) infinite;
  }

  .ring-toolwait .hollow {
    animation: ring-pulse calc(var(--ring-cycle) * 3.2) ease-in-out var(--ring-sync, 0s) infinite;
  }

  /* Progress: the only motion driven by data, not a clock. Its track carries the glyph at 0%, so it
     takes the streaming track's contrast. */
  .ring-progress .ring {
    opacity: 0.38;
  }

  .ring-delegating .ring {
    opacity: 0.25;
  }

  /* Idle: alive and reachable with nothing to do. The only motion is a slow breath. */
  .ring-idle .ring,
  .ring-offline .ring,
  .ring-expired .ring {
    opacity: 0.35;
  }

  .ring-idle .dot {
    animation: ring-breathe calc(var(--ring-cycle) * 3.2) ease-in-out var(--ring-sync, 0s) infinite;
  }

  /* Unknown: a faint ring and nothing else, so it never claims a state it may not be in. */
  .ring-unknown .ring {
    opacity: 0.35;
    animation: ring-faint calc(var(--ring-cycle) * 3.2) ease-in-out var(--ring-sync, 0s) infinite;
  }

  /* Interrupted: the ring opens a gap centred on twelve. The loop was broken from outside. */
  .ring-interrupted .ring {
    stroke-dasharray: 82 18;
    transform: rotate(-57.6deg);
  }

  /* Expired: the approval button, emptied. Nobody answered in time. */
  .ring-expired .disc {
    fill: none;
  }

  .ring-rollup .done {
    color: var(--text-3);
  }

  .ring-rollup .failed {
    color: var(--error);
  }

  .ring-progress .arc {
    transform: rotate(-90deg);
    transition: stroke-dasharray var(--duration-settle) var(--ease-out);
  }

  .ring-delegating .orbit {
    animation: ring-spin calc(var(--ring-cycle) * 3.2) ease-in-out var(--ring-sync, 0s) infinite;
  }

  .ring-delegating .sat2 {
    opacity: 0.5;
  }

  .ring-queued .ring {
    stroke-dasharray: 0.01 9.99;
    animation: ring-spin calc(var(--ring-cycle) * 8) linear var(--ring-sync, 0s) infinite;
  }

  .ring-queued .dot {
    opacity: 0.5;
  }

  .ring-retrying .ring {
    opacity: 0.22;
  }

  .ring-retrying .arc {
    stroke-dasharray: 100 110;
    stroke-dashoffset: 16;
    transform: rotate(-90deg);
    animation: ring-retry calc(var(--ring-cycle) * 1.8) ease-in-out var(--ring-sync, 0s) infinite;
  }

  .ring-retrying .head {
    transform: rotate(302.4deg);
    animation: ring-retry-head calc(var(--ring-cycle) * 1.8) ease-in-out var(--ring-sync, 0s) infinite;
  }

  .ring-stalled .ring {
    opacity: 0.35;
  }

  .ring-stalled .d1 {
    animation: ring-stall-a calc(var(--ring-cycle) * 3.2) ease-in-out var(--ring-sync, 0s) infinite;
  }

  .ring-stalled .d2 {
    animation: ring-stall-b calc(var(--ring-cycle) * 3.2) ease-in-out var(--ring-sync, 0s) infinite;
  }

  .ring-stalled .d3 {
    opacity: 0.3;
    animation: ring-stall-c calc(var(--ring-cycle) * 3.2) ease-in-out var(--ring-sync, 0s) infinite;
  }

  /* Awaiting approval: the only glyph that grows past its ring. It is asking the room. */
  .ring-approval .halo {
    opacity: 0;
    animation: ring-halo calc(var(--ring-cycle) * 2) ease-out var(--ring-sync, 0s) infinite;
  }

  /* Awaiting client: the ring opens at six, and the dot waits in the gap for the client. */
  .ring-callback .ring {
    stroke-dasharray: 86 14;
    transform: rotate(115.2deg);
  }

  .ring-callback .dot,
  .ring-callback .hollow,
  .ring-steer .bead {
    animation: ring-pulse calc(var(--ring-cycle) * 3.2) ease-in-out var(--ring-sync, 0s) infinite;
  }

  .ring-callback .hollow {
    animation-delay: calc(var(--ring-sync, 0s) - var(--ring-cycle) * 1.6);
  }

  /* Auto-reviewing: the approval button with a judge turning round it, and no halo, since no
     person is being asked yet. */
  .ring-autoreview .ring {
    opacity: 0.3;
  }

  .ring-autoreview .judge {
    stroke-dasharray: 30 70;
    animation: ring-spin calc(var(--ring-cycle) * 2.2) linear var(--ring-sync, 0s) infinite;
  }

  .ring-steered .ring {
    opacity: 0.35;
  }

  .ring-steerdrop .bead {
    fill: none;
  }

  .ring-rejected .no {
    stroke-width: 8.4;
  }

  /* Closed: the ring seals with a tint, and nothing more goes in. */
  .ring-closed .ring {
    fill: currentColor;
    fill-opacity: 0.22;
  }

  .settling.ring-succeeded .ring,
  .settling.ring-failed .ring {
    transform: rotate(-90deg);
    animation: ring-draw var(--ring-settle) ease-out both;
  }

  .ring-succeeded .ring,
  .ring-failed .ring {
    transform: rotate(-90deg);
  }

  .settling.ring-succeeded .check {
    animation: ring-draw calc(var(--ring-settle) * 0.6) ease-out calc(var(--ring-settle) * 0.6) both;
  }

  .settling.ring-failed .x {
    animation: ring-draw calc(var(--ring-settle) * 0.4) ease-out calc(var(--ring-settle) * 0.7) both;
  }

  .settling.ring-failed .x:last-child {
    animation-delay: calc(var(--ring-settle) * 0.9);
  }

  .settling.ring-rejected .no {
    animation: ring-no calc(var(--ring-settle) * 0.6) ease-out both;
  }

  .settling.ring-closed .ring {
    animation: ring-seal var(--ring-settle) ease-out both;
  }

  .settling.ring-steered .bead {
    animation: ring-take var(--ring-settle) ease-in-out both;
  }

  .settling.ring-steerdrop .bead {
    animation: ring-shed var(--ring-settle) ease-out both;
  }

  @keyframes ring-start {
    0% {
      stroke-dasharray: 0.01 9.99;
      opacity: 1;
    }
    60%,
    80% {
      stroke-dasharray: 10 0;
      opacity: 1;
    }
    100% {
      stroke-dasharray: 10 0;
      opacity: 0;
    }
  }

  @keyframes ring-plan {
    0% {
      stroke-dashoffset: 31;
      opacity: 1;
    }
    30%,
    72% {
      stroke-dashoffset: 0;
      opacity: 1;
    }
    86% {
      stroke-dashoffset: 0;
      opacity: 0;
    }
    100% {
      stroke-dashoffset: 31;
      opacity: 0;
    }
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

  @keyframes ring-retry {
    0% {
      stroke-dashoffset: 105;
      opacity: 1;
    }
    70% {
      stroke-dashoffset: 16;
      opacity: 1;
    }
    78% {
      stroke-dashoffset: 16;
      opacity: 0;
    }
    100% {
      stroke-dashoffset: 105;
      opacity: 0;
    }
  }

  @keyframes ring-retry-head {
    0% {
      transform: rotate(-18deg);
      opacity: 0;
    }
    6% {
      opacity: 1;
    }
    70% {
      transform: rotate(302.4deg);
      opacity: 1;
    }
    78% {
      transform: rotate(302.4deg);
      opacity: 0;
    }
    100% {
      transform: rotate(-18deg);
      opacity: 0;
    }
  }

  @keyframes ring-stall-a {
    0%,
    100% {
      opacity: 0.3;
    }
    15%,
    70% {
      opacity: 1;
    }
  }

  @keyframes ring-stall-b {
    0%,
    20%,
    100% {
      opacity: 0.3;
    }
    35%,
    70% {
      opacity: 1;
    }
  }

  @keyframes ring-stall-c {
    0%,
    40%,
    60%,
    100% {
      opacity: 0.3;
    }
    50% {
      opacity: 0.6;
    }
  }

  @keyframes ring-breathe {
    0%,
    100% {
      opacity: 0.45;
      transform: scale(1);
    }
    50% {
      opacity: 1;
      transform: scale(1.18);
    }
  }

  @keyframes ring-faint {
    0%,
    100% {
      opacity: 0.2;
    }
    50% {
      opacity: 0.5;
    }
  }

  @keyframes ring-halo {
    0% {
      transform: scale(1);
      opacity: 0.7;
    }
    70%,
    100% {
      transform: scale(1.18);
      opacity: 0;
    }
  }

  @keyframes ring-pulse {
    0%,
    100% {
      opacity: 0.35;
    }
    50% {
      opacity: 1;
    }
  }

  @keyframes ring-draw {
    from {
      stroke-dashoffset: 105;
    }
  }

  @keyframes ring-no {
    from {
      transform: scaleX(0);
    }
  }

  @keyframes ring-seal {
    from {
      fill-opacity: 0;
    }
  }

  @keyframes ring-take {
    from {
      transform: translateY(-18px);
    }
  }

  @keyframes ring-shed {
    from {
      transform: translate(-16px, 16px);
    }
  }

  @media (prefers-reduced-motion: reduce) {
    .ring-glyph circle,
    .ring-glyph path,
    .ring-glyph g {
      animation: none;
      transition: none;
    }
  }
</style>
