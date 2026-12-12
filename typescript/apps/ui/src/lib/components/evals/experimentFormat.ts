/* How the experiment panes write their figures and color their series. */

/** A share as a whole percent, or a dash when there is none. */
export const pct = (v: number | null | undefined): string => (v === null || v === undefined ? "—" : `${Math.round(v * 100)}%`);

/** A difference of two shares in percentage points, signed. */
export const pts = (v: number | null | undefined): string => {
  if (v === null || v === undefined) return "—";
  const r = Math.round(v * 100);
  return `${r >= 0 ? "+" : "−"}${Math.abs(r)} pts`;
};

/** Dollars, with more places for the small per-trial figures. */
export const usd = (v: number | null | undefined, places = 2): string => {
  if (v === null || v === undefined) return "—";
  return `$${v.toLocaleString(undefined, { minimumFractionDigits: places, maximumFractionDigits: places })}`;
};

export const signedUsd = (v: number, places = 3): string => `${v >= 0 ? "+" : "−"}${usd(Math.abs(v), places)}`;

export const tokens = (v: number): string =>
  v >= 1e6 ? `${(v / 1e6).toFixed(2)}M` : v >= 1e3 ? `${(v / 1e3).toFixed(1)}k` : `${Math.round(v)}`;

export const count = (n: number, one: string, many = `${one}s`): string => `${n.toLocaleString()} ${n === 1 ? one : many}`;

/* The console's own hues, one per agent variant in the experiment's order. Lines also differ by
   dash, so two variants never rely on hue alone. */
const VARIANT_HUES = ["--accent", "--model", "--reasoning", "--tool", "--queue", "--retry", "--live"];

export const variantHue = (index: number): string => `var(${VARIANT_HUES[index % VARIANT_HUES.length]})`;
