/* The heatmap's colour scale: a cell is the accent mixed into the panel, by its place between the
   lowest and the highest value, up to MAX_TINT percent. The text stays the theme's text colour, so
   the cells read like the rest of the table in light and dark themes, and the colours come from the
   theme tokens. The legend is the same gradient, from the lowest tint to the highest. */
export const MAX_TINT = 60;

/* Where a value sits on the scale, from 0 (the lowest) to 1 (the highest). With one value, or
   none, the middle is used. */
export function scaleFraction(value: number, min: number, max: number): number {
  if (!(max > min)) return 0.5;
  const fraction = (value - min) / (max - min);
  return Math.min(1, Math.max(0, fraction));
}

export function tint(fraction: number): string {
  const pct = Math.round(Math.min(1, Math.max(0, fraction)) * MAX_TINT);
  return `color-mix(in srgb, var(--accent) ${pct}%, var(--panel))`;
}

export function legendGradient(): string {
  return `linear-gradient(to right, ${tint(0)}, ${tint(1)})`;
}
