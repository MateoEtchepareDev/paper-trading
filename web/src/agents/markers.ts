/* How a decision looks on the chart and in the timeline: the shape, the side of the bar and the
   colour tone per action. Supervisor actions and the non-decisions (no decision, skipped) have
   their own shapes, so the legend tells them apart without colour alone. */
export type MarkTone = "up" | "down" | "accent" | "dim";

export interface MarkStyle {
  shape: "arrowUp" | "arrowDown" | "circle" | "square";
  position: "belowBar" | "aboveBar" | "inBar";
  tone: MarkTone;
}

const STYLES: Record<string, MarkStyle> = {
  buy: { shape: "arrowUp", position: "belowBar", tone: "up" },
  sell: { shape: "arrowDown", position: "aboveBar", tone: "down" },
  start: { shape: "square", position: "belowBar", tone: "up" },
  stop: { shape: "square", position: "aboveBar", tone: "down" },
  switch: { shape: "square", position: "inBar", tone: "accent" },
  retune: { shape: "square", position: "inBar", tone: "accent" },
  hold: { shape: "circle", position: "inBar", tone: "dim" },
  cancel: { shape: "circle", position: "aboveBar", tone: "down" },
  adjust: { shape: "circle", position: "aboveBar", tone: "accent" },
  no_decision: { shape: "circle", position: "inBar", tone: "dim" },
  skipped: { shape: "circle", position: "inBar", tone: "dim" },
};

const FALLBACK: MarkStyle = { shape: "circle", position: "inBar", tone: "dim" };

export function markStyle(action: string): MarkStyle {
  return STYLES[action] ?? FALLBACK;
}

/* The line a chart marker or timeline entry starts with, as the action's translation key. */
export function actionKey(action: string): string {
  return STYLES[action] === undefined ? "agents.actions.unknown" : `agents.actions.${action}`;
}

/* The element id of a journal entry; the timeline and the chart point at each other with it. */
export function decisionDomId(id: number): string {
  return `decision-${id}`;
}

/* The bar a decision is drawn on, in seconds: its own bar when loaded; the newest closed bar when the
   decision falls in the bar still forming; null (not drawn) when it is older than the loaded candles. */
export function decisionBar(own: number, loaded: ReadonlySet<number>, newest: number | null): number | null {
  if (loaded.has(own)) return own;
  return newest !== null && own > newest ? newest : null;
}

/* The decision a chart click on this bar points at: the last one drawn on that bar, if any. */
export function decisionAtBar(drawn: readonly { id: number; bar: number }[], bar: number): number | undefined {
  return drawn.filter((mark) => mark.bar === bar).at(-1)?.id;
}
