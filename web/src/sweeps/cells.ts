/* The run behind a heatmap cell: the table row with the same two parameter values and the cell's
   result. Pure, so it is tested without the page. */
import type { SweepRowView } from "../api/sweeps";

export function runAt(
  rows: readonly SweepRowView[],
  x: string,
  xValue: unknown,
  y: string | null,
  yValue: unknown,
  value: number,
): string | null {
  const match = rows.find(
    (row) =>
      String(row.params[x]) === String(xValue) &&
      (y === null || String(row.params[y]) === String(yValue)) &&
      row.score === value,
  );
  return match?.run_id ?? null;
}
