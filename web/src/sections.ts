export const SECTIONS = [
  "markets",
  "spot",
  "futures",
  "margin",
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

export type Section = (typeof SECTIONS)[number];
