/* The limits headroom of one session: each limit with what is used, what is left and what is
   allowed. Money and percentages stay decimal strings; a value the API does not give is null. */
import type { AgentRow } from "../api/agents";
import { subtract } from "../money/decimal";

export interface HeadroomRow {
  key: string;
  used: string | null;
  left: string | null;
  allowed: string;
  unit: "count" | "percent" | "amount" | "seconds";
}

function allowedOf(agent: AgentRow, name: string): string {
  return agent.limits[name] ?? "";
}

function minus(allowed: string, used: string | null): string | null {
  if (used === null || allowed === "") {
    return null;
  }
  return subtract(allowed, used);
}

/* openOrders is the count of open orders; children is the count of child runs (supervisors). */
export function headroomRows(agent: AgentRow, openOrders: number, children: number): HeadroomRow[] {
  const rows: HeadroomRow[] = [];
  const ordersAllowed = allowedOf(agent, "orders_per_hour");
  const ordersUsed = ordersAllowed === "" ? null : String(Number(ordersAllowed) - agent.orders_left);
  rows.push({
    key: "orders_per_hour",
    used: ordersUsed,
    left: String(agent.orders_left),
    allowed: ordersAllowed,
    unit: "count",
  });
  const openAllowed = allowedOf(agent, "max_open_orders");
  rows.push({
    key: "max_open_orders",
    used: String(openOrders),
    left: openAllowed === "" ? null : String(Number(openAllowed) - openOrders),
    allowed: openAllowed,
    unit: "count",
  });
  const positionAllowed = allowedOf(agent, "max_position_pct");
  rows.push({
    key: "max_position_pct",
    used: agent.position_used_pct,
    left: minus(positionAllowed, agent.position_used_pct),
    allowed: positionAllowed,
    unit: "percent",
  });
  rows.push({
    key: "daily_loss_pct",
    used: null,
    left: agent.loss_left,
    allowed: allowedOf(agent, "daily_loss_pct"),
    unit: "amount",
  });
  for (const key of ["max_order_pct", "price_band_pct", "total_loss_pct"] as const) {
    rows.push({ key, used: null, left: null, allowed: allowedOf(agent, key), unit: "percent" });
  }
  rows.push({ key: "min_gap_s", used: null, left: null, allowed: allowedOf(agent, "min_gap_s"), unit: "seconds" });
  if (agent.kind === "supervise" && agent.supervisor !== null && agent.supervisor !== undefined) {
    const maxChildren = agent.supervisor.max_children ?? "";
    rows.push({
      key: "max_children",
      used: String(children),
      left: maxChildren === "" ? null : String(Number(maxChildren) - children),
      allowed: maxChildren,
      unit: "count",
    });
    for (const key of ["min_run_hours", "max_starts_per_day"] as const) {
      rows.push({ key, used: null, left: null, allowed: agent.supervisor[key] ?? "", unit: "count" });
    }
  }
  return rows;
}
