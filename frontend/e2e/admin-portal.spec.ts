import { expect, test, type APIRequestContext } from "@playwright/test";

import {
  ADMIN_EMAIL,
  apiLogin,
  createCustomer,
  createQuote,
  ensureCatalog,
  runId,
} from "./helpers";

let tag: string;
let customerEmail: string;
let catalog: Awaited<ReturnType<typeof ensureCatalog>>;
let quote: Awaited<ReturnType<typeof createQuote>>;

test.beforeAll(async ({ request }: { request: APIRequestContext }) => {
  tag = runId();
  customerEmail = `e2e-admin-cust-${tag}@example.com`;
  await apiLogin(request, ADMIN_EMAIL);
  catalog = await ensureCatalog(request, tag);
  const customerId = await createCustomer(request, customerEmail);
  quote = await createQuote(request, customerId, catalog);
});

test("admin sees the finance dashboard", async ({ page }) => {
  await page.goto("/login");
  await page.getByLabel("Email").fill(ADMIN_EMAIL);
  await page.getByLabel("Password").fill("Str0ng!Pass");
  await page.getByRole("button", { name: "Log in" }).click();

  await expect(page).toHaveURL(/\/admin$/);
  await expect(page.getByText("Finance snapshot")).toBeVisible();
  await expect(page.getByText("MRR (monthly recurring revenue)")).toBeVisible();
  await expect(page.getByText("Subscriptions by status")).toBeVisible();
});

test("admin catalog lists the seeded and created products", async ({ page }) => {
  await page.goto("/login");
  await page.getByLabel("Email").fill(ADMIN_EMAIL);
  await page.getByLabel("Password").fill("Str0ng!Pass");
  await page.getByRole("button", { name: "Log in" }).click();
  await page.getByRole("link", { name: "Catalog" }).click();

  await expect(page.getByText("Brightloop Suite").first()).toBeVisible();
  await expect(page.getByText(`E2E Suite ${tag}`)).toBeVisible();
});

test("admin sends and accepts a quote from the quotes page", async ({ page }) => {
  await page.goto("/login");
  await page.getByLabel("Email").fill(ADMIN_EMAIL);
  await page.getByLabel("Password").fill("Str0ng!Pass");
  await page.getByRole("button", { name: "Log in" }).click();
  await page.getByRole("link", { name: "Quotes" }).click();

  const row = page.locator("tr", { has: page.getByText(quote.quote_id.slice(0, 8)) });
  await expect(row).toBeVisible();
  await row.getByRole("button", { name: "Send" }).click();
  await expect(row.getByText("Sent", { exact: true })).toBeVisible();
  await row.getByRole("button", { name: "Accept" }).click();
  await expect(row.getByText("Accepted", { exact: true })).toBeVisible();
});
