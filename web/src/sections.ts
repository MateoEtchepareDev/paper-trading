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
  "data",
  "settings",
] as const;

export const LATER_SECTIONS = ["futures", "bots"] as const;

export type Section = (typeof SECTIONS)[number];
