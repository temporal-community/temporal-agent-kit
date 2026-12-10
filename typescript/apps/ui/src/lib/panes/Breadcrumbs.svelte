<script lang="ts" module>
  /** Where the console is: the overview, the agents and their sessions, or the evals and their runs. */
  export type Place = "home" | "agents" | "evals";

  export const PLACES: { place: Exclude<Place, "home">; label: string }[] = [
    { place: "agents", label: "agents" },
    { place: "evals", label: "evals" }
  ];
</script>

<script lang="ts">
  import { ChevronDown } from "@lucide/svelte";
  import Copyable from "$lib/components/primitives/Copyable.svelte";
  import { placeMenu } from "$lib/components/primitives/placeMenu";

  /**
   * The top bar's trail: Temporal Agent Kit, then the place, then what is open there by its ID.
   * The root leads home; the place is a menu that switches to the other one, and on Home both
   * places are offered as links.
   */
  interface Props {
    place: Place;
    /** The open session's or eval run's ID, or null when none is open. */
    openId?: string | null;
    onPlace: (place: Place) => void;
  }

  let { place, openId = null, onPlace }: Props = $props();

  const uid = $props.id();
  const menuId = `${uid}-places`;
  let menu = $state<HTMLElement | null>(null);
  const current = $derived(PLACES.find((item) => item.place === place));

  function go(next: Place): void {
    menu?.hidePopover();
    onPlace(next);
  }
</script>

<nav class="crumbs" aria-label="Breadcrumbs">
  <button type="button" class="crumb crumb-root" aria-current={place === "home" ? "page" : undefined} onclick={() => go("home")}>
    Temporal Agent Kit
  </button>
  {#if current}
    <span class="crumb-sep" aria-hidden="true">/</span>
    <button
      type="button"
      class="crumb crumb-place"
      aria-current={openId ? undefined : "page"}
      aria-haspopup="menu"
      popovertarget={menuId}
      data-tip="Switch between agents and evals"
      data-tip-below
    >
      {current.label}<ChevronDown size={11} aria-hidden="true" />
    </button>
    <div bind:this={menu} id={menuId} class="table-menu crumb-menu" popover="auto" role="menu" ontoggle={(event) => placeMenu(event, (event.currentTarget as HTMLElement).previousElementSibling as HTMLElement)}>
      {#each PLACES as item (item.place)}
        <button type="button" role="menuitemradio" aria-checked={item.place === place} onclick={() => go(item.place)}>{item.label}</button>
      {/each}
    </div>
    {#if openId}
      <span class="crumb-sep" aria-hidden="true">/</span>
      <Copyable value={openId} label="Copy ID">
        <span class="crumb crumb-id mono" aria-current="page" title={openId}>{openId}</span>
      </Copyable>
    {/if}
  {:else}
    <span class="crumb-sep" aria-hidden="true">/</span>
    {#each PLACES as item, i (item.place)}
      {#if i > 0}<span class="crumb-sep" aria-hidden="true">·</span>{/if}
      <button type="button" class="crumb crumb-place" onclick={() => go(item.place)}>{item.label}</button>
    {/each}
  {/if}
</nav>

<style>
  .crumbs {
    min-width: 0;
    display: flex;
    align-items: center;
    gap: var(--gap-xs);
    font-family: var(--font-mono);
    font-size: var(--label-size);
    font-weight: var(--label-weight);
    letter-spacing: var(--label-tracking);
    text-transform: uppercase;
    white-space: nowrap;
  }

  .crumb {
    display: inline-flex;
    align-items: center;
    gap: 2px;
    height: var(--icon-target);
    padding: 0 var(--gap-xs);
    border: 0;
    background: transparent;
    color: var(--text-3);
    font: inherit;
    letter-spacing: inherit;
    text-transform: inherit;
    cursor: pointer;
  }

  .crumb[aria-current="page"] {
    color: var(--text-1);
  }

  .crumb-root {
    flex: none;
  }

  /* An ID is the trail's long end: it gives up its width first, cut at its end. */
  .crumb-id {
    display: block;
    min-width: 0;
    max-width: 28ch;
    overflow: hidden;
    text-overflow: ellipsis;
    line-height: var(--icon-target);
    text-transform: none;
    cursor: text;
  }

  /* The menu's places in the trail's own label type, so a place reads the same in both. */
  .crumb-menu > button {
    font-family: var(--font-mono);
    font-size: var(--label-size);
    font-weight: var(--label-weight);
    letter-spacing: var(--label-tracking);
    text-transform: uppercase;
  }

  .crumb-sep {
    flex: none;
    color: var(--text-4);
  }

  .crumb:focus-visible {
    outline: 2px solid var(--focus-ring);
    outline-offset: -1px;
  }

  @media (hover: hover) and (pointer: fine) {
    button.crumb:hover {
      color: var(--text-1);
    }
  }
</style>
