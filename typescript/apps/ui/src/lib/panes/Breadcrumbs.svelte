<script lang="ts" module>
  /** Where the console is: the overview, the agents and their sessions, or the evals and their runs. */
  export type Place = "home" | "agents" | "evals";

  export const PLACES: { place: Exclude<Place, "home">; label: string }[] = [
    { place: "agents", label: "agents" },
    { place: "evals", label: "evals" }
  ];

  /** A place's own parts, such as evals' eval runs and experiments, each a crumb after the place. */
  export interface Sections<Id extends string = string> {
    /** The section on screen, or null on the place's own landing, which offers every section. */
    current: Id | null;
    options: { id: Id; label: string }[];
    /** What the section menu's tip says it switches between. */
    tip: string;
    onSection: (id: Id) => void;
  }
</script>

<script lang="ts" generics="Id extends string">
  import { ChevronDown } from "@lucide/svelte";
  import Copyable from "$lib/components/primitives/Copyable.svelte";
  import { placeMenu } from "$lib/components/primitives/placeMenu";

  /**
   * The top bar's trail: Temporal Agent Kit, then the place, then the place's section when it has
   * them, then what is open there by its ID. The root leads home; the place and the section are
   * menus that switch to their siblings. On Home both places are offered as links, and on a
   * place's landing so are its sections.
   */
  interface Props {
    place: Place;
    /** The place's sections, such as evals' eval runs and experiments; absent when it has none. */
    sections?: Sections<Id> | null;
    /** The open session's, eval run's or experiment's ID, or null when none is open. */
    openId?: string | null;
    onPlace: (place: Place) => void;
  }

  let { place, sections = null, openId = null, onPlace }: Props = $props();

  const uid = $props.id();
  const menuId = `${uid}-places`;
  const sectionMenuId = `${uid}-sections`;
  let menu = $state<HTMLElement | null>(null);
  let sectionMenu = $state<HTMLElement | null>(null);
  const current = $derived(PLACES.find((item) => item.place === place));
  const section = $derived(sections?.options.find((item) => item.id === sections.current));

  function go(next: Place): void {
    menu?.hidePopover();
    onPlace(next);
  }

  function goSection(next: Id): void {
    sectionMenu?.hidePopover();
    sections?.onSection(next);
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
      aria-current={openId || section ? undefined : "page"}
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
    {#if sections && section}
      <span class="crumb-sep" aria-hidden="true">/</span>
      <button
        type="button"
        class="crumb crumb-place crumb-section"
        aria-current={openId ? undefined : "page"}
        aria-haspopup="menu"
        popovertarget={sectionMenuId}
        data-tip={sections.tip}
        data-tip-below
      >
        {section.label}<ChevronDown size={11} aria-hidden="true" />
      </button>
      <div bind:this={sectionMenu} id={sectionMenuId} class="table-menu crumb-menu" popover="auto" role="menu" ontoggle={(event) => placeMenu(event, (event.currentTarget as HTMLElement).previousElementSibling as HTMLElement)}>
        {#each sections.options as item (item.id)}
          <button type="button" role="menuitemradio" aria-checked={item.id === sections.current} onclick={() => goSection(item.id)}>{item.label}</button>
        {/each}
      </div>
    {:else if sections}
      <span class="crumb-sep" aria-hidden="true">/</span>
      {#each sections.options as item, i (item.id)}
        {#if i > 0}<span class="crumb-sep" aria-hidden="true">·</span>{/if}
        <button type="button" class="crumb crumb-section" onclick={() => sections.onSection(item.id)}>{item.label}</button>
      {/each}
    {/if}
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
