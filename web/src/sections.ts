export const SECTIONS = [
  "markets",
  "spot",
  "wallet",
  "orders",
  "alerts",
  "strategies",
  "runs",
  "compare",
  "live",
  "agents",
  "bots",
  "data",
  "settings",
] as const;

export const LATER_SECTIONS = ["futures"] as const;

export type Section = (typeof SECTIONS)[number];
