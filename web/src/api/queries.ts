import { useQuery } from "@tanstack/react-query";

import { apiGet } from "./client";

export const queryKeys = {
  settings: ["settings"],
  alerts: ["alerts"],
  orders: ["orders"],
  wallet: ["wallet"],
  live: ["live"],
} as const;

export function settingsQuery() {
  return { queryKey: queryKeys.settings, queryFn: () => apiGet("/api/settings") };
}

export function alertsQuery() {
  return { queryKey: queryKeys.alerts, queryFn: () => apiGet("/api/alerts") };
}

export function useSettings() {
  return useQuery(settingsQuery());
}
