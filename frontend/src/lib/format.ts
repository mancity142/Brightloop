/** Formatting helpers shared by every view. Money is always integer minor
 * units from the API - never floats, never recomputed client-side. */

/** ISO 4217 minor-unit exponents (subset of our SUPPORTED_CURRENCIES). */
const MINOR_UNITS: Record<string, number> = {
  INR: 2,
  USD: 2,
  EUR: 2,
  GBP: 2,
  JPY: 0,
  KRW: 0,
};

export function minorUnitExponent(currency: string): number {
  return MINOR_UNITS[currency.toUpperCase()] ?? 2;
}

/** "99900 INR" -> "₹999.00" style display string (locale-neutral decimal). */
export function formatMoney(amountMinor: number, currency: string): string {
  const exponent = minorUnitExponent(currency);
  const divisor = 10 ** exponent;
  const negative = amountMinor < 0;
  const abs = Math.abs(amountMinor);
  const whole = Math.floor(abs / divisor);
  const fraction = abs % divisor;
  const fractionStr = exponent === 0 ? "" : fraction.toString().padStart(exponent, "0");
  const symbol = currencySymbol(currency);
  const decimals = exponent === 0 ? "" : `.${fractionStr}`;
  return `${negative ? "-" : ""}${symbol}${whole.toLocaleString("en-IN")}${decimals}`;
}

function currencySymbol(currency: string): string {
  switch (currency.toUpperCase()) {
    case "INR":
      return "₹";
    case "USD":
      return "$";
    case "EUR":
      return "€";
    case "GBP":
      return "£";
    default:
      return `${currency.toUpperCase()} `;
  }
}

/** basis points (1800) -> "18%" */
export function formatBasisPoints(basisPoints: number): string {
  const percent = basisPoints / 100;
  return `${percent.toLocaleString("en-IN")}%`;
}

export function formatDate(iso: string | null | undefined): string {
  if (!iso) return "-";
  return new Date(iso).toLocaleDateString("en-IN", { dateStyle: "medium" });
}

export function titleCase(value: string): string {
  return value.replace(/_/g, " ").replace(/\b\w/g, (c) => c.toUpperCase());
}
