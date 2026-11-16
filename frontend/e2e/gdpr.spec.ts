import { readFileSync } from "node:fs";

import { expect, test, type APIRequestContext } from "@playwright/test";

import { ADMIN_EMAIL, PASSWORD, registerCustomer, runId } from "./helpers";

let tag: string;
let customerEmail: string;

test.beforeAll(async ({ request }: { request: APIRequestContext }) => {
  tag = runId();
  customerEmail = `e2e-gdpr-${tag}@example.com`;
  await registerCustomer(request, customerEmail);
});

test("admin exports a customer's personal data as a JSON download", async ({
  page,
}) => {
  await page.goto("/login");
  await page.getByLabel("Email").fill(ADMIN_EMAIL);
  await page.getByLabel("Password").fill(PASSWORD);
  await page.getByRole("button", { name: "Log in" }).click();
  await expect(page).toHaveURL(/\/admin$/);

  // Admin-only nav link (staff never sees it; the backend enforces it too).
  await page.getByRole("link", { name: "Users" }).click();
  await expect(page).toHaveURL(/\/admin\/users$/);

  // A seeded DB holds thousands of users: search must reach past page 1.
  await page.getByLabel("Search").fill(customerEmail);
  await page.getByRole("button", { name: "Search" }).click();

  const row = page.locator("tr", { hasText: customerEmail });
  await expect(row).toBeVisible();

  const downloadPromise = page.waitForEvent("download");
  await row.getByRole("button", { name: "Export data" }).click();
  const download = await downloadPromise;
  expect(download.suggestedFilename()).toBe("brightloop-personal-data.json");

  // The export must actually contain this subject's data.
  const content = readFileSync(await download.path(), "utf8");
  const data = JSON.parse(content) as {
    subject: { email: string };
    invoices: unknown[];
  };
  expect(data.subject.email).toBe(customerEmail);
  expect(Array.isArray(data.invoices)).toBe(true);
});

test("erasure requires typed confirmation and anonymizes the account", async ({
  page,
}) => {
  await page.goto("/login");
  await page.getByLabel("Email").fill(ADMIN_EMAIL);
  await page.getByLabel("Password").fill(PASSWORD);
  await page.getByRole("button", { name: "Log in" }).click();
  await page.getByRole("link", { name: "Users" }).click();
  await expect(page).toHaveURL(/\/admin\/users$/);

  await page.getByLabel("Search").fill(customerEmail);
  await page.getByRole("button", { name: "Search" }).click();
  const row = page.locator("tr", { hasText: customerEmail });
  await expect(row).toBeVisible();
  await row.getByRole("button", { name: "Erase…" }).click();

  // The confirm button stays disabled until the exact email is typed.
  const confirmButton = page.getByRole("button", { name: "Erase permanently" });
  await expect(confirmButton).toBeDisabled();
  await page.getByLabel("Confirmation").fill(customerEmail.toUpperCase());
  await expect(confirmButton).toBeDisabled(); // case-insensitive match needed
  await page.getByLabel("Confirmation").fill(customerEmail);
  await expect(confirmButton).toBeEnabled();

  await confirmButton.click();
  await expect(page.getByText(/all its sessions were revoked/)).toBeVisible();
  // The success note shows the anonymized replacement identity.
  await expect(
    page.getByText(/deleted\+.*@erased\.example\.com/).first(),
  ).toBeVisible();
  // The original identity is gone from the (re-filtered) list.
  await expect(row).toHaveCount(0);

  // The erased account can no longer log in.
  await page.getByRole("button", { name: "Log out" }).click();
  await expect(page).toHaveURL(/\/login$/);
  await page.getByLabel("Email").fill(customerEmail);
  await page.getByLabel("Password").fill(PASSWORD);
  await page.getByRole("button", { name: "Log in" }).click();
  await expect(page.locator(".error-text")).toBeVisible();
});

test("self-service export and erasure from the customer portal", async ({
  request,
  page,
}) => {
  const email = `e2e-selfgdpr-${runId()}@example.com`;
  await registerCustomer(request, email);

  await page.goto("/login");
  await page.getByLabel("Email").fill(email);
  await page.getByLabel("Password").fill(PASSWORD);
  await page.getByRole("button", { name: "Log in" }).click();
  await expect(page).toHaveURL(/\/app\/subscriptions$/);

  await page.getByRole("link", { name: "My data" }).click();
  await expect(page).toHaveURL(/\/app\/data$/);

  // Export: a real JSON download whose subject is this account.
  const downloadPromise = page.waitForEvent("download");
  await page.getByRole("button", { name: "Download my data" }).click();
  const download = await downloadPromise;
  expect(download.suggestedFilename()).toBe("brightloop-personal-data.json");
  const data = JSON.parse(readFileSync(await download.path(), "utf8")) as {
    subject: { email: string };
  };
  expect(data.subject.email).toBe(email);

  // Erasure: typed confirmation, then every session dies.
  await page.getByRole("button", { name: "Erase my account…" }).click();
  const confirmButton = page.getByRole("button", { name: "Erase permanently" });
  await expect(confirmButton).toBeDisabled();
  await page.getByLabel("Confirmation").fill(email);
  await expect(confirmButton).toBeEnabled();
  await confirmButton.click();

  // The (now-revoked) session lands the user back on the login page.
  await expect(page).toHaveURL(/\/login$/);

  // The anonymized account can no longer log in.
  await page.getByLabel("Email").fill(email);
  await page.getByLabel("Password").fill(PASSWORD);
  await page.getByRole("button", { name: "Log in" }).click();
  await expect(page.locator(".error-text")).toBeVisible();
});
