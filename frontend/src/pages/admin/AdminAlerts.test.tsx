import { afterEach, describe, expect, it, vi } from "vitest";

import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";

import type { AlertEvent } from "../../api/types";
import { AdminAlerts } from "./AdminAlerts";

function jsonResponse(body: unknown): Response {
  return new Response(JSON.stringify(body), {
    status: 200,
    headers: { "Content-Type": "application/json" },
  });
}

function alert(overrides: Partial<AlertEvent> = {}): AlertEvent {
  return {
    id: "alert-1",
    receiver: "brightloop-webhook",
    status: "firing",
    alertname: "BrightloopBackupStale",
    severity: "critical",
    fingerprint: "4dff88312d576586",
    starts_at: "2026-12-21T19:03:09+00:00",
    ends_at: null,
    group_key: '{}:{alertname="BrightloopBackupStale"}',
    labels: {
      alertname: "BrightloopBackupStale",
      severity: "critical",
      instance: "backup:9000",
    },
    annotations: {
      summary: "No fresh backup manifest found.",
      description: "The newest backup is older than 26 hours.",
    },
    generator_url: "http://prometheus:9090/graph?g0.expr=bl_backup",
    received_at: "2026-12-21T19:03:44+00:00",
    ...overrides,
  };
}

const FIRING = alert();
const RESOLVED = alert({
  id: "alert-2",
  status: "resolved",
  alertname: "BrightloopLedgerInvariantViolation",
  severity: "warning",
  fingerprint: "abc123def4567890",
  starts_at: "2026-12-21T18:00:00+00:00",
  ends_at: "2026-12-21T18:30:00+00:00",
  annotations: { summary: "Ledger matched after replay." },
  received_at: "2026-12-21T19:05:00+00:00",
});

function stubApi() {
  const fetchMock = vi.fn(
    async (input: RequestInfo | URL) => {
      const url = new URL(String(input), "http://localhost");
      const status = url.searchParams.get("status");
      const alertname = url.searchParams.get("alertname");
      const offset = Number(url.searchParams.get("offset") ?? "0");
      const all = [FIRING, RESOLVED].filter(
        (row) =>
          (status === null || row.status === status) &&
          (alertname === null || row.alertname === alertname),
      );
      const page = offset === 25 ? [] : all;
      return jsonResponse({
        items: page,
        total: offset === 25 ? 26 : all.length,
        limit: 25,
        offset,
        paging_enabled: true,
      });
    },
  );
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("AdminAlerts", () => {
  it("renders the alert log with status, severity, timing and metadata", async () => {
    const fetchMock = stubApi();
    render(<AdminAlerts />);

    expect(
      await screen.findByText("BrightloopBackupStale"),
    ).toBeTruthy();
    expect(screen.getByText("BrightloopLedgerInvariantViolation")).toBeTruthy();
    expect(screen.getByText("No fresh backup manifest found.")).toBeTruthy();
    expect(screen.getAllByText("Firing").length).toBeGreaterThanOrEqual(1);
    expect(screen.getAllByText("Resolved").length).toBeGreaterThanOrEqual(1);
    expect(screen.getByText("Critical")).toBeTruthy();
    expect(screen.getByText("Warning")).toBeTruthy();
    expect(screen.getByText("4dff88312d576586")).toBeTruthy();
    expect(screen.getAllByText("via brightloop-webhook").length).toBe(2);
    expect(screen.getByText("Showing alerts 1-2 of 2")).toBeTruthy();
    expect(screen.getByText("Configured")).toBeTruthy();
    expect(fetchMock).toHaveBeenCalledWith(
      "/api/v1/admin/alerts?limit=25&offset=0",
      expect.objectContaining({ credentials: "include" }),
    );

    fireEvent.click(screen.getAllByText("Labels & annotations")[0]);
    expect(
      screen.getAllByText(/"instance": "backup:9000"/).length,
    ).toBeGreaterThanOrEqual(1);
  });

  it("applies status and alert-name filters and resets to the first page", async () => {
    const fetchMock = stubApi();
    render(<AdminAlerts />);
    await screen.findByText("BrightloopBackupStale");

    fireEvent.change(screen.getByLabelText("Status"), {
      target: { value: "resolved" },
    });
    fireEvent.change(screen.getByLabelText("Alert name"), {
      target: { value: "  BrightloopLedgerInvariantViolation  " },
    });
    fireEvent.click(screen.getByRole("button", { name: "Apply filters" }));

    await waitFor(() => {
      expect(screen.queryByText("BrightloopBackupStale")).toBeNull();
    });
    expect(screen.getByText("BrightloopLedgerInvariantViolation")).toBeTruthy();
    expect(screen.getByText("Showing alerts 1-1 of 1")).toBeTruthy();
    expect(fetchMock).toHaveBeenLastCalledWith(
      "/api/v1/admin/alerts?status=resolved&alertname=BrightloopLedgerInvariantViolation&limit=25&offset=0",
      expect.objectContaining({ credentials: "include" }),
    );

    fireEvent.click(screen.getByRole("button", { name: "Clear" }));
    expect(await screen.findByText("BrightloopBackupStale")).toBeTruthy();
  });

  it("pages forward and back with offset pagination", async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = new URL(String(input), "http://localhost");
      const offset = Number(url.searchParams.get("offset") ?? "0");
      return jsonResponse({
        items: offset === 0 ? [FIRING] : [RESOLVED],
        total: 26,
        limit: 25,
        offset,
        paging_enabled: false,
      });
    });
    vi.stubGlobal("fetch", fetchMock);
    render(<AdminAlerts />);
    await screen.findByText("BrightloopBackupStale");

    const prev = screen.getByRole("button", { name: "Previous page" });
    const next = screen.getByRole("button", { name: "Next page" });
    expect(prev.hasAttribute("disabled")).toBe(true);
    expect(next.hasAttribute("disabled")).toBe(false);

    fireEvent.click(next);
    expect(
      await screen.findByText("BrightloopLedgerInvariantViolation"),
    ).toBeTruthy();
    expect(screen.queryByText("BrightloopBackupStale")).toBeNull();
    expect(screen.getByText("Showing alerts 26-26 of 26")).toBeTruthy();
    expect(screen.getByText("2 of 2")).toBeTruthy();
    expect(fetchMock).toHaveBeenLastCalledWith(
      "/api/v1/admin/alerts?limit=25&offset=25",
      expect.objectContaining({ credentials: "include" }),
    );

    const prevAgain = screen.getByRole("button", { name: "Previous page" });
    expect(prevAgain.hasAttribute("disabled")).toBe(false);
    expect(
      screen
        .getByRole("button", { name: "Next page" })
        .hasAttribute("disabled"),
    ).toBe(true);
    fireEvent.click(prevAgain);
    expect(await screen.findByText("BrightloopBackupStale")).toBeTruthy();
    expect(screen.getByText("Showing alerts 1-1 of 26")).toBeTruthy();
    expect(screen.getByText("Log only")).toBeTruthy();
  });
});
