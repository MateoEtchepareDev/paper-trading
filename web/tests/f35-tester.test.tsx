import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { headroomRows } from "../src/agents/headroom";
import type { AgentRow } from "../src/api/agents";
import "../src/i18n";
import { ClampedText, CLAMP_CHARS } from "../src/components/agents/ClampedText";

/* F35 tester: headroom with missing values and the untrusted-text rendering. The qualification
   rule is the backend's alone (GET /api/agents/qualification); its parity with a start is tested in
   backend/tests/application/test_f35_qualification.py and the e2e offers only qualified versions. */

const agent = {
  kind: "trade",
  supervisor: null,
  orders_left: 4,
  loss_left: null,
  position_used_pct: "0",
  limits: {},
} as unknown as AgentRow;

describe("headroom with missing values", () => {
  it("shows empty allowed values as empty, never as zero", () => {
    const rows = headroomRows(agent, 0, 0);
    const orders = rows.find((r) => r.key === "orders_per_hour");
    expect(orders?.allowed).toBe("");
    expect(orders?.used).toBeNull();
    expect(orders?.left).toBe("4");
    expect(rows.find((r) => r.key === "daily_loss_pct")?.left).toBeNull();
  });
});

describe("untrusted text", () => {
  it("renders markup as text, not as elements", () => {
    const { container } = render(<ClampedText text={"<img src=x onerror=window.__pwned=1> **bold**"} />);
    expect(container.querySelector("img")).toBeNull();
    expect(container.querySelector("strong")).toBeNull();
    expect(screen.getByText("<img src=x onerror=window.__pwned=1> **bold**")).toBeInTheDocument();
  });

  it("clamps a long line and expands it with show more", () => {
    const long = "A".repeat(5000);
    render(<ClampedText text={long} />);
    const shown = document.querySelector("p.agent-text")?.textContent ?? "";
    expect(shown.length).toBe(CLAMP_CHARS + 1);
    fireEvent.click(screen.getByRole("button", { name: "Show more" }));
    expect((document.querySelector("p.agent-text")?.textContent ?? "").length).toBe(5000);
    expect(screen.getByRole("button", { name: "Show less" })).toBeInTheDocument();
  });

  it("does not clamp short text", () => {
    render(<ClampedText text="short" />);
    expect(screen.queryByRole("button", { name: "Show more" })).toBeNull();
  });
});
