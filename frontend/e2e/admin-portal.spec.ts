import { expect, test, type APIRequestContext } from "@playwright/test";

import {
  ADMIN_EMAIL,
  API,
  API_ORIGIN_HEADERS,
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
let changeSub: Awaited<ReturnType<typeof createSubscription>>;
let targetPlanId: string;

test.beforeAll(async ({ request }: { request: APIRequestContext }) => {
  tag = runId();
  customerEmail = `e2e-admin-cust-${tag}@example.com`;
  await apiLogin(request, ADMIN_EMAIL);
  catalog = await ensureCatalog(request, tag);
  const quoteCatalog = await ensureCatalog(request, `${tag}-quote`);
  const customerId = await createCustomer(request, customerEmail);
  quote = await createQuote(request, customerId, quoteCatalog);
  const recSub = await createSubscription(request, customerId, catalog);
  recInvoiceNumber = recSub.invoice_number;
  recInvoiceTotal = recSub.invoice_total;

  // A second, pricier plan (own product) for the plan-change test.
  const targetProduct = (await (
    await request.post(`${API}/products`, {
      headers: API_ORIGIN_HEADERS,
      data: { name: `E2E Max Suite ${tag}` },
    })
  ).json()) as { id: string };
  const targetPlan = (await (
    await request.post(`${API}/products/${targetProduct.id}/plans`, {
      headers: API_ORIGIN_HEADERS,
      data: {
        name: `E2E Max ${tag}`,
        interval_unit: "month",
        interval_count: 1,
      },
    })
  ).json()) as { id: string };
  await request.patch(`${API}/plans/${targetPlan.id}`, {
    headers: API_ORIGIN_HEADERS,
    data: { status: "active" },
  });
  await request.post(`${API}/plans/${targetPlan.id}/prices`, {
    headers: API_ORIGIN_HEADERS,
    data: { currency: "INR", unit_amount_minor: 149_900 },
  });
  targetPlanId = targetPlan.id;
  // Phase 56 guard: a customer cannot hold two live subscriptions on the
  // same plan, so the plan-change subject starts on its own plan.
  const changeCatalog = await ensureCatalog(request, `${tag}-change`);
  changeSub = await createSubscription(request, customerId, changeCatalog);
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
  await expect(page.getByText("Product margins")).toBeVisible();
  await expect(page.getByText("Monthly gross margin")).toBeVisible();
});

test("admin catalog lists the products created this run", async ({ page }) => {
  await page.goto("/login");
  await page.getByLabel("Email").fill(ADMIN_EMAIL);
  await page.getByLabel("Password").fill("Str0ng!Pass");
  await page.getByRole("button", { name: "Log in" }).click();
  await page.getByRole("link", { name: "Catalog" }).click();

  // The list is paginated newest-first (the demo DB keeps every E2E run's
  // products), so this run's product is always on the first page. The name
  // appears in both the plan rows and the variant selector, so match the
  // first product cell rather than a page-wide text match.
  await expect(
    page.getByRole("cell", { name: `E2E Suite ${tag}`, exact: true }).first(),
  ).toBeVisible();
  // Pagination footer: the range depends on how many products this database
  // holds, so assert its shape rather than a fixed demo-scale count.
  await expect(page.getByText(/Showing products 1[–-]\d+/)).toBeVisible();
});

test("admin sends and accepts a quote from the quotes page", async ({ page }) => {
  await page.goto("/login");
  await page.getByLabel("Email").fill(ADMIN_EMAIL);
  await page.getByLabel("Password").fill("Str0ng!Pass");
  await page.getByRole("button", { name: "Log in" }).click();
  await page.getByRole("link", { name: "Quotes" }).click();

  const row = page.locator("tr", {
    has: page.getByText(quote.quote_number),
  });
  await expect(row).toBeVisible();
  await row.getByRole("button", { name: "Send" }).click();
  await expect(row.getByText("Sent", { exact: true })).toBeVisible();
  await row.getByRole("button", { name: "Accept" }).click();
  await expect(row.getByText("Accepted", { exact: true })).toBeVisible();
});

test("admin previews and applies a prorated plan change", async ({ page }) => {
  await page.goto("/login");
  await page.getByLabel("Email").fill(ADMIN_EMAIL);
  await page.getByLabel("Password").fill("Str0ng!Pass");
  await page.getByRole("button", { name: "Log in" }).click();
  await page.getByRole("link", { name: "Subscriptions" }).click();

  const row = page.locator("tr", {
    has: page.getByText(changeSub.subscription_number),
  });
  await expect(row).toBeVisible();
  await row.getByRole("button", { name: "Change plan" }).click();

  await page.locator("#change-plan-select").selectOption(targetPlanId);
  await page.getByRole("button", { name: "Preview change" }).click();

  // The preview must show both numbers before anything commits.
  await expect(page.getByText("Charge today")).toBeVisible();
  await expect(page.getByText("Next invoice")).toBeVisible();
  await expect(
    page.getByText(/The new plan value for that time is/),
  ).toBeVisible();

  await page.getByRole("button", { name: "Confirm change" }).click();
  await expect(page.getByText(/Plan changed\. Invoice INV-/)).toBeVisible();
  await expect(row.getByText(/1,499\.00/)).toBeVisible();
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

test("admin opens Customer 360 and sees real billing history", async ({ page }) => {
  await page.goto("/login");
  await page.getByLabel("Email").fill(ADMIN_EMAIL);
  await page.getByLabel("Password").fill("Str0ng!Pass");
  await page.getByRole("button", { name: "Log in" }).click();
  await page.getByRole("link", { name: "Users" }).click();

  // Search first: a seeded database holds far more users than one page.
  await page.getByLabel("Search").fill(customerEmail);
  await page.getByRole("button", { name: "Search" }).click();

  const customerRow = page.locator("tr", { hasText: customerEmail });
  await expect(customerRow).toBeVisible();
  await customerRow.getByRole("link", { name: "View 360" }).click();

  await expect(page).toHaveURL(/\/admin\/customers\/[0-9a-f-]{36}$/);
  await expect(
    page.getByRole("heading", { name: /Customer 360 — E2E Customer/ }),
  ).toBeVisible();
  await expect(page.getByText("Open balance")).toBeVisible();
  await expect(page.getByText("Paid to date")).toBeVisible();

  // The subscription and its first invoice are real rows, not placeholders.
  await expect(page.getByText(new RegExp(recInvoiceNumber)).first()).toBeVisible();
  await expect(page.getByText("E2E Suite " + tag).first()).toBeVisible();

  await page.getByRole("link", { name: "Back to users" }).click();
  await expect(page).toHaveURL(/\/admin\/users$/);
});
