import { expect, test, type APIRequestContext } from "@playwright/test";

import {
  ADMIN_EMAIL,
  API,
  API_ORIGIN_HEADERS,
  apiLogin,
  completeMockPayment,
  createCustomer,
  createSubscription,
  ensureCatalog,
  runId,
} from "./helpers";

let tag: string;
let customerEmail: string;
let invoiceNumber: string;
let invoiceTotal: number;
let manualInvoiceNumber: string;
let manualInvoiceTotal: number;
let refundInvoiceNumber: string;
let refundInvoiceTotal: number;
let subscriptionNumber: string;
let planChangeSubId: string;
let upgradePlanId: string;

test.beforeAll(async ({ request }: { request: APIRequestContext }) => {
  tag = runId();
  customerEmail = `e2e-billing-${tag}@example.com`;
  await apiLogin(request, ADMIN_EMAIL);
  // Phase 56 added a one-live-subscription-per-customer-per-plan guard, so
  // each subscription in this spec needs its own plan (distinct catalogs).
  const catalogA = await ensureCatalog(request, `${tag}-a`);
  const catalogB = await ensureCatalog(request, `${tag}-b`);
  const catalogC = await ensureCatalog(request, `${tag}-c`);
  const catalogD = await ensureCatalog(request, `${tag}-d`);
  const customerId = await createCustomer(request, customerEmail);
  const first = await createSubscription(request, customerId, catalogA);
  const second = await createSubscription(request, customerId, catalogB);
  const third = await createSubscription(request, customerId, catalogC);
  const fourth = await createSubscription(request, customerId, catalogD);
  subscriptionNumber = first.subscription_number;
  invoiceNumber = first.invoice_number;
  invoiceTotal = first.invoice_total;
  manualInvoiceNumber = second.invoice_number;
  manualInvoiceTotal = second.invoice_total;
  refundInvoiceNumber = third.invoice_number;
  refundInvoiceTotal = third.invoice_total;
  planChangeSubId = fourth.subscription_id;

  // A pricier plan for the self-service upgrade test.
  const upgradeProduct = (await (
    await request.post(`${API}/products`, {
      headers: API_ORIGIN_HEADERS,
      data: { name: `E2E Upgrade Suite ${tag}` },
    })
  ).json()) as { id: string };
  const upgradePlan = (await (
    await request.post(`${API}/products/${upgradeProduct.id}/plans`, {
      headers: API_ORIGIN_HEADERS,
      data: { name: `E2E Scale ${tag}`, interval_unit: "month", interval_count: 1 },
    })
  ).json()) as { id: string };
  await request.patch(`${API}/plans/${upgradePlan.id}`, {
    headers: API_ORIGIN_HEADERS,
    data: { status: "active" },
  });
  await request.post(`${API}/plans/${upgradePlan.id}/prices`, {
    headers: API_ORIGIN_HEADERS,
    data: { currency: "INR", unit_amount_minor: 149_900 },
  });
  upgradePlanId = upgradePlan.id;
});

