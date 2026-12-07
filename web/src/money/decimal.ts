/* Money and quantities are decimal strings from the API. They are never converted to JavaScript
   numbers: arithmetic uses BigInt scaled by a power of ten, so 0.1 + 0.2 is exactly "0.3" and
   18-digit amounts keep every digit. Only display goes through Intl, and Intl gets the string. */

export type Decimal = string;

interface Scaled {
  units: bigint;
  scale: number;
}

const PATTERN = /^(-?)(\d+)(?:\.(\d+))?$/;

export function isDecimal(value: string): boolean {
  return PATTERN.test(value.trim());
}

function parse(value: Decimal): Scaled {
  const match = PATTERN.exec(value.trim());
  if (match === null) {
    throw new RangeError(`Not a decimal string: ${value}`);
  }
  const [, sign = "", whole = "0", fraction = ""] = match;
  const units = BigInt(whole + fraction);
  return { units: sign === "-" ? -units : units, scale: fraction.length };
}

function rescale(value: Scaled, scale: number): bigint {
  return value.units * 10n ** BigInt(scale - value.scale);
}

function render(units: bigint, scale: number): Decimal {
  const negative = units < 0n;
  const digits = (negative ? -units : units).toString().padStart(scale + 1, "0");
  const whole = digits.slice(0, digits.length - scale);
  const fraction = digits.slice(digits.length - scale).replace(/0+$/, "");
  const body = fraction === "" ? whole : `${whole}.${fraction}`;
  return negative && body !== "0" ? `-${body}` : body;
}

function common(a: Decimal, b: Decimal): [bigint, bigint, number] {
  const x = parse(a);
  const y = parse(b);
  const scale = Math.max(x.scale, y.scale);
  return [rescale(x, scale), rescale(y, scale), scale];
}

export function compare(a: Decimal, b: Decimal): -1 | 0 | 1 {
  const [x, y] = common(a, b);
  if (x === y) {
    return 0;
  }
  return x < y ? -1 : 1;
}

export function add(a: Decimal, b: Decimal): Decimal {
  const [x, y, scale] = common(a, b);
  return render(x + y, scale);
}

export function subtract(a: Decimal, b: Decimal): Decimal {
  const [x, y, scale] = common(a, b);
  return render(x - y, scale);
}

export function multiply(a: Decimal, b: Decimal): Decimal {
  const x = parse(a);
  const y = parse(b);
  return render(x.units * y.units, x.scale + y.scale);
}

/* The largest multiple of `step` that does not exceed `value` (rounds towards minus infinity). */
export function roundDownToStep(value: Decimal, step: Decimal): Decimal {
  const [x, s, scale] = common(value, step);
  if (s <= 0n) {
    throw new RangeError("The step must be greater than 0");
  }
  let quotient = x / s;
  if (x % s !== 0n && x < 0n) {
    quotient -= 1n;
  }
  return render(quotient * s, scale);
}

/* A share of `value` in whole percent, e.g. percentOf("2", 25) is "0.5". Exact. */
export function percentOf(value: Decimal, percent: number): Decimal {
  if (!Number.isInteger(percent) || percent < 0 || percent > 100) {
    throw new RangeError("The percent must be a whole number from 0 to 100");
  }
  return multiply(value, render(BigInt(percent), 2));
}

export function isPositive(value: Decimal): boolean {
  return compare(value, "0") > 0;
}

export function isZero(value: Decimal): boolean {
  return compare(value, "0") === 0;
}

/* "always" is Intl.NumberFormat v3, as in format/format.ts. Intl takes the string, not a number. */
const GROUPING = { useGrouping: "always" } as unknown as Intl.NumberFormatOptions;

export function formatDecimal(value: Decimal, locale: string, maximumFractionDigits = 8): string {
  parse(value);
  return new Intl.NumberFormat(locale, { ...GROUPING, maximumFractionDigits }).format(value as `${number}`);
}

/* How many whole steps of `step` fit in `value / price`, times the step: the amount a balance can
   buy at a price, rounded down to the lot step. Exact, with no division of floats. */
export function quotientDownToStep(value: Decimal, price: Decimal, step: Decimal): Decimal {
  const v = parse(value);
  const p = parse(price);
  const s = parse(step);
  if (p.units <= 0n || s.units <= 0n) {
    throw new RangeError("The price and the step must be greater than 0");
  }
  if (v.units <= 0n) {
    return "0";
  }
  // value / (price * step) = (V * 10^(p.scale + s.scale)) / (10^v.scale * P * S)
  const numerator = v.units * 10n ** BigInt(p.scale + s.scale);
  const denominator = 10n ** BigInt(v.scale) * p.units * s.units;
  const steps = numerator / denominator;
  return render(steps * s.units, s.scale);
}
