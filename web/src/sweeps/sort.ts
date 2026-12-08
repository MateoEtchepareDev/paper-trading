/* The order of a sweep table: by rank, metric, total return or a parameter. Rows without a value
   come last whichever way the sort goes. Pure, so it is tested without the page. */
import type { SweepRowView } from "../api/sweeps";

export type SortKey = "rank" | "score" | "total_return" | `param:${string}`;
export type SortDirection = "ascending" | "descending";

export interface SortState {
  key: SortKey;
  direction: SortDirection;
}

function paramOf(row: SweepRowView, name: string): unknown {
  return row.params[name];
}

function valueOf(row: SweepRowView, key: SortKey): number | string | null {
  if (key === "rank") return row.rank;
  if (key === "score") return row.score;
  if (key === "total_return") return row.total_return_pct;
  const name = key.slice("param:".length);
  const value = paramOf(row, name);
  if (typeof value === "number") return value;
  if (value === null || value === undefined) return null;
  return String(value);
}

function compareValues(a: number | string, b: number | string): number {
  if (typeof a === "number" && typeof b === "number") return a - b;
  return String(a).localeCompare(String(b));
}

/* A new array in the chosen order. Rows without a value come last whichever way the sort goes. */
export function sortRows(rows: readonly SweepRowView[], sort: SortState): SweepRowView[] {
  const sign = sort.direction === "ascending" ? 1 : -1;
  return [...rows].sort((left, right) => {
    const a = valueOf(left, sort.key);
    const b = valueOf(right, sort.key);
    if (a === null && b === null) return 0;
    if (a === null) return 1;
    if (b === null) return -1;
    return sign * compareValues(a, b);
  });
}
