/* The asset class of a symbol from the symbols list (GET /api/symbols). Unknown symbols, and a
   list that has not loaded yet, give undefined, so the badge is simply not shown. */
export interface SymbolClass {
  symbol: string;
  asset_class: string;
}

export function assetClassOf(rows: unknown, symbol: string): string | undefined {
  if (!Array.isArray(rows)) {
    return undefined;
  }
  const match = (rows as SymbolClass[]).find((row) => row.symbol === symbol.trim().toUpperCase());
  return match?.asset_class;
}