test("customer pays an open invoice through mock checkout + webhook", async ({
  page,
}) => {
  await page.goto("/login");
  await page.getByLabel("Email").fill(customerEmail);
  await page.getByLabel("Password").fill("Str0ng!Pass");
  await page.getByRole("button", { name: "Log in" }).click();
  await page.getByRole("link", { name: "My invoices" }).click();

  const row = page.locator("tr", { has: page.getByText(invoiceNumber) });
  await expect(row).toBeVisible();
  await expect(row.getByText("Open", { exact: true })).toBeVisible();

  await row.getByRole("button", { name: "Pay now" }).click();
  await expect(page.getByText(/Payment started \(ref mockpay_/)).toBeVisible();
  await expect(row.getByText("Open", { exact: true })).toBeVisible();

  // Extract the gateway reference from the notice and complete the payment
  // the way the real gateway would: a signed webhook call.
  const notice = await page.getByText(/Payment started \(ref mockpay_/).textContent();
  const ref = notice?.match(/ref (mockpay_[A-Za-z0-9]+)\)\./)?.[1];
  expect(ref, "checkout notice should contain the gateway ref").toBeTruthy();
  await completeMockPayment(page.request, ref as string, invoiceTotal);

  await page.reload();
  const paidRow = page.locator("tr", { has: page.getByText(invoiceNumber) });
  await expect(paidRow.getByText("Paid", { exact: true })).toBeVisible();
});

test("admin pauses and resumes a subscription", async ({ page }) => {
  await page.goto("/login");
  await page.getByLabel("Email").fill(ADMIN_EMAIL);
  await page.getByLabel("Password").fill("Str0ng!Pass");
  await page.getByRole("button", { name: "Log in" }).click();
  await page.getByRole("link", { name: "Subscriptions" }).click();

  const row = page.locator("tr", { has: page.getByText(subscriptionNumber) });
  await expect(row).toBeVisible();
  await row.getByRole("button", { name: "Pause" }).click();
  await expect(row.getByText("Paused", { exact: true })).toBeVisible();
  await row.getByRole("button", { name: "Resume" }).click();
  await expect(row.getByText("Active", { exact: true })).toBeVisible();
});

test("customer upgrades their plan from the portal", async ({ page }) => {
  await page.goto("/login");
  await page.getByLabel("Email").fill(customerEmail);
  await page.getByLabel("Password").fill("Str0ng!Pass");
  await page.getByRole("button", { name: "Log in" }).click();
  await page.getByRole("link", { name: "My subscriptions" }).click();

  const row = page.locator("tr", {
    has: page.getByText(planChangeSubId.slice(0, 8)),
  });
  await expect(row).toBeVisible();
  await row.getByRole("button", { name: "Change plan" }).click();

  await page.locator("#change-plan-select").selectOption(upgradePlanId);
  await page.getByRole("button", { name: "Preview change" }).click();
  await expect(page.getByText("Charge today")).toBeVisible();
  await expect(page.getByText("Next invoice")).toBeVisible();

  await page.getByRole("button", { name: "Confirm change" }).click();
  const toast = page.getByText(/Plan changed\. Invoice INV-/);
  await expect(toast).toBeVisible();
  const invoiceNumber = (await toast.textContent())?.match(/INV-\d+/)?.[0];
  expect(invoiceNumber, "toast should name the proration invoice").toBeTruthy();
  await expect(row.getByText(/1,499\.00/)).toBeVisible();

  // The proration invoice is the customer's own open invoice.
  await page.getByRole("link", { name: "My invoices" }).click();
  await expect(
    page.locator("tr", { has: page.getByText(invoiceNumber as string) }),
  ).toBeVisible();
});

test("staff records a manual payment from the admin invoices page", async ({
  page,
}) => {
  await page.goto("/login");
  await page.getByLabel("Email").fill(ADMIN_EMAIL);
  await page.getByLabel("Password").fill("Str0ng!Pass");
  await page.getByRole("button", { name: "Log in" }).click();
  await page.getByRole("link", { name: "Invoices" }).click();

  const row = page.locator("tr", { has: page.getByText(manualInvoiceNumber) });
  await expect(row).toBeVisible();
  await row.getByPlaceholder("Amount (minor)").fill(String(manualInvoiceTotal));
  await row.getByPlaceholder("Note (optional)").fill("E2E bank transfer");
  await row.getByRole("button", { name: "Record payment" }).click();
  await expect(row.getByText("Paid", { exact: true })).toBeVisible();
});

test("staff records a partial then a full refund from the admin invoices page", async ({
  page,
}) => {
  await page.goto("/login");
  await page.getByLabel("Email").fill(ADMIN_EMAIL);
  await page.getByLabel("Password").fill("Str0ng!Pass");
  await page.getByRole("button", { name: "Log in" }).click();
  await page.getByRole("link", { name: "Invoices" }).click();

  const row = page.locator("tr", { has: page.getByText(refundInvoiceNumber) });
  await expect(row).toBeVisible();

  // Make it paid first (manual payment), then refund a part of it.
  await row.getByPlaceholder("Amount (minor)").fill(String(refundInvoiceTotal));
  await row.getByPlaceholder("Note (optional)").fill("E2E refund setup");
  await row.getByRole("button", { name: "Record payment" }).click();
  await expect(row.getByText("Paid", { exact: true })).toBeVisible();

  await row.getByPlaceholder("Refund (minor)").fill("100");
  await row.getByPlaceholder("Reason (optional)").fill("E2E partial credit");
  await row.getByRole("button", { name: "Refund" }).click();
  await expect(row.getByText("Paid", { exact: true })).toBeVisible();
  // Wait for the partial refund to finish and clear its form before typing
  // the next amount, so the second submission can never race the first.
  await expect(row.getByPlaceholder("Refund (minor)")).toHaveValue("");

  // Full refund reopens the invoice.
  await row
    .getByPlaceholder("Refund (minor)")
    .fill(String(refundInvoiceTotal - 100));
  await row.getByPlaceholder("Reason (optional)").fill("E2E full credit");
  await row.getByRole("button", { name: "Refund" }).click();
  await expect(row.getByText("Open", { exact: true })).toBeVisible();
});
