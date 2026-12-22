import { describe, expect, it } from "vitest";

import { MAX_STATEMENT_BYTES, validateStatementFile } from "./upload";

describe("validateStatementFile", () => {
  it("accepts a normal CSV within the limit", () => {
    expect(
      validateStatementFile({ name: "statement.csv", size: 12_345 }),
    ).toBeNull();
  });

  it("accepts camt.053 XML and OFX bank statements", () => {
    expect(
      validateStatementFile({ name: "november.xml", size: 12_345 }),
    ).toBeNull();
    expect(
      validateStatementFile({ name: "november.ofx", size: 12_345 }),
    ).toBeNull();
    expect(
      validateStatementFile({ name: "export.QFX", size: 12_345 }),
    ).toBeNull();
  });

  it("rejects an unsupported file type", () => {
    expect(validateStatementFile({ name: "statement.pdf", size: 10 })).toBe(
      "Choose a .csv, .xml or .ofx bank statement.",
    );
  });

  it("rejects an empty file", () => {
    expect(validateStatementFile({ name: "statement.csv", size: 0 })).toBe(
      "The chosen file is empty.",
    );
  });

  it("rejects a file above the backend character cap", () => {
    const message = validateStatementFile({
      name: "statement.csv",
      size: MAX_STATEMENT_BYTES + 1,
    });
    expect(message).toContain("limit is 2 MB");
  });

  it("accepts a file exactly at the cap", () => {
    expect(
      validateStatementFile({ name: "statement.csv", size: MAX_STATEMENT_BYTES }),
    ).toBeNull();
  });
});
