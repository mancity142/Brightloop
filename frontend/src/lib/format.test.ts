import { describe, expect, it } from "vitest";

import { formatBasisPoints, formatMoney, titleCase } from "./format";

describe("formatMoney", () => {
  it("formats two-decimal currencies from minor units", () => {
    expect(formatMoney(99900, "INR")).toBe("₹999.00");
    expect(formatMoney(99900, "USD")).toBe("$999.00");
  });

  it("formats fractional amounts", () => {
    expect(formatMoney(123456, "INR")).toBe("₹1,234.56");
    expect(formatMoney(5, "USD")).toBe("$0.05");
    expect(formatMoney(99900 * 2, "INR")).toBe("₹1,998.00");
  });

  it("handles zero-decimal currencies", () => {
    expect(formatMoney(99900, "JPY")).toBe("JPY 99,900");
  });

  it("shows negatives for refunds/credits", () => {
    expect(formatMoney(-2500, "INR")).toBe("-₹25.00");
  });

  it("shows zero", () => {
    expect(formatMoney(0, "EUR")).toBe("€0.00");
  });
});

describe("formatBasisPoints", () => {
  it("converts basis points to a percent string", () => {
    expect(formatBasisPoints(1800)).toBe("18%");
    expect(formatBasisPoints(125)).toBe("1.25%");
    expect(formatBasisPoints(0)).toBe("0%");
  });
});

describe("titleCase", () => {
  it("humanizes snake_case enum values", () => {
    expect(titleCase("past_due")).toBe("Past Due");
    expect(titleCase("once")).toBe("Once");
  });
});
