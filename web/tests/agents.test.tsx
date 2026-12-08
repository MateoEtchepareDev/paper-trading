import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { actionKey, decisionAtBar, decisionBar, markStyle } from "../src/agents/markers";
import { headroomRows } from "../src/agents/headroom";
import { startField } from "../src/agents/fields";
import type { AgentDecision, AgentRow } from "../src/api/agents";
import "../src/i18n";
import { ClampedText, CLAMP_CHARS } from "../src/components/agents/ClampedText";
import { Timeline } from "../src/components/agents/Timeline";
import { TextDialog } from "../src/components/agents/TextDialog";

describe("agent marks", () => {
  it("gives every action its own shape and tone", () => {
    expect(markStyle("buy")).toEqual({ shape: "arrowUp", position: "belowBar", tone: "up" });
    expect(markStyle("sell").shape).toBe("arrowDown");
    expect(markStyle("hold").shape).toBe("circle");
    expect(markStyle("start").shape).toBe("square");
    expect(markStyle("no_decision").tone).toBe("dim");
    expect(markStyle("unknown-action").shape).toBe("circle");
  });

  it("names unknown actions with the other key", () => {
    expect(actionKey("buy")).toBe("agents.actions.buy");
    expect(actionKey("made_up")).toBe("agents.actions.unknown");
  });
});

const agent = {
  kind: "trade",
  supervisor: null,
  orders_left: 4,
  loss_left: "12.5",
  position_used_pct: "20",
  limits: {
    orders_per_hour: "6",
    max_open_orders: "5",
    max_position_pct: "60",
    daily_loss_pct: "5",
    max_order_pct: "30",
    price_band_pct: "5",
    total_loss_pct: "20",
    min_gap_s: "60",
  },
} as unknown as AgentRow;

describe("limits headroom", () => {
  it("shows used, left and allowed as decimal strings", () => {
    const rows = headroomRows(agent, 2, 0);
    const byKey = Object.fromEntries(rows.map((row) => [row.key, row]));
    expect(byKey.orders_per_hour).toMatchObject({ used: "2", left: "4", allowed: "6" });
    expect(byKey.max_open_orders).toMatchObject({ used: "2", left: "3", allowed: "5" });
    expect(byKey.max_position_pct).toMatchObject({ used: "20", left: "40", allowed: "60" });
    expect(byKey.daily_loss_pct).toMatchObject({ left: "12.5", allowed: "5" });
    expect(byKey.min_gap_s?.used).toBeNull();
  });

  it("adds the supervisor lines for a supervisor", () => {
    const supervisor = {
      ...agent,
      kind: "supervise",
      supervisor: { min_run_hours: "4", max_starts_per_day: "3", max_children: "2" },
    } as unknown as AgentRow;
    const rows = headroomRows(supervisor, 0, 1);
    expect(rows.find((row) => row.key === "max_children")).toMatchObject({ used: "1", left: "1", allowed: "2" });
    expect(rows.find((row) => row.key === "min_run_hours")?.allowed).toBe("4");
  });
});

describe("untrusted text", () => {
  it("renders markup and long lines as plain text, clamped", () => {
    const long = `<img src=x onerror=alert(1)> **bold** ${"x".repeat(5000)}`;
    const { container } = render(
      <ClampedText text={long} />,
    );
    expect(container.querySelector("img")).toBeNull();
    expect(container.querySelector("strong")).toBeNull();
    const shown = container.querySelector("p.agent-text")?.textContent ?? "";
    expect(shown.startsWith("<img src=x onerror=alert(1)>")).toBe(true);
    expect(shown.length).toBeLessThan(500);
    expect(screen.getByRole("button", { name: "Show more" })).toBeTruthy();
    expect(container.querySelector("p.agent-text")?.getAttribute("lang")).toBe("und");
  });
});

