<script lang="ts" module>
  import type { FoldStatus } from "$lib/state/foldRuns";

  /** One segment of a folded card's run strip, in the order the runs ran. */
  export interface RunStripSegment {
    key: string;
    /** Relative width; the card weighs a run by its calls. */
    weight: number;
    status: FoldStatus | "hidden";
    /** Drawn inside the segment when the name fits; null when it does not. */
    label: string | null;
    heading: string;
    detail: string;
    /** Where pressing the segment drills to; null for a segment that opens nothing. */
    path: readonly string[] | null;
  }
</script>

<script lang="ts">
  import { whenFocused } from "@tanstack/charts";
  import { decorative } from "@tanstack/charts/mark/decorative";
  import { rect } from "@tanstack/charts/rect";
  import { scaleLinear } from "@tanstack/charts/scales/linear";
  import { defineChart } from "@tanstack/charts/scene";
  import { Chart } from "@tanstack/charts/svelte";
  import { text } from "@tanstack/charts/text";
  import { tooltip } from "@tanstack/charts/tooltip";
  import { portal } from "@tanstack/charts/tooltip/portal";
  import { untrack } from "svelte";
  import TipCard from "$lib/components/primitives/TipCard.svelte";

  interface Props {
    segments: readonly RunStripSegment[];
    variant: "model" | "tool";
    ariaLabel: string;
    onOpen: (path: readonly string[]) => void;
  }

  let { segments, variant, ariaLabel, onOpen }: Props = $props();

  const HEIGHT = 16;

  /* Status colors, the same recipe the card's status glyphs and chips use. A rect's fill is
     constant, so each status is its own mark. */
  const fills: Record<RunStripSegment["status"], string> = $derived({
    done: "color-mix(in srgb, var(--text-3) 38%, transparent)",
    running: `color-mix(in srgb, var(${variant === "tool" ? "--tool" : "--model"}) 70%, transparent)`,
    waiting: "color-mix(in srgb, var(--queue) 45%, transparent)",
    failed: "color-mix(in srgb, var(--error) 75%, transparent)",
    hidden: "color-mix(in srgb, var(--text-3) 14%, transparent)"
  });

  /* The focus outline in the segment's own color at full strength, so a hovered failure rings
     red and a live call rings in its model or tool color. */
  const outlines: Record<RunStripSegment["status"], string> = $derived({
    done: "var(--text-1)",
    running: `var(${variant === "tool" ? "--tool" : "--model"})`,
    waiting: "var(--queue)",
    failed: "var(--error)",
    hidden: "var(--text-2)"
  });

  const STATUSES = ["done", "running", "waiting", "failed", "hidden"] as const;

  interface Row extends RunStripSegment {
    x1: number;
    x2: number;
    mid: number;
    y1: number;
    y2: number;
    labelY: number;
  }

  const rows = $derived.by((): Row[] => {
    let at = 0;
    return segments.map((segment) => {
      const x1 = at;
      at += segment.weight;
      return { ...segment, x1, x2: at, mid: (x1 + at) / 2, y1: 0, y2: 1, labelY: 0.5 };
    });
  });
  const total = $derived(rows.at(-1)?.x2 ?? 1);

  /* What the strip shows, as one string. The card hands down a new segment list on every pass of
     the projection (every frame while a run streams); the chart is rebuilt only when this
     changes, so an unchanged strip costs nothing. */
  const signature = $derived(
    [variant, ...segments.map((segment) => [segment.key, segment.weight, segment.status, segment.label, segment.heading, segment.detail, segment.path?.join("/")].join("\u0001"))].join("\u0002")
  );

  const definition = $derived.by(() => {
    void signature;
    return untrack(() => buildDefinition());
  });

  function buildDefinition() {
    return defineChart(
      {
        margin: 0,
        marks: [
          ...STATUSES.flatMap((status) => {
            const ofStatus = rows.filter((row) => row.status === status);
            return ofStatus.length
              ? [rect(ofStatus, { id: `runs-${status}`, key: "key", x: "mid", x1: "x1", x2: "x2", y: "labelY", y1: "y1", y2: "y2", fill: fills[status], inset: 1, radius: 2 })]
              : [];
          }),
          decorative(
            text(
              rows.filter((row) => row.label),
              { id: "labels", key: "key", x: "x1", y: "labelY", text: "label", anchor: "start", dx: 5, fontSize: 10, fill: "var(--color-content-primary)" }
            )
          ),
          /* The focused segment is outlined rather than ringed: a ring on a 16px bar reads as a dot. */
          ...STATUSES.flatMap((status) => {
            const ofStatus = rows.filter((row) => row.status === status);
            return ofStatus.length
              ? [whenFocused(rect(ofStatus, { id: `focused-${status}`, key: "key", x: "mid", x1: "x1", x2: "x2", y: "labelY", y1: "y1", y2: "y2", fill: "transparent", stroke: outlines[status], strokeWidth: 1.5, inset: 0.75, radius: 2 }))]
              : [];
          })
        ],
        scales: {
          x: { scale: scaleLinear().domain([0, total]), nice: false, axis: false, grid: false },
          y: { scale: scaleLinear().domain([0, 1]), nice: false, axis: false, grid: false }
        }
      },
      {
        focus: "nearest-x",
        keyboard: true,
        focusRing: false,
        /* `use`, not a spread (usageChart has why); a portal, so the card cannot clip it. */
        tooltip: { use: tooltip, portal, placement: "top", offset: 8 }
      }
    );
  }

  function segmentOf(datum: unknown): Row | undefined {
    return typeof datum === "object" && datum !== null && "heading" in datum ? (datum as Row) : undefined;
  }
</script>

<!-- The canvas would take a press here for a press on the card (and open its inspector), so the
     strip keeps its pointer to itself; the chart owns hover, keyboard and activation. -->
<div
  class="run-strip nodrag nopan nowheel"
  role="presentation"
  onpointerdown={(event) => event.stopPropagation()}
  onmousedown={(event) => event.stopPropagation()}
  onclick={(event) => event.stopPropagation()}
>
  <Chart
    {definition}
    height={HEIGHT}
    {ariaLabel}
    onSelect={(point) => {
      const path = segmentOf(point?.datum)?.path;
      if (path) onOpen(path);
    }}
  >
    {#snippet tooltipBody({ points })}
      {@const segment = points.map((point) => segmentOf(point.datum)).find(Boolean)}
      {#if segment}
        <TipCard heading={segment.heading} body={segment.detail || null} />
      {/if}
    {/snippet}
  </Chart>
</div>

<style>
  .run-strip {
    flex: none;
    min-width: 0;
    height: 16px;
    margin-block: 3px;
    cursor: pointer;
  }
</style>
