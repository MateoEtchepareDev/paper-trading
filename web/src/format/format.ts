/* Number, money, percent and date text in the chosen language, using the browser's Intl. Grouping
   is always shown, so 1234.5 reads 1,234.5 in English and 1.234,5 in Spanish. */

/* "always" is Intl.NumberFormat v3; the DOM typings still call the option a boolean. */
const GROUPING = { useGrouping: "always" } as unknown as Intl.NumberFormatOptions;

export function formatNumber(value: number, locale: string, maximumFractionDigits = 2): string {
  return new Intl.NumberFormat(locale, { ...GROUPING, maximumFractionDigits }).format(value);
}

export function formatAmount(value: number, asset: string, locale: string, digits = 8): string {
  return `${formatNumber(value, locale, digits)} ${asset}`;
}

export function formatPercent(ratio: number, locale: string, digits = 2): string {
  return new Intl.NumberFormat(locale, {
    ...GROUPING,
    style: "percent",
    maximumFractionDigits: digits,
  }).format(ratio);
}

export function formatDateTime(epochMs: number, locale: string): string {
  return new Intl.DateTimeFormat(locale, { dateStyle: "medium", timeStyle: "medium" }).format(
    new Date(epochMs),
  );
}
