/** Shared presentation helpers for the Billing Intelligence views. */

import { ApiError } from "../api/client";
import type { Amount } from "../api/types";
import { formatMoney } from "./format";

/** "12,300 INR + 900 USD" - never mixes currencies in one number. */
export function amountsText(entries: Amount[]): string {
  if (entries.length === 0) return "-";
  return entries
    .map((entry) => formatMoney(entry.amount_minor, entry.currency))
    .join(" + ");
}

/** Turn an API failure into an operator-facing message. */
export function describeError(error: unknown): string {
  if (error instanceof ApiError) {
    if (error.status === 401) return "Your session expired. Sign in again.";
    if (error.status === 403) {
      return "You do not have access to the Billing Intelligence views.";
    }
    return error.message;
  }
  if (error instanceof Error) return error.message;
  return String(error);
}

/** 0.5 -> "50%", for the empirical dunning recovery rates. */
export function formatRate(rate: number): string {
  return `${(rate * 100).toFixed(0)}%`;
}