/* Every location a start can name lands on the field the form shows its hint at. */
describe("start errors name their field", () => {
  it.each([
    ["symbol", "symbols"],
    ["symbols", "symbols"],
    ["quote", "quote"],
    ["timeframe", "timeframe"],
    ["driver", "driver"],
    ["instructions", "instructions"],
    ["max_position_pct", "max_position_pct"],
    ["max_order_pct", "max_order_pct"],
    ["orders_per_hour", "orders_per_hour"],
    ["daily_loss_pct", "daily_loss_pct"],
    ["total_loss_pct", "total_loss_pct"],
    ["strategy", "strategies"],
    ["strategies", "strategies"],
    ["min_run_hours", "min_run_hours"],
    ["max_starts_per_day", "max_starts_per_day"],
    ["max_children", "max_children"],
  ])("location %s shows at the %s field", (location, field) => {
    expect(startField(location)).toBe(field);
  });

  it("a location with no field (or none at all) shows as the form's notice", () => {
    expect(startField("kind")).toBeNull();
    expect(startField("agent_id")).toBeNull();
    expect(startField(undefined)).toBeNull();
  });
});

/* Chart placement (F35 fix 5): a decision older than the loaded candles is not drawn, never moved
   onto the newest bar; one inside the bar still forming goes on the newest closed bar. */
describe("decision bars", () => {
  const loaded = new Set([3600, 7200, 10800]);

  it("uses the decision's own bar when it is loaded", () => {
    expect(decisionBar(7200, loaded, 10800)).toBe(7200);
  });

  it("puts a decision in the bar still forming on the newest closed bar", () => {
    expect(decisionBar(14400, loaded, 10800)).toBe(10800);
  });

  it("skips a decision older than the loaded candles instead of moving it", () => {
    expect(decisionBar(0, loaded, 10800)).toBeNull();
    expect(decisionBar(0, new Set<number>(), null)).toBeNull();
  });

  it("a chart click selects the last decision drawn on that bar", () => {
    const drawn = [
      { id: 1, bar: 3600 },
      { id: 2, bar: 7200 },
      { id: 3, bar: 7200 },
    ];
    expect(decisionAtBar(drawn, 7200)).toBe(3);
    expect(decisionAtBar(drawn, 3600)).toBe(1);
    expect(decisionAtBar(drawn, 10800)).toBeUndefined();
  });
});

/* AC7 at 5,000 characters: the briefing dialog shows the text plain and whole; a long tool argument
   in the timeline is clamped and expands with show more, and no markup becomes an element. */
describe("long untrusted text (5,000 characters)", () => {
  const long = `<img src=x onerror=window.__pwned=1> **bold** ${"B".repeat(5000)}`;

  it("the briefing dialog shows the stored text as plain text", () => {
    const { container } = render(<TextDialog title="Briefing" text={long} onClose={() => undefined} />);
    expect(container.querySelector("img")).toBeNull();
    expect(container.querySelector("strong")).toBeNull();
    expect(container.querySelector("pre")?.textContent).toBe(long);
  });

  it("a long tool argument in the timeline is clamped and expands with show more", () => {
    const decision = {
      decision_id: 7,
      time: 1_767_225_600_000,
      action: "hold",
      trigger: "candle",
      reasoning: "tool check",
      confidence: null,
      tool_calls: [{ name: "get_briefing", arguments: long, result: "ok" }],
      briefing_text: null,
      children: [],
      orders_placed: [],
      orders_cancelled: [],
      refusals: [],
      outcome: null,
      next_check: null,
      model: null,
      driver: "builtin",
      tokens_in: null,
      tokens_out: null,
      latency_ms: null,
    } as unknown as AgentDecision;
    const { container } = render(<Timeline decisions={[decision]} selectedId={null} onSelect={() => undefined} />);
    expect(container.querySelector("img")).toBeNull();
    expect(container.querySelector("li[data-decision-id='7']")).not.toBeNull();
    const argument = container.querySelector(".tool-calls li p.agent-text");
    expect((argument?.textContent ?? "").length).toBeLessThan(CLAMP_CHARS + 5);
    fireEvent.click(screen.getAllByRole("button", { name: "Show more" })[0] as HTMLElement);
    expect((container.querySelector(".tool-calls li p.agent-text")?.textContent ?? "").length).toBe(long.length);
  });
});
