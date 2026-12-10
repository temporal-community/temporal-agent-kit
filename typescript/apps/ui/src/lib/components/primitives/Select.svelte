<script lang="ts" module>
  /** `group` files an option under a heading in the list; options in one group sit together. */
  export type SelectOption = string | { value: string; label: string; group?: string };

  /* Typed letters within this long of each other search as one word. */
  const TYPEAHEAD_MS = 500;
</script>

<script lang="ts">
  import { Check, ChevronDown } from "@lucide/svelte";
  import type { Snippet } from "svelte";
  import type { HTMLButtonAttributes } from "svelte/elements";

  /**
   * The one dropdown in the app: a button that opens its options as a `.table-menu` popover, the
   * list the row and column menus draw, so it looks the same in every browser. It follows the
   * select-only combobox pattern: focus stays on the button, the arrows, Home, End and typed
   * letters move through the options, Enter, Space or Tab pick one, and Escape shuts the list.
   * The box is a `.field` drawn the way the composer's handler picker is (`.field.select` in
   * app.css): the chip's mono label register and its 12px chevron.
   */
  interface Props extends Omit<HTMLButtonAttributes, "value" | "class" | "children" | "onchange" | "type"> {
    value?: string;
    options: readonly SelectOption[];
    /** Shown while the value matches no option. Without it an unanswered select would draw a
        choice the value does not hold, so it shows nothing instead. */
    placeholder?: string;
    /** A word or icon ahead of the value, inside the box; the box becomes the select's label. */
    lead?: Snippet;
    class?: string;
    /** After a pick changes the value, with the value picked. */
    onchange?: (value: string) => void;
  }

  let { value = $bindable(""), options, placeholder, lead, class: extraClass, onchange, disabled, id, ...rest }: Props = $props();

  const uid = $props.id();
  const listId = `${uid}-list`;
  const optionId = (index: number) => `${uid}-option-${index}`;

  const items = $derived(
    options.map((option, index) => ({ ...(typeof option === "string" ? { value: option, label: option } : option), index }))
  );
  /* Runs of options under one heading, in their order; ungrouped options form runs without one. */
  const runs = $derived(
    items.reduce<{ group?: string; items: typeof items }[]>((all, item) => {
      const last = all[all.length - 1];
      if (last && last.group === item.group) last.items.push(item);
      else all.push({ group: item.group, items: [item] });
      return all;
    }, [])
  );
  const chosen = $derived(items.findIndex((item) => item.value === value));
  const shown = $derived(chosen >= 0 ? items[chosen].label : (placeholder ?? ""));

  let button = $state<HTMLButtonElement | null>(null);
  let list = $state<HTMLElement | null>(null);
  let open = $state(false);
  /* The option the keys are on while the list is open. */
  let active = $state(-1);
  let typed = "";
  let typedAt = 0;

  function show(at: number): void {
    if (disabled || !list || items.length === 0) return;
    active = Math.max(0, Math.min(at, items.length - 1));
    if (!open) list.showPopover();
  }

  function hide(): void {
    if (open) list?.hidePopover();
  }

  function pick(index: number): void {
    const item = items[index];
    hide();
    button?.focus();
    if (!item || item.value === value) return;
    value = item.value;
    onchange?.(item.value);
  }

  /* Under the box, as wide as it at least, kept inside the viewport: above it when there is no
     room below. */
  function place(event: ToggleEvent): void {
    open = event.newState === "open";
    if (!open || !button || !list) return;
    const box = button.getBoundingClientRect();
    list.style.minWidth = `${box.width}px`;
    list.style.left = `${Math.max(8, Math.min(box.left, innerWidth - list.offsetWidth - 8))}px`;
    const below = box.bottom + 4;
    list.style.top = `${below + list.offsetHeight + 8 > innerHeight ? Math.max(8, box.top - 4 - list.offsetHeight) : below}px`;
    reveal();
  }

  /* The active option in view, by scrolling the list alone: scrollIntoView would scroll every
     scrollable ancestor too, the pane rail among them (followScroll.ts). The list is fixed, so
     it is its options' offset parent. */
  function reveal(): void {
    const option = active >= 0 ? list?.querySelector<HTMLElement>(`#${CSS.escape(optionId(active))}`) : null;
    if (!list || !option) return;
    if (option.offsetTop < list.scrollTop) list.scrollTop = option.offsetTop;
    else if (option.offsetTop + option.offsetHeight > list.scrollTop + list.clientHeight) {
      list.scrollTop = option.offsetTop + option.offsetHeight - list.clientHeight;
    }
  }

  /* The next option, after the active one, whose label starts with what was typed. */
  function typeahead(key: string): number {
    const now = Date.now();
    typed = now - typedAt < TYPEAHEAD_MS ? typed + key.toLowerCase() : key.toLowerCase();
    typedAt = now;
    const from = typed.length === 1 ? active + 1 : Math.max(active, 0);
    for (let step = 0; step < items.length; step++) {
      const index = (from + step) % items.length;
      if (items[index].label.toLowerCase().startsWith(typed)) return index;
    }
    return -1;
  }

  function onkeydown(event: KeyboardEvent): void {
    if (disabled || items.length === 0) return;
    const start = chosen >= 0 ? chosen : 0;
    const page = 10;
    let next: number | null = null;
    switch (event.key) {
      case "ArrowDown":
        next = open ? (event.altKey ? active : active + 1) : start;
        break;
      case "ArrowUp":
        if (open && event.altKey) {
          pick(active);
          event.preventDefault();
          return;
        }
        next = open ? active - 1 : start;
        break;
      case "Home":
        next = 0;
        break;
      case "End":
        next = items.length - 1;
        break;
      case "PageDown":
        next = open ? active + page : null;
        break;
      case "PageUp":
        next = open ? active - page : null;
        break;
      case " ":
        /* A space inside a typed word searches on, as it does in a native select. */
        if (open && Date.now() - typedAt < TYPEAHEAD_MS) {
          event.preventDefault();
          const found = typeahead(" ");
          if (found >= 0) show(found);
          reveal();
          return;
        }
      // falls through
      case "Enter":
        if (open) pick(active);
        else show(start);
        event.preventDefault();
        return;
      case "Escape":
        if (!open) return;
        hide();
        event.preventDefault();
        event.stopPropagation();
        return;
      case "Tab":
        if (open) pick(active);
        return;
      default:
        if (event.key.length === 1 && !event.ctrlKey && !event.metaKey && !event.altKey) {
          const found = typeahead(event.key);
          if (found >= 0) next = found;
          else if (!open) next = start;
        }
    }
    if (next == null) return;
    event.preventDefault();
    show(next);
    reveal();
  }
