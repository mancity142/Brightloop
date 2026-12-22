import { createHmac, randomBytes } from "node:crypto";

import { expect, type APIRequestContext } from "@playwright/test";

// Dedicated E2E ports (DECISIONS-025): never the developer's :8000/:5173
// servers and never the container demo stack.
export const API = "http://localhost:8010/api/v1";
export const WEBHOOK_URL = "http://localhost:8010/webhooks/mock";
export const PASSWORD = "Str0ng!Pass";

/** Origin the E2E backend allows for cookie-authenticated API calls. */
export const E2E_ORIGIN = "http://localhost:5174";

/**
 * Direct API calls from Playwright's request context are not browser fetches,
 * so they must name an Origin themselves: Sprint 4 rejects cookie-
 * authenticated unsafe requests with neither Origin nor Referer.
 */
export const API_ORIGIN_HEADERS = { Origin: E2E_ORIGIN };

// Webhook secret used by the dev/test backend (see backend .env.example).
const DEV_WEBHOOK_SECRET = "dev-only-webhook-secret-0123456789abcdef";

// Admin account the dev/seed database is expected to provide
// (overridable; see docs/E2E.md).
export const ADMIN_EMAIL =
  process.env.E2E_ADMIN_EMAIL ?? "seed-admin@example.com";

/** Unique-per-run suffix so reruns never collide on unique columns. */
export function runId(): string {
  return randomBytes(4).toString("hex");
}

/** Login through the API; cookies land on the request context. */
export async function apiLogin(
  request: APIRequestContext,
  email: string,
  password: string = PASSWORD,
): Promise<void> {
  const resp = await request.post(`${API}/auth/login`, {
    headers: API_ORIGIN_HEADERS,
    data: { email, password },
  });
  expect(resp.status(), `login failed for ${email}: ${await resp.text()}`).toBe(200);
}

export async function registerCustomer(
  request: APIRequestContext,
  email: string,
): Promise<void> {
  const resp = await request.post(`${API}/auth/register`, {
    headers: API_ORIGIN_HEADERS,
    data: { email, password: PASSWORD, full_name: "E2E Customer" },
  });
  expect(
    resp.status(),
    `register failed for ${email}: ${await resp.text()}`,
  ).toBe(201);
}

/** Create a customer account as admin; returns the user id. */
export async function createCustomer(
  request: APIRequestContext,
  email: string,
): Promise<string> {
  const resp = await request.post(`${API}/admin/users`, {
    headers: API_ORIGIN_HEADERS,
    data: { email, password: PASSWORD, full_name: "E2E Customer", role: "customer" },
  });
  const user = (await resp.json()) as { id?: string };
  expect(resp.status(), await resp.text()).toBe(201);
  if (!user.id) throw new Error("user creation returned no id");
  return user.id;
}

export interface CatalogRef {
  product_id: string;
  plan_id: string;
  price_id: string;
}

/** Create a minimal active catalog entry (INR monthly price). */
export async function ensureCatalog(
  request: APIRequestContext,
  tag: string,
): Promise<CatalogRef> {
  const product = (await (
    await request.post(`${API}/products`, {
      headers: API_ORIGIN_HEADERS,
      data: { name: `E2E Suite ${tag}` },
    })
  ).json()) as { id: string };
  const plan = (await (
    await request.post(`${API}/products/${product.id}/plans`, {
      headers: API_ORIGIN_HEADERS,
      data: { name: `E2E Pro ${tag}`, interval_unit: "month", interval_count: 1 },
    })
  ).json()) as { id: string };
  const activate = await request.patch(`${API}/plans/${plan.id}`, {
    headers: API_ORIGIN_HEADERS,
    data: { status: "active" },
  });
  expect(activate.status(), await activate.text()).toBe(200);
  const price = (await (
    await request.post(`${API}/plans/${plan.id}/prices`, {
      headers: API_ORIGIN_HEADERS,
      data: { currency: "INR", unit_amount_minor: 99_900 },
    })
  ).json()) as { id: string };
  return { product_id: product.id, plan_id: plan.id, price_id: price.id };
}

export interface SubscriptionRef {
  subscription_id: string;
  subscription_number: string;
  invoice_id: string;
  invoice_number: string;
  invoice_total: number;
}

/** Create a subscription; the billing engine issues invoice #1 (prepaid). */
export async function createSubscription(
  request: APIRequestContext,
  customer_id: string,
  catalog: CatalogRef,
): Promise<SubscriptionRef> {
  const resp = await request.post(`${API}/subscriptions`, {
    headers: API_ORIGIN_HEADERS,
    data: {
      customer_id,
      plan_id: catalog.plan_id,
      price_id: catalog.price_id,
      quantity: 1,
    },
  });
  const sub = (await resp.json()) as { id: string; number: string | null };
  expect(resp.status(), await resp.text()).toBe(201);
  const invoices = (await (
    await request.get(`${API}/invoices`, {
      params: { subscription_id: sub.id },
    })
  ).json()) as Array<{
    id: string;
    number: string;
    total_minor: number;
    status: string;
  }>;
  expect(invoices.length).toBeGreaterThanOrEqual(1);
  const invoice = invoices[0];
  return {
    subscription_id: sub.id,
    subscription_number: sub.number ?? sub.id,
    invoice_id: invoice.id,
    invoice_number: invoice.number,
    invoice_total: invoice.total_minor,
  };
}

export interface QuoteRef {
  quote_id: string;
  quote_number: string;
  total_minor: number;
}

/** Create a draft quote for a customer (admin session required). */
export async function createQuote(
  request: APIRequestContext,
  customer_id: string,
  catalog: CatalogRef,
): Promise<QuoteRef> {
  const resp = await request.post(`${API}/quotes`, {
    headers: API_ORIGIN_HEADERS,
    data: {
      customer_id,
      plan_id: catalog.plan_id,
      price_id: catalog.price_id,
      quantity: 2,
    },
  });
  const quote = (await resp.json()) as {
    id: string;
    number: string | null;
    total_minor: number;
  };
  expect(resp.status(), await resp.text()).toBe(201);
  return {
    quote_id: quote.id,
    quote_number: quote.number ?? quote.id,
    total_minor: quote.total_minor,
  };
}

/**
 * HMAC-SHA256 hex of ``"<timestamp>.<body>"``, matching the backend's
 * timestamped webhook contract (Phase 76).
 */
export function sign(body: string, timestamp: string): string {
  return createHmac("sha256", DEV_WEBHOOK_SECRET)
    .update(`${timestamp}.${body}`)
    .digest("hex");
}

/** Complete a pending mock payment through the signed webhook. */
export async function completeMockPayment(
  request: APIRequestContext,
  gatewayPaymentId: string,
  amountMinor: number,
): Promise<void> {
  const body = JSON.stringify({
    gateway_payment_id: gatewayPaymentId,
    amount_minor: amountMinor,
    status: "succeeded",
  });
  const timestamp = Math.floor(Date.now() / 1000).toString();
  const resp = await request.post(WEBHOOK_URL, {
    headers: {
      ...API_ORIGIN_HEADERS,
      "X-Signature": sign(body, timestamp),
      "X-Webhook-Timestamp": timestamp,
      "Content-Type": "application/json",
    },
    data: body,
  });
  expect(resp.status(), await resp.text()).toBe(200);
}
