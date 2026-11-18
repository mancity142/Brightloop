/** Typed endpoint wrappers - one place that knows the API surface. */

import { api } from "./client";
import type {
  AvailablePlan,
  BankStatement,
  CheckoutResponse,
  CustomerOverview,
  Discount,
  ErasureResult,
  Invoice,
  Payment,
  Plan,
  PlanChangePreview,
  PlanChangeRequest,
  PlanChangeResult,
  Price,
  Product,
  Quote,
  Refund,
  Subscription,
  TaxRate,
  User,
} from "./types";

export const authApi = {
  me: () => api.get<User>("/auth/me"),
  login: (email: string, password: string) =>
    api.post<User>("/auth/login", { email, password }),
  logout: () => api.post<void>("/auth/logout"),
  register: (email: string, password: string, fullName: string) =>
    api.post<User>("/auth/register", { email, password, full_name: fullName }),
  forgotPassword: (email: string) =>
    api.post<{ message: string }>("/auth/forgot-password", { email }),
  resetPassword: (token: string, password: string) =>
    api.post<{ message: string }>("/auth/reset-password", { token, password }),
};

export const catalogApi = {
  listProducts: (offset = 0, limit = 50) =>
    api.getWithQuery<Product[]>("/products", { offset, limit }),
  listPlans: (productId: string) => api.get<Plan[]>(`/products/${productId}/plans`),
  listPrices: (planId: string) => api.get<Price[]>(`/plans/${planId}/prices`),
  listTaxes: () => api.get<TaxRate[]>("/taxes"),
  /** Customer-safe: active plans with a live price in one currency. */
  availablePlans: (currency: string) =>
    api.getWithQuery<AvailablePlan[]>("/catalog/plans", { currency }),
};

export const discountsApi = {
  list: () => api.get<Discount[]>("/discounts"),
};

export const quotesApi = {
  list: () => api.get<Quote[]>("/quotes"),
  send: (quoteId: string) => api.post<Quote>(`/quotes/${quoteId}/send`),
  accept: (quoteId: string) => api.post<Quote>(`/quotes/${quoteId}/accept`),
  decline: (quoteId: string) => api.post<Quote>(`/quotes/${quoteId}/decline`),
};

export const subscriptionsApi = {
  list: () => api.get<Subscription[]>("/subscriptions"),
  cancel: (id: string) => api.post<Subscription>(`/subscriptions/${id}/cancel`),
  pause: (id: string) => api.post<Subscription>(`/subscriptions/${id}/pause`),
  resume: (id: string) => api.post<Subscription>(`/subscriptions/${id}/resume`),
  previewPlanChange: (id: string, body: PlanChangeRequest) =>
    api.post<PlanChangePreview>(`/subscriptions/${id}/plan-change/preview`, body),
  changePlan: (id: string, body: PlanChangeRequest) =>
    api.post<PlanChangeResult>(`/subscriptions/${id}/plan-change`, body),
};

export const invoicesApi = {
  list: () => api.get<Invoice[]>("/invoices"),
  void: (invoiceId: string) => api.post<Invoice>(`/invoices/${invoiceId}/void`),
  recordManualPayment: (invoiceId: string, amountMinor: number, note: string | null) =>
    api.post<Payment>(`/invoices/${invoiceId}/payments`, {
      amount_minor: amountMinor,
      note,
    }),
  recordRefund: (
    invoiceId: string,
    amountMinor: number,
    reason: string | null,
  ) =>
    api.post<Refund[]>(`/invoices/${invoiceId}/refunds`, {
      amount_minor: amountMinor,
      reason,
    }),
  listRefunds: (invoiceId: string) =>
    api.get<Refund[]>(`/invoices/${invoiceId}/refunds`),
};

export const paymentsApi = {
  list: () => api.get<Payment[]>("/payments"),
  checkout: (invoiceId: string, gateway: "mock" | "razorpay" | "stripe") =>
    api.post<CheckoutResponse>(`/invoices/${invoiceId}/pay`, { gateway }),
};

export const reconciliationApi = {
  importStatement: (filename: string, content: string) =>
    api.post<BankStatement>("/reconciliation/statements", {
      filename,
      content,
    }),
  listStatements: () => api.get<BankStatement[]>("/reconciliation/statements"),
};

/** Admin data-subject tooling (Stage E Phase 32): the UI for the
 * Phase 28 GDPR endpoints. List is admin-only server-side. Self-service
 * endpoints (Phase 34) serve the authenticated user's own data. */
export const gdprApi = {
  listUsers: (offset = 0, limit = 100, q?: string) =>
    api.getWithQuery<User[]>(
      "/admin/users",
      q ? { offset, limit, q } : { offset, limit },
    ),
  exportUser: (userId: string) =>
    api.downloadText(`/admin/users/${userId}/export`),
  eraseUser: (userId: string) =>
    api.post<ErasureResult>(`/admin/users/${userId}/erasure`),
  exportMyData: () => api.downloadText("/me/export"),
  eraseMyData: () => api.post<ErasureResult>("/me/erasure"),
};

/** Customer 360 (Phase 46): one read-only aggregate per customer. */
export const customersApi = {
  overview: (customerId: string) =>
    api.get<CustomerOverview>(`/admin/customers/${customerId}/overview`),
};
