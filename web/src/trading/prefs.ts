/* Browser-saved trading preferences: favourite markets and the order confirmation switch. */
import { browserStorage } from "../i18n";

export const FAVOURITES_KEY = "pt.favourites";
export const CONFIRM_KEY = "pt.confirmOrders";
export const QUOTES = ["USDT", "FDUSD", "BTC"] as const;

export function favouritesOf(storage: Storage | null = browserStorage()): string[] {
  try {
    const parsed: unknown = JSON.parse(storage?.getItem(FAVOURITES_KEY) ?? "[]");
    return Array.isArray(parsed) ? parsed.filter((item): item is string => typeof item === "string") : [];
  } catch {
    return [];
  }
}

export function saveFavourites(symbols: string[], storage: Storage | null = browserStorage()): void {
  storage?.setItem(FAVOURITES_KEY, JSON.stringify(symbols));
}

export function confirmOrdersOn(storage: Storage | null = browserStorage()): boolean {
  return storage?.getItem(CONFIRM_KEY) === "1";
}

export function saveConfirmOrders(on: boolean, storage: Storage | null = browserStorage()): void {
  storage?.setItem(CONFIRM_KEY, on ? "1" : "0");
}

/* The quote asset of a symbol such as BTCUSDT, from the known quote list; "" when unknown. */
export function quoteOf(symbol: string): string {
  return QUOTES.find((quote) => symbol.endsWith(quote) && symbol.length > quote.length) ?? "";
}

export function baseOf(symbol: string): string {
  const quote = quoteOf(symbol);
  return quote === "" ? symbol : symbol.slice(0, -quote.length);
}
