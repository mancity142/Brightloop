/** Single fetch wrapper: same-origin cookies, one error envelope. */

import type { ApiErrorBody } from "./types";

export class ApiError extends Error {
  code: string;
  status: number;
  requestId: string | null;

  constructor(status: number, body: ApiErrorBody["error"]) {
    super(body.message);
    this.name = "ApiError";
    this.status = status;
    this.code = body.code;
    this.requestId = body.request_id;
  }
}

async function request<T>(
  method: string,
  path: string,
  body?: unknown,
): Promise<T> {
  const response = await fetch(`/api/v1${path}`, {
    method,
    credentials: "include",
    headers: body !== undefined ? { "Content-Type": "application/json" } : undefined,
    body: body !== undefined ? JSON.stringify(body) : undefined,
  });
  if (response.status === 204) return undefined as T;
  const raw = await response.text();
  let parsed: unknown = null;
  try {
    parsed = raw ? JSON.parse(raw) : null;
  } catch {
    parsed = null; // non-JSON body (proxy errors, HTML, plain text)
  }
  if (!response.ok) {
    const err = parsed as ApiErrorBody | null;
    if (err && err.error) throw new ApiError(response.status, err.error);
    throw new ApiError(response.status, {
      code: "http_error",
      message: `Request failed with status ${response.status}.`,
      details: null,
      request_id: null,
    });
  }
  return parsed as T;
}

/** Fetch a raw (non-JSON-parsed) response, e.g. a data-export download.
 * Errors still arrive in the standard envelope, so parse those. */
async function downloadText(
  path: string,
): Promise<{ filename: string | null; text: string }> {
  const response = await fetch(`/api/v1${path}`, {
    credentials: "include",
  });
  const raw = await response.text();
  if (!response.ok) {
    let parsed: unknown = null;
    try {
      parsed = raw ? JSON.parse(raw) : null;
    } catch {
      parsed = null;
    }
    const err = parsed as ApiErrorBody | null;
    if (err && err.error) throw new ApiError(response.status, err.error);
    throw new ApiError(response.status, {
      code: "http_error",
      message: `Request failed with status ${response.status}.`,
      details: null,
      request_id: null,
    });
  }
  const disposition = response.headers.get("Content-Disposition");
  const match = /filename="([^"]+)"/.exec(disposition ?? "");
  return { filename: match ? match[1] : null, text: raw };
}

/** Fetch a binary response (e.g. an invoice PDF). Errors still arrive in
 * the standard JSON envelope, so parse those before giving up the blob. */
async function downloadFile(
  path: string,
): Promise<{ filename: string | null; blob: Blob }> {
  const response = await fetch(`/api/v1${path}`, {
    credentials: "include",
  });
  if (!response.ok) {
    const raw = await response.text();
    let parsed: unknown = null;
    try {
      parsed = raw ? JSON.parse(raw) : null;
    } catch {
      parsed = null;
    }
    const err = parsed as ApiErrorBody | null;
    if (err && err.error) throw new ApiError(response.status, err.error);
    throw new ApiError(response.status, {
      code: "http_error",
      message: `Request failed with status ${response.status}.`,
      details: null,
      request_id: null,
    });
  }
  const disposition = response.headers.get("Content-Disposition");
  const match = /filename="([^"]+)"/.exec(disposition ?? "");
  return { filename: match ? match[1] : null, blob: await response.blob() };
}

export const api = {
  get: <T>(path: string) => request<T>("GET", path),
  getWithQuery: <T>(path: string, params: Record<string, string | number>) =>
    request<T>(
      "GET",
      `${path}?${new URLSearchParams(
        Object.entries(params).map(([k, v]) => [k, String(v)]),
      ).toString()}`,
    ),
  post: <T>(path: string, body?: unknown) => request<T>("POST", path, body ?? {}),
  patch: <T>(path: string, body: unknown) => request<T>("PATCH", path, body),
  delete: <T>(path: string) => request<T>("DELETE", path),
  downloadText,
  downloadFile,
};
