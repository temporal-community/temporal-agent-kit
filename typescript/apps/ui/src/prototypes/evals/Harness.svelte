<script lang="ts">
  /* Prototype: the eval panes on the console's own pane rail. Dev-only, mounted instead of the
     app by `?mock=evals`; the dev tools pick its `&data=` fixture set.
     Pick a suite in Eval suites, start a run from it, and read its scores. */
  import PaneRail, { type PaneDescription } from "$lib/panes/PaneRail.svelte";
  import { PANE_META } from "$lib/panes/registry";
  import { createPaneStack, makePane, type Pane } from "$lib/state/paneStack.svelte";
  import { FlaskConical, PanelLeft, Plus } from "@lucide/svelte";
  import { untrack } from "svelte";
  import NewRunForm from "./NewRunForm.svelte";
  import RunsPane from "./RunsPane.svelte";
  import ScoresPane from "./ScoresPane.svelte";
  import SuitesPane from "./SuitesPane.svelte";
  import { evals } from "./evalRuns.svelte";

  const stack = untrack(() =>
    createPaneStack({
      initial: [[makePane({ kind: "evalSuites" })], [makePane({ kind: "evalRuns" })], [makePane({ kind: "evalScores" })]],
      fixed: true
    })
  );
  untrack(() => stack.enterSession("evals-prototype"));

  function describe(pane: Pane): PaneDescription {
    if (pane.kind === "evalScores" && evals.current) return { title: `${evals.suiteName(evals.current.suite)}, turn ${evals.current.turn}` };
    if (pane.kind === "evalRuns") return { title: PANE_META.evalRuns.kindLabel, controls: runsControls };
    return { title: PANE_META[pane.kind].kindLabel };
  }

</script>

<main class="proto-desk">
  <header class="surface-head top">
    <span class="head-button" aria-hidden="true"><PanelLeft size={13} /></span>
    <span class="kicker crumb"><FlaskConical size={12} aria-hidden="true" /> Evals</span>
  </header>
  <PaneRail {stack} {describe} {paneContent} />
  <!-- Mounted with the desk, so it is already listening when a run starts or ends, whichever
       panes are open. -->
  <p class="visually-hidden" role="status">{evals.announcement}</p>
</main>

{#snippet paneContent(pane: Pane)}
  {#if pane.kind === "evalSuites"}
    <SuitesPane />
  {:else if pane.kind === "evalRuns"}
    <RunsPane above={evals.draft.open ? form : undefined} />
  {:else if pane.kind === "evalScores"}
    <ScoresPane />
  {/if}
{/snippet}

{#snippet form()}<NewRunForm />{/snippet}

<!-- Eval runs' own header action, a head-button like the Agent Bay's search and density. -->
{#snippet runsControls()}
  <button
    type="button"
    class="head-button"
    class:on={evals.draft.open}
    aria-label="New eval run"
    aria-expanded={evals.draft.open}
    data-tip="New eval run"
    data-tip-below
    data-tip-align="end"
    onclick={() => (evals.draft.open ? (evals.draft = { open: false, suite: "" }) : evals.newRun())}
  ><Plus size={13} aria-hidden="true" /></button>
{/snippet}

<style>
  .proto-desk {
    display: grid;
    grid-template-rows: auto minmax(0, 1fr);
    height: 100vh;
    background: var(--surface-0);
    color: var(--text-1);
  }

  .top {
    gap: var(--gap-lg);
  }

  .crumb {
    display: inline-flex;
    align-items: center;
    gap: var(--gap-xs);
    color: var(--text-1);
  }

</style>
