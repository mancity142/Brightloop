import { describe, expect, it } from "vitest";

import { ApiError } from "../api/client";
import {
  amountsText,
  describeError,
  formatRate,
} from "./intelligence";

describe("amountsText", () => {
  it("renders a dash when there is nothing to show", () => {
    expect(amountsText([])).toBe("-");
  });

  it("joins one amount per currency without mixing them", () => {
    const text = amountsText([
      { currency: "INR", amount_minor: 12300 },
      { currency: "USD", amount_minor: 900 },
    ]);
    expect(text).toContain("123.00");
    expect(text).toContain("9.00");
    expect(text.split(" + ")).toHaveLength(2);
  });
});

describe("formatRate", () => {
  it("renders a recovery rate as a whole percentage", () => {
    expect(formatRate(0.5)).toBe("50%");
    expect(formatRate(0)).toBe("0%");
  });
});

describe("describeError", () => {
  it("maps 401 and 403 to actionable messages", () => {
    const unauthorized = new ApiError(401, {
      code: "unauthorized",
      message: "Not authenticated.",
      details: null,
      request_id: null,
    });
    const forbidden = new ApiError(403, {
      code: "forbidden",
      message: "Denied.",
      details: null,
      request_id: null,
    });
    expect(describeError(unauthorized)).toContain("session expired");
    expect(describeError(forbidden)).toContain("do not have access");
  });

  it("passes through other API and plain errors", () => {
    const server = new ApiError(500, {
      code: "internal_error",
      message: "Boom.",
      details: null,
      request_id: null,
    });
    expect(describeError(server)).toBe("Boom.");
    expect(describeError(new Error("offline"))).toBe("offline");
  });
});