</script>

<svelte:element this={lead ? "label" : "span"} class={["field", "select", extraClass]}>
  {#if lead}<span class="select-lead">{@render lead()}</span>{/if}
  <button
    {...rest}
    bind:this={button}
    {id}
    type="button"
    class="select-button"
    role="combobox"
    aria-haspopup="listbox"
    aria-expanded={open}
    aria-controls={listId}
    aria-activedescendant={open && active >= 0 ? optionId(active) : undefined}
    data-empty={chosen < 0 || undefined}
    {disabled}
    popovertarget={listId}
    onclick={() => {
      if (!open) active = chosen >= 0 ? chosen : 0;
    }}
    {onkeydown}
  >
    <span class="select-value">{shown}</span>
  </button>
  <ChevronDown class="select-chevron" size={12} aria-hidden="true" />
  <div bind:this={list} id={listId} class="table-menu select-menu" popover="auto" role="listbox" tabindex="-1" ontoggle={place}>
    <!-- By position: a schema enum may repeat a value, and a keyed each throws on duplicates. -->
    {#each runs as run, r (r)}
      {#if run.group}
        <div class="menu-group" role="group" aria-labelledby={`${uid}-group-${r}`}>
          <span class="kicker menu-heading" id={`${uid}-group-${r}`}>{run.group}</span>
          {#each run.items as item (item.index)}{@render option(item)}{/each}
        </div>
      {:else}
        {#each run.items as item (item.index)}{@render option(item)}{/each}
      {/if}
    {/each}
  </div>
</svelte:element>

{#snippet option(item: { value: string; label: string; index: number })}
  <!-- Picked with the pointer without taking focus from the button, which keeps the keys. -->
  <!-- svelte-ignore a11y_click_events_have_key_events -->
  <div
    id={optionId(item.index)}
    class={["select-option", item.index === active && "active"]}
    role="option"
    tabindex="-1"
    aria-selected={item.index === chosen}
    onpointerdown={(event) => event.preventDefault()}
    onpointermove={() => (active = item.index)}
    onclick={() => pick(item.index)}
  >
    <span class="select-option-label">{item.label}</span>
    {#if item.index === chosen}<Check class="select-check" size={12} aria-hidden="true" />{/if}
  </div>
{/snippet}
