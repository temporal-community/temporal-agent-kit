<script lang="ts">
  import { SmoothStepEdge, type EdgeProps, type SmoothStepPathOptions } from "@xyflow/svelte";

  /* xyflow's Svelte edge wrapper passes an edge's `data` to its component but never its
     `pathOptions`, so flowProjection sends a wrap's corners and bend in `data`. */
  let props: EdgeProps = $props();
</script>

<SmoothStepEdge {...props} pathOptions={props.data?.pathOptions as SmoothStepPathOptions | undefined} />
