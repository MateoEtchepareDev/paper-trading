import type { QueryClient } from "@tanstack/react-query";

import { alertsQuery } from "../api/queries";
import { browserStorage, i18n } from "../i18n";
import type { FeedEvent } from "./events";

export const NOTIFY_KEY = "pt.notifications";
const SEVERITY_RANK: Record<string, number> = { info: 0, warning: 1, critical: 2 };

export function notificationsWanted(storage = browserStorage()): boolean {
  return storage?.getItem(NOTIFY_KEY) === "on";
}

export function setNotificationsWanted(on: boolean, storage = browserStorage()): void {
  storage?.setItem(NOTIFY_KEY, on ? "on" : "off");
}

export function notificationsSupported(): boolean {
  return typeof Notification !== "undefined";
}

/* Shows a browser notification when the person turned them on and the event matches the F17
   notify rule, read from the backend. The backend's English message is shown as written. */
export async function maybeNotify(event: FeedEvent, queryClient: QueryClient): Promise<void> {
  if (!notificationsWanted() || !notificationsSupported()) {
    return;
  }
  if (Notification.permission !== "granted") {
    return;
  }
  const rule = (await queryClient.fetchQuery(alertsQuery())).rule;
  const severityOk =
    (SEVERITY_RANK[event.severity] ?? 0) >= (SEVERITY_RANK[rule.min_severity] ?? 0);
  if (!rule.kinds.includes(event.kind) || !severityOk) {
    return;
  }
  new Notification(i18n.t("notify.title", { kind: i18n.t(`events.${event.kind}`) }), {
    body: event.message,
  });
}
