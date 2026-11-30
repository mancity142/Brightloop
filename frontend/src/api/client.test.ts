import { afterEach, describe, expect, it, vi } from "vitest";

import { ApiError, api } from "./client";

function jsonResponse(status: number, body: unknown): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("api client", () => {
  it("parses the backend error envelope into ApiError", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(
        jsonResponse(409, {
          error: {
            code: "conflict",
            message: "Discount code already exists.",
            details: null,
            request_id: "req_abc",
          },
        }),
      ),
    );

    const err = await api.post("/discounts", {}).catch((e: unknown) => e);
    expect(err).toBeInstanceOf(ApiError);
    const apiError = err as ApiError;
    expect(apiError.status).toBe(409);
    expect(apiError.code).toBe("conflict");
    expect(apiError.message).toBe("Discount code already exists.");
    expect(apiError.requestId).toBe("req_abc");
  });

  it("returns parsed JSON on success", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(jsonResponse(200, [{ id: "a" }])),
    );
    const result = await api.get<{ id: string }[]>("/products");
    expect(result).toEqual([{ id: "a" }]);
  });

  it("maps undefined bodies on 204", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(new Response(null, { status: 204 })),
    );
    const result = await api.post<void>("/auth/logout");
    expect(result).toBeUndefined();
  });

  it("sends cookies and JSON headers", async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValue(jsonResponse(200, { ok: true }));
    vi.stubGlobal("fetch", fetchMock);
    await api.post("/auth/login", { email: "a@example.com", password: "x" });
    const [url, init] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect(url).toBe("/api/v1/auth/login");
    expect(init.credentials).toBe("include");
    expect((init.headers as Record<string, string>)["Content-Type"]).toBe(
      "application/json",
    );
  });

  it("falls back to a generic error for non-envelope failures", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(new Response("boom", { status: 500 })),
    );
    const err = await api.get("/x").catch((e: unknown) => e);
    expect(err).toBeInstanceOf(ApiError);
    expect((err as ApiError).code).toBe("http_error");
    expect((err as ApiError).status).toBe(500);
  });
});

describe("api.downloadText", () => {
  it("returns the raw text and the content-disposition filename", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(
        new Response('{"subject":{}}', {
          status: 200,
          headers: {
            "Content-Disposition":
              'attachment; filename="brightloop-personal-data.json"',
          },
        }),
      ),
    );
    const result = await api.downloadText("/admin/users/x/export");
    expect(result.text).toBe('{"subject":{}}');
    expect(result.filename).toBe("brightloop-personal-data.json");
  });

  it("surfaces the error envelope when the download fails", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(
        jsonResponse(404, {
          error: {
            code: "not_found",
            message: "User not found.",
            details: null,
            request_id: null,
          },
        }),
      ),
    );
    const err = await api
      .downloadText("/admin/users/x/export")
      .catch((e: unknown) => e);
    expect(err).toBeInstanceOf(ApiError);
    expect((err as ApiError).status).toBe(404);
    expect((err as ApiError).message).toBe("User not found.");
  });
});

describe("api.downloadFile", () => {
  it("returns the blob and the content-disposition filename", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(
        new Response(new Blob(["%PDF-1.7"]), {
          status: 200,
          headers: {
            "Content-Disposition": 'attachment; filename="INV-0001.pdf"',
          },
        }),
      ),
    );
    const result = await api.downloadFile("/invoices/x/pdf");
    expect(result.filename).toBe("INV-0001.pdf");
    expect(result.blob.size).toBeGreaterThan(0);
  });

  it("surfaces the JSON error envelope when the PDF is unavailable", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(
        jsonResponse(409, {
          error: {
            code: "conflict",
            message: "This invoice predates immutable snapshots.",
            details: null,
            request_id: null,
          },
        }),
      ),
    );
    const err = await api
      .downloadFile("/invoices/x/pdf")
      .catch((e: unknown) => e);
    expect(err).toBeInstanceOf(ApiError);
    expect((err as ApiError).status).toBe(409);
    expect((err as ApiError).message).toBe(
      "This invoice predates immutable snapshots.",
    );
  });
});
