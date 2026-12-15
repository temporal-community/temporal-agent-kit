<script lang="ts">
  /* The experiment panes' shared controls, each pane showing the ones it reads. Every pane writes
     the same state, so k set on Results is k on Cost too. */
  import Select from "$lib/components/primitives/Select.svelte";
  import { experiments } from "$lib/state/experiments.svelte";
  import type { ExperimentView } from "./ExperimentFrame.svelte";

  type Control = "k" | "criterion" | "policy" | "variant" | "reference";
  let { view, show }: { view: ExperimentView; show: Control[] } = $props();

  /* k past the repetitions has no estimate; past twenty the options stop helping. */
  const kOptions = $derived(Array.from({ length: Math.min(view.maxK, 20) }, (_, i) => ({ value: String(i + 1), label: String(i + 1) })));
  const criterionOptions = $derived([
    { value: "", label: "Suite verdict" },
    ...view.checks.map((name) => ({ value: name, label: name, group: "One check" }))
  ]);
  const variantOptions = $derived(view.matrix.variants.map((id) => ({ value: id, label: id })));
  const POLICY = [
    { value: "exclude", label: "Left out of n" },
    { value: "fail", label: "Counted as fails" }
  ];
  const criterionValue = $derived(experiments.criterion.kind === "check" ? experiments.criterion.name : "");
  const variantOf = (id: string | null) => (id && view.matrix.variants.includes(id) ? id : view.matrix.variants[0]);
</script>

<div class="controls" role="group" aria-label="Experiment controls">
  {#if show.includes("k")}
    <Select
      class="control"
      value={String(view.k)}
      options={kOptions}
      aria-label="k, the number of attempts"
      onchange={(v) => (experiments.k = Number(v))}
    >{#snippet lead()}<span class="lead">k</span>{/snippet}</Select>
  {/if}
  {#if show.includes("criterion")}
    <Select
      class="control"
      value={criterionValue}
      options={criterionOptions}
      aria-label="What counts as a pass"
      onchange={(v) => (experiments.criterion = v ? { kind: "check", name: v } : { kind: "verdict" })}
    >{#snippet lead()}<span class="lead">Pass</span>{/snippet}</Select>
  {/if}
  {#if show.includes("policy")}
    <Select
      class="control"
      value={experiments.policy}
      options={POLICY}
      aria-label="Eval errors"
      onchange={(v) => (experiments.policy = v === "fail" ? "fail" : "exclude")}
    >{#snippet lead()}<span class="lead">Eval errors</span>{/snippet}</Select>
  {/if}
  {#if show.includes("variant")}
    <Select
      class="control"
      value={variantOf(experiments.diagnosticsVariant)}
      options={variantOptions}
      aria-label="Agent variant"
      onchange={(v) => (experiments.diagnosticsVariant = v)}
    >{#snippet lead()}<span class="lead">Agent variant</span>{/snippet}</Select>
  {/if}
  {#if show.includes("reference")}
    <Select
      class="control"
      value={variantOf(experiments.costReference)}
      options={variantOptions}
      aria-label="Compared with"
      onchange={(v) => (experiments.costReference = v)}
    >{#snippet lead()}<span class="lead">Compared with</span>{/snippet}</Select>
  {/if}
</div>

<style>
  .controls {
    display: flex;
    flex-wrap: wrap;
    gap: var(--gap-sm);
    padding-inline: var(--gutter);
  }

  .lead {
    color: var(--text-3);
  }
</style>
