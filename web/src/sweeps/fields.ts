/* The sweep form: the swept parameters and their values, the client-side checks, the grid as the
   API takes it, and the backend's field errors mapped to the inputs they name. A location is the
   API's own name for an input: `symbol`, `start`, `grid.fast` (a range or the whole list) or
   `grid.fast[2]` (one value of a list). The client uses the same names, so one lookup serves both. */
import type { TFunction } from "i18next";

import { ApiError } from "../api/client";

export const MAX_COMBINATIONS = 200;
export const MIN_COMBINATIONS = 2;

export type ParamKind = "number" | "bool" | "text";
export type GridMode = "list" | "range";

export interface ParamRow {
  name: string;
  kind: ParamKind;
  defaultValue: unknown;
  enabled: boolean;
  mode: GridMode;
  values: string[];
  from: string;
  to: string;
  step: string;
}

export interface SweepFormValues {
  symbol: string;
  timeframe: string;
  start: string;
  end: string;
  initialQuote: string;
  rows: ParamRow[];
}

export interface Issue {
  location: string;
  code: string;
}

/* The kind of a declared parameter from its default. A JSON number does not say whether it was
   written as a float, so every number is a number here; the API checks int or float. */
export function kindOf(value: unknown): ParamKind | null {
  if (typeof value === "boolean") return "bool";
  if (typeof value === "number") return "number";
  if (typeof value === "string") return "text";
  return null;
}

/* One row per declared parameter of a type the sweep can vary (a number, text or a boolean). The
   first values are the default, so a new row starts with one value to edit. */
export function rowsFor(declared: Record<string, unknown>, prefill: Record<string, unknown> = {}): ParamRow[] {
  const rows: ParamRow[] = [];
  for (const [name, defaultValue] of Object.entries(declared)) {
    const kind = kindOf(defaultValue);
    if (kind === null) continue;
    const seed = String(prefill[name] ?? defaultValue);
    rows.push({ name, kind, defaultValue, enabled: false, mode: "list", values: [seed], from: "", to: "", step: "" });
  }
  return rows;
}

const ROUND = 1e9;

/* The values of a {from, to, step} range, both ends included (as the API expands them). Null when
   the range is not valid; the checks report why. */
export function rangeValues(row: ParamRow): number[] | null {
  const from = Number(row.from);
  const to = Number(row.to);
  const step = Number(row.step);
  if (row.from.trim() === "" || row.to.trim() === "" || row.step.trim() === "") return null;
  if (![from, to, step].every(Number.isFinite) || step <= 0 || to < from) return null;
  const count = Math.floor((to - from) / step + 1e-9) + 1;
  const values: number[] = [];
  for (let i = 0; i < count; i += 1) {
    const value = Math.round((from + i * step) * ROUND) / ROUND;
    values.push(value);
  }
  return values;
}

function parsed(row: ParamRow, text: string): unknown {
  if (row.kind === "bool") return text === "true";
  if (row.kind === "text") return text;
  return Number(text);
}

function valueIssue(row: ParamRow, text: string): string | null {
  if (text.trim() === "") return "required";
  if (row.kind === "bool") return text === "true" || text === "false" ? null : "invalid_value";
  if (row.kind === "text") return null;
  return Number.isFinite(Number(text)) ? null : "invalid_value";
}

function rangeIssue(row: ParamRow): string | null {
  if (row.kind !== "number") return "invalid_range";
  if (row.from.trim() === "" || row.to.trim() === "" || row.step.trim() === "") return "required";
  return rangeValues(row) === null ? "invalid_range" : null;
}

/* How many values a row gives, or null when the row is not valid. */
export function rowCount(row: ParamRow): number | null {
  if (row.mode === "range") return rangeValues(row)?.length ?? null;
  if (row.values.some((text) => valueIssue(row, text) !== null)) return null;
  return row.values.length;
}

/* The number of combinations of the enabled rows, or null while a row is not valid. */
export function combinationCount(rows: readonly ParamRow[]): number | null {
  const enabled = rows.filter((row) => row.enabled);
  if (enabled.length === 0) return null;
  let total = 1;
  for (const row of enabled) {
    const count = rowCount(row);
    if (count === null) return null;
    total *= count;
  }
  return total;
}

function rowIssues(row: ParamRow): Issue[] {
  const location = `grid.${row.name}`;
  if (row.mode === "range") {
    const code = rangeIssue(row);
    return code === null ? [] : [{ location, code }];
  }
  if (row.values.length === 0) return [{ location, code: "no_values" }];
  const issues: Issue[] = [];
  row.values.forEach((text, index) => {
    const code = valueIssue(row, text);
    if (code !== null) issues.push({ location: `${location}[${index}]`, code });
  });
  return issues;
}

/* The client-side checks, with the locations the API would give. An empty list means the form can
   be sent; the API still checks everything, so its errors are shown too. */
export function checkForm(values: SweepFormValues): Issue[] {
  const issues: Issue[] = [];
  if (values.symbol.trim() === "") issues.push({ location: "symbol", code: "required" });
  const start = Date.parse(`${values.start}T00:00:00Z`);
  const end = Date.parse(`${values.end}T00:00:00Z`);
  if (Number.isNaN(start)) issues.push({ location: "start", code: "bad_date" });
  if (Number.isNaN(end)) issues.push({ location: "end", code: "bad_date" });
  if (!Number.isNaN(start) && !Number.isNaN(end) && start >= end) {
    issues.push({ location: "start", code: "dates_reversed" });
  }
  const quote = Number(values.initialQuote);
  if (!Number.isFinite(quote) || quote <= 0) issues.push({ location: "initial_quote", code: "invalid_value" });
  const enabled = values.rows.filter((row) => row.enabled);
  if (enabled.length === 0) issues.push({ location: "grid", code: "no_grid" });
  for (const row of enabled) issues.push(...rowIssues(row));
  if (issues.length === 0) {
    const total = combinationCount(values.rows) ?? 0;
    if (total > MAX_COMBINATIONS) issues.push({ location: "grid", code: "too_many_combinations" });
    if (total < MIN_COMBINATIONS) issues.push({ location: "grid", code: "too_few_combinations" });
  }
  return issues;
}

/* The grid as the API takes it: a list of typed values, or {from, to, step} as numbers. Only the
   enabled rows are sent. */
export function gridBody(rows: readonly ParamRow[]): Record<string, unknown> {
  const grid: Record<string, unknown> = {};
  for (const row of rows) {
    if (!row.enabled) continue;
    grid[row.name] =
      row.mode === "range"
        ? { from: Number(row.from), to: Number(row.to), step: Number(row.step) }
        : row.values.map((text) => parsed(row, text));
  }
  return grid;
}

/* UTC midnight of a yyyy-mm-dd date, in epoch milliseconds (the run pages use the same day). */
export function dayMs(date: string): number {
  return Date.parse(`${date}T00:00:00Z`);
}

/* A field error by its location: the issue's code. The first code for a location wins. */
export function issuesByLocation(issues: readonly Issue[]): Record<string, string> {
  const out: Record<string, string> = {};
  for (const issue of issues) {
    out[issue.location] ??= issue.code;
  }
  return out;
}

/* The backend's error as the location and code it names, when it names one that the form shows. */
export function issueOf(error: unknown): Issue | null {
  if (!(error instanceof ApiError)) return null;
  const location = error.details.location;
  return location === undefined ? null : { location, code: error.code };
}

export function errorText(code: string, t: TFunction): string {
  return String(t([`sweeps.err.${code}`, "sweeps.err.invalid"]));
}
