/* Chart colours read from the theme tokens (tokens.css), so the charts follow light and dark mode. */
export interface ChartPalette {
  up: string;
  down: string;
  text: string;
  grid: string;
  line: string;
  accent: string;
}

export function readPalette(): ChartPalette {
  const style = getComputedStyle(document.documentElement);
  const read = (name: string) => style.getPropertyValue(name).trim();
  return {
    up: read("--up"),
    down: read("--down"),
    text: read("--dim"),
    grid: read("--line"),
    line: read("--text"),
    accent: read("--accent"),
  };
}
