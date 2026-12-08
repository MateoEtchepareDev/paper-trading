/* The start form's fields, and the field each start error names. The backend names its location in
   the API's own words: "symbol" and "strategy" for the singular forms, the limit keys, and the rest
   as the form names them. A location with no field shows as the form's notice instead. */
export const START_FIELDS = [
  "symbols",
  "quote",
  "timeframe",
  "driver",
  "instructions",
  "max_position_pct",
  "max_order_pct",
  "orders_per_hour",
  "daily_loss_pct",
  "total_loss_pct",
  "strategies",
  "min_run_hours",
  "max_starts_per_day",
  "max_children",
] as const;

export type StartField = (typeof START_FIELDS)[number];

const ALIASES: Readonly<Record<string, StartField>> = { symbol: "symbols", strategy: "strategies" };

export function startField(location: string | undefined): StartField | null {
  if (location === undefined) return null;
  if (location in ALIASES) return ALIASES[location] ?? null;
  return (START_FIELDS as readonly string[]).includes(location) ? (location as StartField) : null;
}
