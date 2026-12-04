<script lang="ts">
  import { Scan } from "@lucide/svelte";
  import { ControlButton, useStore, useSvelteFlow, type FitViewOptions, type Node } from "@xyflow/svelte";
  import { knownFitViewport, withFitBound } from "./AutoFitView.svelte";

  interface Props {
    graphNodes: readonly Node[];
    fitViewOptions: FitViewOptions<Node>;
  }

  let { graphNodes, fitViewOptions }: Props = $props();
  const { setViewport } = useSvelteFlow();
  const store = useStore();

  function fitToGraph(): void {
    const viewport = knownFitViewport(graphNodes, store.width, store.height, fitViewOptions);
    if (!viewport) return;
    void withFitBound(setViewport(viewport, { duration: 120 }));
  }
</script>

<ControlButton
  class="graph-fit-top"
  aria-label="Fit graph in view"
  title="Fit graph in view"
  onclick={fitToGraph}
>
  <Scan size={14} />
</ControlButton>
