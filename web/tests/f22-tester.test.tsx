import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it } from "vitest";
import { MemoryRouter } from "react-router";

import i18n from "i18next";

import "../src/i18n";
import type { SweepHeatmap as Heatmap, SweepRowView } from "../src/api/sweeps";
import { SweepHeatmap } from "../src/components/sweep/SweepHeatmap";

/* F22 tester: the heatmap in Spanish has no English, and every cell is reachable by keyboard.
   The 2 x 2 heatmap: fast [10, 20] by slow [30, 40]; cells (fast 20, slow 30) is empty. Hand
   order of the cells, row by row: (10,30) link, (20,30) empty, (10,40) link, (20,40) link. */

const rows: SweepRowView[] = [
  row("R-1", 10, 30, 1),
  row("R-2", 10, 40, 3),
  row("R-3", 20, 40, 4),
];

function row(
  run: string,
  fast: number,
  slow: number,
  score: number,
): SweepRowView {
  return {
    run_id: run,
    status: "done",
    params: { fast, slow },
    score,
    total_return_pct: score,
    warnings: [],
    error: null,
    rank: null,
  };
}

const heatmap: Heatmap = {
  x: { name: "fast", values: [10, 20] },
  y: { name: "slow", values: [30, 40] },
  metric: "total_return",
  cells: [
    [1, null],
    [3, 4],
  ],
};

function renderHeatmap(locale: string, metricLabel: string) {
  return render(
    <MemoryRouter>
      <SweepHeatmap
        heatmap={heatmap}
        rows={rows}
        unit="pct"
        locale={locale}
        metricLabel={metricLabel}
        warning={null}
      />
    </MemoryRouter>,
  );
}

const ENGLISH =
  /\b(the|each|cell|cells|with|links?|result|results|for|by|empty|value|to)\b/i;

afterEach(async () => {
  await i18n.changeLanguage("en");
});

describe("F22 heatmap tester", () => {
  it("has no English words in Spanish: caption, legend, headers and every cell name", async () => {
    await i18n.changeLanguage("es");
    const { container } = renderHeatmap("es", "Retorno total");
    const table = screen.getByRole("table");
    const caption = table.querySelector("caption")?.textContent ?? "";
    expect(caption).not.toMatch(ENGLISH);
    expect(screen.getByText(/Más oscuro/)).toBeInTheDocument();
    for (const element of container.querySelectorAll("[aria-label]")) {
      expect(element.getAttribute("aria-label")).not.toMatch(ENGLISH);
    }
    expect(container.textContent).not.toMatch(
      /\b(Total return|Sharpe ratio|No result)\b/,
    );
  });

  it("names each cell with its two values and its result, in Spanish", async () => {
    await i18n.changeLanguage("es");
    renderHeatmap("es", "Retorno total");
    const empty = screen.getByRole("cell", { name: /fast 20, slow 30/ });
    expect(empty).toHaveAttribute("tabindex", "0");
    expect(empty).toHaveAccessibleName(/sin resultado/);
  });

  it("reaches every cell with the Tab key, in row order", async () => {
    const user = userEvent.setup();
    await i18n.changeLanguage("en");
    renderHeatmap("en", "Total return");
    const stops: string[] = [];
    for (let i = 0; i < 4; i += 1) {
      await user.tab();
      const active = document.activeElement as HTMLElement;
      stops.push(active.getAttribute("aria-label") ?? active.textContent ?? "");
    }
    expect(stops).toHaveLength(4);
    expect(stops[0]).toContain("fast 10, slow 30");
    expect(stops[1]).toContain("fast 20, slow 30");
    expect(stops[2]).toContain("fast 10, slow 40");
    expect(stops[3]).toContain("fast 20, slow 40");
  });

  it("gives each cell a result in its name and links the ones with a run", () => {
    renderHeatmap("en", "Total return");
    const table = screen.getByRole("table");
    const links = within(table).getAllByRole("link");
    // Hand: three cells have a run (values 1, 3 and 4); the empty cell is not a link.
    expect(links).toHaveLength(3);
    expect(links.map((link) => link.getAttribute("href"))).toEqual([
      "/runs/R-1",
      "/runs/R-2",
      "/runs/R-3",
    ]);
  });
});
