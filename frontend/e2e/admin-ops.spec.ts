import { expect, test } from "@playwright/test";

import { ADMIN_EMAIL, API, runId } from "./helpers";

// Matches ALERT_WEBHOOK_TOKEN set for the dedicated E2E backend in
// playwright.config.ts. No real Alertmanager is involved.
const E2E_ALERT_TOKEN = "e2e-alert-webhook-token";

async function loginAsAdmin(page: import("@playwright/test").Page) {
  await page.goto("/login");
  await page.getByLabel("Email").fill(ADMIN_EMAIL);
  await page.getByLabel("Password").fill("Str0ng!Pass");
  await page.getByRole("button", { name: "Log in" }).click();
  await expect(page).toHaveURL(/\/admin$/);
}

test("admin reads Alertmanager notifications in the alert log UI", async ({
  page,
  request,
}) => {
  const tag = runId();
  const alertname = `BrightloopE2E${tag}`;
  const fingerprint = `e2e-alert-${tag}`;
  const delivered = await request.post(`${API}/alerts/webhook`, {
    headers: { Authorization: `Bearer ${E2E_ALERT_TOKEN}` },
    data: {
      version: "4",
      receiver: "e2e-alertmanager",
      status: "firing",
      groupKey: `{}:{alertname="${alertname}"}`,
      alerts: [
        {
          status: "firing",
          labels: {
            alertname,
            severity: "warning",
            instance: "e2e-backend:8010",
          },
          annotations: {
            summary: `E2E alert ${tag} is firing.`,
            description: "Synthetic run-scoped Alertmanager notification.",
          },
          startsAt: "2026-12-22T02:00:00Z",
          endsAt: "0001-01-01T00:00:00Z",
          fingerprint,
        },
      ],
    },
  });
  expect(delivered.status(), await delivered.text()).toBe(202);
  expect((await delivered.json()).ingested).toBe(1);

  await loginAsAdmin(page);
  await page.getByRole("link", { name: "Alerts" }).click();
  await expect(page).toHaveURL(/\/admin\/alerts$/);
  await expect(page.getByRole("heading", { name: "Alert log" })).toBeVisible();

  await page.getByLabel("Alert name").fill(alertname);
  await page.getByRole("button", { name: "Apply filters" }).click();
  await expect(page.locator("tbody strong", { hasText: alertname })).toBeVisible();
  await expect(
    page.getByText(`E2E alert ${tag} is firing.`, { exact: true }),
  ).toBeVisible();
  await expect(page.getByText(`Showing alerts 1-1 of 1`)).toBeVisible();
  await expect(page.getByText(`via e2e-alertmanager`)).toBeVisible();
});

test("admin opens the churn model lifecycle page", async ({ page }) => {
  await loginAsAdmin(page);
  await page.getByRole("link", { name: "Model lifecycle" }).click();
  await expect(page).toHaveURL(/\/admin\/churn-model$/);
  await expect(
    page.getByRole("heading", { name: "Serving model" }),
  ).toBeVisible();
  await expect(
    page.getByText("The deterministic rule score stays primary."),
  ).toBeVisible();
  await expect(
    page.getByRole("heading", { name: "Model version history" }),
  ).toBeVisible();
  // A freshly seeded E2E database has no served artifact yet.
  await expect(page.getByText("Rule-only scoring")).toBeVisible();
});
