/* Notices and errors from the API carry a code and values. The web translates by code (en and es),
   formats the numbers for the language, and falls back to the API's English message when the code
   is unknown, so a new backend code is never shown blank. */
import type { TFunction } from "i18next";

import { formatNumber } from "../format/format";

export interface CodedText {
  code: string;
  message: string;
  values?: Record<string, number | string>;
}

export function formatValues(
  values: Record<string, number | string> | undefined,
  locale: string,
): Record<string, string> {
  const out: Record<string, string> = {};
  for (const [key, value] of Object.entries(values ?? {})) {
    out[key] = typeof value === "number" ? formatNumber(value, locale, 2) : String(value);
  }
  return out;
}

export function noticeText(notice: CodedText, t: TFunction, locale: string): string {
  return t(`research.notices.${notice.code}`, {
    ...formatValues(notice.values, locale),
    defaultValue: notice.message,
  });
}

export function errorTitle(code: string, t: TFunction): string {
  return t(`research.errors.${code}`, { defaultValue: code });
}

/* A live run's event kind as the feed translates it: the F17 feed keys where one exists, and the
   live-only kinds under research.live.eventKinds. */
const LIVE_EVENT_KEYS: Record<string, string> = {
  risk_stop: "events.risk_stop",
  failed: "events.run_failed",
  rejected: "events.order_rejected",
  sell: "research.live.eventKinds.sell",
  sell_failed: "research.live.eventKinds.sellFailed",
};

export function liveEventKey(kind: string): string {
  return LIVE_EVENT_KEYS[kind] ?? `research.live.eventKinds.unknown`;
}
