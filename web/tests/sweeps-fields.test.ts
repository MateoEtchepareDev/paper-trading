import { describe, expect, it } from "vitest";

import "../src/i18n";
import { i18n } from "../src/i18n";
import { ApiError } from "../src/api/client";
import type { SweepRowView } from "../src/api/sweeps";
import {
  checkForm,
  combinationCount,
  errorText,
  gridBody,
  issueOf,
  issuesByLocation,
  kindOf,
  rangeValues,
  rowsFor,
  type ParamRow,
  type SweepFormValues,
} from "../src/sweeps/fields";
import { sortRows } from "../src/sweeps/sort";
import { runAt } from "../src/sweeps/cells";
import { MAX_TINT, scaleFraction, tint } from "../src/sweeps/scale";

const declared = { fast: 10, slow: 30, risk: 95.0, flag: true, label: "x", ignored: [1] };

function form(rows: ParamRow[]): SweepFormValues {
  return { symbol: "BTCUSDT", timeframe: "1h", start: "2026-01-01", end: "2026-02-01", initialQuote: "10000", rows };
}

function row(name: string, patch: Partial<ParamRow>): ParamRow {
  const base = rowsFor({ [name]: 1 })[0]!;
  return { ...base, enabled: true, ...patch };
}

describe("sweep form model", () => {
  it("takes one row per declared parameter of a supported type, with its kind", () => {
    const rows = rowsFor(declared);
    expect(rows.map((r) => [r.name, r.kind])).toEqual([
      ["fast", "number"],
      ["slow", "number"],
      ["risk", "number"],
      ["flag", "bool"],
      ["label", "text"],
    ]);
    expect(kindOf(1.5)).toBe("number");
    expect(kindOf([1])).toBeNull();
  });

  it("expands a range with both ends included and whole numbers for int parameters", () => {
    const fast = row("fast", { mode: "range", from: "10", to: "30", step: "10" });
    expect(rangeValues(fast)).toEqual([10, 20, 30]);
    expect(rangeValues(row("risk", { mode: "range", from: "0.5", to: "1", step: "0.25" }))).toEqual([
      0.5, 0.75, 1,
    ]);
    expect(rangeValues(row("fast", { mode: "range", from: "10", to: "30", step: "0" }))).toBeNull();
    expect(rangeValues(row("fast", { mode: "range", from: "30", to: "10", step: "5" }))).toBeNull();
  });

  it("counts the combinations of the enabled rows and is unknown while a row is invalid", () => {
    const rows = [
      row("fast", { values: ["5", "10", "15"] }),
      row("slow", { mode: "range", from: "20", to: "50", step: "10" }),
      row("flag", { enabled: false, values: ["true"] }),
    ];
    expect(combinationCount(rows)).toBe(12);
    expect(combinationCount([row("fast", { values: ["5", "x"] })])).toBeNull();
    expect(combinationCount([row("fast", { enabled: false })])).toBeNull();
  });

  it("reports the locations the API uses: a list value, a whole row, the base fields", () => {
    const issues = checkForm(
      form([row("fast", { values: ["5", "abc", "15"] }), row("slow", { values: ["20", "30"] })]),
    );
    expect(issuesByLocation(issues)).toEqual({ "grid.fast[1]": "invalid_value" });

    const rangeIssues = checkForm(form([row("slow", { mode: "range", from: "50", to: "20", step: "5" })]));
    expect(issuesByLocation(rangeIssues)).toEqual({ "grid.slow": "invalid_range" });

    const base = checkForm({ ...form([row("fast", { values: ["5", "10"] })]), symbol: " ", start: "2026-02-01", end: "2026-01-01" });
    expect(issuesByLocation(base)).toEqual({ symbol: "required", start: "dates_reversed" });
  });

  it("refuses more than 200 combinations and fewer than two, before anything is sent", () => {
    const big = row("fast", { mode: "range", from: "1", to: "300", step: "1" });
    expect(issuesByLocation(checkForm(form([big])))).toEqual({ grid: "too_many_combinations" });
    const single = row("fast", { values: ["5"] });
    expect(issuesByLocation(checkForm(form([single])))).toEqual({ grid: "too_few_combinations" });
    expect(checkForm(form([row("fast", { values: ["5", "6"] })]))).toEqual([]);
  });

  it("sends typed values and {from, to, step} only for the enabled rows", () => {
    const grid = gridBody([
      row("fast", { values: ["5", "10"] }),
      row("flag", { kind: "bool", values: ["true", "false"] }),
      row("risk", { mode: "range", from: "0.5", to: "1", step: "0.25" }),
      row("label", { enabled: false, values: ["x"] }),
    ]);
    expect(grid).toEqual({
      fast: [5, 10],
      flag: [true, false],
      risk: { from: 0.5, to: 1, step: 0.25 },
    });
  });

  it("maps a backend field error to the location it names, and reads the API's code", () => {
    const error = new ApiError(400, {
      code: "invalid_value",
      message: "grid.fast[2]: fast must be a whole number",
      hint: null,
      details: { location: "grid.fast[2]" },
    });
    expect(issueOf(error)).toEqual({ location: "grid.fast[2]", code: "invalid_value" });
    expect(issueOf(new Error("network"))).toBeNull();
    const es = i18n.getFixedT("es");
    expect(errorText("invalid_value", es)).not.toBe(errorText("invalid_value", i18n.getFixedT("en")));
    expect(errorText("invalid_value", es)).not.toMatch(/parameter/);
    expect(errorText("made_up_code", i18n.getFixedT("en"))).toBe(
      "The sweep was not accepted. Check the highlighted fields.",
    );
  });
});

describe("sorting and cell lookup", () => {
  const rows: SweepRowView[] = [
    { run_id: "R1", status: "done", params: { fast: 10 }, score: 2, total_return_pct: 5, warnings: [], error: null, rank: 1 },
    { run_id: "R2", status: "failed", params: { fast: 20 }, score: null, total_return_pct: null, warnings: [], error: "boom", rank: null },
    { run_id: "R3", status: "done", params: { fast: 5 }, score: -1, total_return_pct: -2, warnings: ["w"], error: null, rank: 2 },
  ];

  it("sorts by a column ascending or descending, with missing results last both ways", () => {
    const asc = sortRows(rows, { key: "total_return", direction: "ascending" }).map((r) => r.run_id);
    const desc = sortRows(rows, { key: "total_return", direction: "descending" }).map((r) => r.run_id);
    expect(asc).toEqual(["R3", "R1", "R2"]);
    expect(desc).toEqual(["R1", "R3", "R2"]);
    expect(sortRows(rows, { key: "param:fast", direction: "ascending" }).map((r) => r.run_id)).toEqual(["R3", "R1", "R2"]);
  });

  it("finds the run of a cell by its two values and its result", () => {
    expect(runAt(rows, "fast", 10, null, null, 2)).toBe("R1");
    expect(runAt(rows, "fast", 10, null, null, 3)).toBeNull();
  });
});

describe("colour scale", () => {
  it("maps the lowest value to no tint and the highest to the full tint", () => {
    expect(scaleFraction(1, 1, 3)).toBe(0);
    expect(scaleFraction(3, 1, 3)).toBe(1);
    expect(scaleFraction(2, 2, 2)).toBe(0.5);
    expect(tint(0)).toBe("color-mix(in srgb, var(--accent) 0%, var(--panel))");
    expect(tint(1)).toBe(`color-mix(in srgb, var(--accent) ${MAX_TINT}%, var(--panel))`);
  });
});
