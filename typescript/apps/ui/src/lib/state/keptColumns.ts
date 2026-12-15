import { createAtom, type Atom } from "@tanstack/svelte-store";
import type { ColumnSizingState } from "@tanstack/svelte-table";

/**
 * A DataTable's column order and sizes, kept in localStorage under `key` so a reload keeps the
 * reader's arrangement. Anything unreadable in storage is dropped rather than trusted: an order
 * keeps only its strings, sizes only their finite numbers.
 */
export function keptColumns(key: string): { order: Atom<string[]>; sizing: Atom<ColumnSizingState> } {
  const kept = read(key);
  const order = createAtom<string[]>(kept.order);
  const sizing = createAtom<ColumnSizingState>(kept.sizes);
  if (typeof localStorage !== "undefined") {
    const keep = () => localStorage.setItem(key, JSON.stringify({ order: order.get(), sizes: sizing.get() }));
    order.subscribe(keep);
    sizing.subscribe(keep);
  }
  return { order, sizing };
}

function read(key: string): { order: string[]; sizes: ColumnSizingState } {
  try {
    const kept = JSON.parse((typeof localStorage === "undefined" ? null : localStorage.getItem(key)) ?? "null") as { order?: unknown; sizes?: unknown } | null;
    const order = Array.isArray(kept?.order) ? kept.order.filter((item): item is string => typeof item === "string") : [];
    const sizes = Object.fromEntries(
      Object.entries(kept?.sizes && typeof kept.sizes === "object" ? kept.sizes : {}).filter((entry): entry is [string, number] => Number.isFinite(entry[1]))
    );
    return { order, sizes };
  } catch {
    return { order: [], sizes: {} };
  }
}
