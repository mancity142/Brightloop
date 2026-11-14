import { expect, test, type APIRequestContext } from "@playwright/test";

import {
  ADMIN_EMAIL,
  apiLogin,
  createCustomer,
  createQuote,
  createSubscription,
  ensureCatalog,
  runId,
} from "./helpers";

let tag: string;
let customerEmail: string;
let catalog: Awaited<ReturnType<typeof ensureCatalog>>;
let quote: Awaited<ReturnType<typeof createQuote>>;
let recInvoiceNumber: string;
let recInvoiceTotal: number;

test.beforeAll(async ({ request }: { request: APIRequestContext }) => {
  tag = runId();
  customerEmail = `e2e-admin-cust-${tag}@example.com`;
  await apiLogin(request, ADMIN_EMAIL);
  catalog = await ensureCatalog(request, tag);
  const customerId = await createCustomer(request, customerEmail);
  quote = await createQuote(request, customerId, catalog);
  const recSub = await createSubscription(request, customerId, catalog);
  recInvoiceNumber = recSub.invoice_number;
  recInvoiceTotal = recSub.invoice_total;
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

test("admin catalog lists the products created this run", async ({ page }) => {
  await page.goto("/login");
  await page.getByLabel("Email").fill(ADMIN_EMAIL);
  await page.getByLabel("Password").fill("Str0ng!Pass");
  await page.getByRole("button", { name: "Log in" }).click();
  await page.getByRole("link", { name: "Catalog" }).click();

  // The list is paginated newest-first (the demo DB keeps every E2E run's
  // products), so this run's product is always on the first page.
  await expect(page.getByText(`E2E Suite ${tag}`)).toBeVisible();
  await expect(page.getByText("Showing products 1–50")).toBeVisible();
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

test("admin imports a bank statement and sees the matched row", async ({
  page,
}) => {
  const csv = [
    "date,description,amount_minor,currency",
    `2026-11-10,Bank transfer for ${recInvoiceNumber},${recInvoiceTotal},INR`,
    "2026-11-11,Random grocery store debit,123457,INR",
  ].join("\n");

  await page.goto("/login");
  await page.getByLabel("Email").fill(ADMIN_EMAIL);
  await page.getByLabel("Password").fill("Str0ng!Pass");
  await page.getByRole("button", { name: "Log in" }).click();
  await page.getByRole("link", { name: "Reconciliation" }).click();

  await page.setInputFiles("input[type=file]", {
    name: "e2e-statement.csv",
    mimeType: "text/csv",
    buffer: Buffer.from(csv, "utf-8"),
  });

  await expect(page.getByText("Imported e2e-statement.csv (2 rows)")).toBeVisible();
  await expect(page.getByText("Matched: 1")).toBeVisible();
  await expect(page.getByText("Unmatched: 1")).toBeVisible();
  await expect(page.getByText("Random grocery store debit")).toBeVisible();
});
