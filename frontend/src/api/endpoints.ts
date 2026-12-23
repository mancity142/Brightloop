/** Typed endpoint wrappers - one place that knows the API surface. */

import { api } from "./client";
import type {
  AlertListPage,
  AnalyticsSnapshot,
  AnomalyReport,
  ArAgingReport,
  AuditLogPage,
  AvailablePlan,
  BankStatement,
  CancellationFeedback,
  CancellationRequest,
  CheckoutResponse,
  ChurnEvaluation,
  ChurnEvaluationRun,
  ChurnEvaluationRunDetail,
  ChurnModelArtifact,
  ChurnModelDeactivation,
  ChurnModelStatus,
  ChurnPromotionDecision,
  ChurnRiskReport,
  CohortReport,
  CopilotActionProposal,
  CopilotAnswer,
  CustomerOverview,
  DeclineRecoveryReport,
  Discount,
  ErasureResult,
  ForecastReport,
  Invoice,
  MarginReport,
  MrrMovementReport,
  OverdueInvoice,
  Payment,
  PaymentMethod,
  PaymentMethodAttach,
  PaymentMethodConfig,
  Plan,
  PlanChangePreview,
  PlanChangeRequest,
  PlanChangeResult,
  Price,
  Product,
  ProductVariant,
  Quote,
  QuoteTemplate,
  Refund,
  RevenueRecognitionReport,
  SavedPaymentMethod,
  StockMovement,
  Subscription,
  TaxRate,
  UsageEstimate,
  UsagePrice,
  User,
  VariantStock,
} from "./types";

/** Drop empty filter values before they reach the query string. */
function compactQuery(
  filters: Record<string, string | number | undefined>,
): Record<string, string | number> {
  const query: Record<string, string | number> = {};
  for (const [key, value] of Object.entries(filters)) {
    if (value !== undefined && value !== "") query[key] = value;
  }
  return query;
}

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
  createProduct: (body: {
    name: string;
    description?: string | null;
    cost_price_minor?: number;
  }) => api.post<Product>("/products", body),
  updateProduct: (
    productId: string,
    body: {
      name?: string;
      description?: string | null;
      cost_price_minor?: number;
      is_archived?: boolean;
    },
  ) => api.patch<Product>(`/products/${productId}`, body),
  listPlans: (productId: string) => api.get<Plan[]>(`/products/${productId}/plans`),
  createPlan: (
    productId: string,
    body: {
      name: string;
      description?: string | null;
      interval_unit: Plan["interval_unit"];
      interval_count?: number;
      trial_days?: number;
      minimum_quantity?: number;
      valid_from?: string | null;
      valid_to?: string | null;
      auto_close_on_end?: boolean;
    },
  ) => api.post<Plan>(`/products/${productId}/plans`, body),
  updatePlan: (
    planId: string,
    body: {
      name?: string;
      description?: string | null;
      trial_days?: number;
      minimum_quantity?: number;
      valid_from?: string | null;
      valid_to?: string | null;
      clear_valid_from?: boolean;
      clear_valid_to?: boolean;
      auto_close_on_end?: boolean;
      status?: Plan["status"];
    },
  ) => api.patch<Plan>(`/plans/${planId}`, body),
  listVariants: (productId: string) =>
    api.get<ProductVariant[]>(`/products/${productId}/variants`),
  createVariant: (
    productId: string,
    body: {
      name: string;
      attribute_name?: string | null;
      attribute_value?: string | null;
      price_adjustment_minor?: number;
      seats_per_unit?: number;
      track_inventory?: boolean;
      stock_on_hand?: number;
      is_active?: boolean;
    },
  ) => api.post<ProductVariant>(`/products/${productId}/variants`, body),
  updateVariant: (
    variantId: string,
    body: {
      name?: string;
      attribute_name?: string | null;
      attribute_value?: string | null;
      price_adjustment_minor?: number;
      seats_per_unit?: number;
      track_inventory?: boolean;
      is_active?: boolean;
    },
  ) => api.patch<ProductVariant>(`/variants/${variantId}`, body),
  getVariantStock: (variantId: string) =>
    api.get<VariantStock>(`/variants/${variantId}/stock`),
  listVariantStockMovements: (variantId: string, limit = 50) =>
    api.getWithQuery<StockMovement[]>(
      `/variants/${variantId}/stock-movements`,
      { limit },
    ),
  adjustVariantStock: (
    variantId: string,
    body: {
      delta: number;
      reason: "restock" | "correction" | "write_off";
      note?: string | null;
    },
  ) =>
    api.post<VariantStock>(
      `/variants/${variantId}/stock-adjustments`,
      body,
    ),
  listPrices: (planId: string) => api.get<Price[]>(`/plans/${planId}/prices`),
  listUsagePrices: (planId: string) =>
    api.get<UsagePrice[]>(`/plans/${planId}/usage-prices`),
  createUsagePrice: (
    planId: string,
    body: {
      currency: string;
      metric_key: string;
      unit_amount_minor: number;
      included_quantity: number;
    },
  ) => api.post<UsagePrice>(`/plans/${planId}/usage-prices`, body),
  archiveUsagePrice: (usagePriceId: string) =>
    api.post<UsagePrice>(`/usage-prices/${usagePriceId}/archive`),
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
  get: (quoteId: string) => api.get<Quote>(`/quotes/${quoteId}`),
  create: (body: {
    customer_id: string;
    plan_id: string;
    price_id: string;
    quantity?: number;
    discount_id?: string | null;
    tax_rate_id?: string | null;
    variant_id?: string | null;
    template_id?: string | null;
    payment_terms_days?: number | null;
    expires_in_days?: number;
    notes?: string | null;
    line_items?: {
      product_id: string;
      variant_id?: string | null;
      description?: string | null;
      quantity?: number;
      unit_amount_minor?: number;
      tax_rate_id?: string | null;
    }[];
  }) => api.post<Quote>("/quotes", body),
  send: (quoteId: string) => api.post<Quote>(`/quotes/${quoteId}/send`),
  accept: (quoteId: string) => api.post<Quote>(`/quotes/${quoteId}/accept`),
  decline: (quoteId: string) => api.post<Quote>(`/quotes/${quoteId}/decline`),
  listTemplates: () => api.get<QuoteTemplate[]>("/quotes/templates"),
  createTemplate: (body: {
    name: string;
    description?: string | null;
    default_plan_id?: string | null;
    default_validity_days?: number;
    default_payment_terms_days?: number | null;
    is_active?: boolean;
    line_items?: {
      product_id: string;
      variant_id?: string | null;
      description: string;
      quantity?: number;
      unit_amount_minor: number;
      tax_rate_id?: string | null;
      position?: number;
    }[];
  }) => api.post<QuoteTemplate>("/quotes/templates", body),
};

export const subscriptionsApi = {
  list: () => api.get<Subscription[]>("/subscriptions"),
  cancel: (
    id: string,
    options?: { reason?: string | null; at_period_end?: boolean },
  ) =>
    api.post<Subscription>(`/subscriptions/${id}/cancel`, {
      reason: options?.reason ?? null,
      at_period_end: options?.at_period_end ?? false,
    }),
  /** Self-serve cancellation with a reason and an optional save offer. */
  cancellation: (id: string, body: CancellationRequest) =>
    api.post<CancellationFeedback>(`/subscriptions/${id}/cancellation`, body),
  cancellationFeedback: (id: string) =>
    api.get<CancellationFeedback[]>(
      `/subscriptions/${id}/cancellation-feedback`,
    ),
  pause: (id: string) => api.post<Subscription>(`/subscriptions/${id}/pause`),
  resume: (id: string) => api.post<Subscription>(`/subscriptions/${id}/resume`),
  undoCancel: (id: string) =>
    api.post<Subscription>(`/subscriptions/${id}/undo-cancel`),
  previewPlanChange: (id: string, body: PlanChangeRequest) =>
    api.post<PlanChangePreview>(`/subscriptions/${id}/plan-change/preview`, body),
  changePlan: (id: string, body: PlanChangeRequest) =>
    api.post<PlanChangeResult>(`/subscriptions/${id}/plan-change`, body),
};

export const usageApi = {
  /** Not-yet-invoiced metered usage for the current period. */
  estimate: (subscriptionId: string) =>
    api.get<UsageEstimate>(`/subscriptions/${subscriptionId}/usage/estimate`),
};

export const invoicesApi = {
  list: (
    filters: {
      customer_id?: string;
      subscription_id?: string;
      invoice_status?: Invoice["status"];
      start_date?: string;
      end_date?: string;
    } = {},
  ) => {
    const query: Record<string, string | number> = {};
    for (const [key, value] of Object.entries(filters)) {
      if (value !== undefined && value !== "") query[key] = value;
    }
    return api.getWithQuery<Invoice[]>("/invoices", query);
  },
  send: (invoiceId: string) =>
    api.post<Invoice>(`/invoices/${invoiceId}/send`),
  void: (invoiceId: string) => api.post<Invoice>(`/invoices/${invoiceId}/void`),
  pdf: (invoiceId: string) =>
    api.downloadFile(`/invoices/${invoiceId}/pdf`),
  recordManualPayment: (
    invoiceId: string,
    amountMinor: number,
    note: string | null,
    paymentMethod: PaymentMethod = "bank_transfer",
    paymentDate: string | null = null,
  ) =>
    api.post<Payment>(`/invoices/${invoiceId}/payments`, {
      amount_minor: amountMinor,
      note,
      payment_method: paymentMethod,
      payment_date: paymentDate,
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
  creditNotePdf: (refundId: string) =>
    api.downloadFile(`/refunds/${refundId}/credit-note.pdf`),
};

export const paymentsApi = {
  list: () => api.get<Payment[]>("/payments"),
  // Omit the gateway to use the backend's configured default. Production
  // rejects mock/chaos, so the UI must not hardcode a sandbox gateway.
  checkout: (
    invoiceId: string,
    gateway?: "mock" | "chaos" | "razorpay" | "stripe",
  ) =>
    api.post<CheckoutResponse>(
      `/invoices/${invoiceId}/pay`,
      gateway ? { gateway } : {},
    ),
};

/** Saved, tokenized payment methods (Sprint 3). The gateway token is only
 * sent when attaching; the API never returns it. */
export const paymentMethodsApi = {
  /** Whether the portal renders Stripe Elements (publishable key + secret
   * key configured server-side) or the token-paste fallback. */
  config: () => api.get<PaymentMethodConfig>("/payment-methods/config"),
  list: (options: { customerId?: string; includeRemoved?: boolean } = {}) =>
    api.getWithQuery<SavedPaymentMethod[]>("/payment-methods", {
      ...(options.customerId ? { customer_id: options.customerId } : {}),
      ...(options.includeRemoved ? { include_removed: "true" } : {}),
    }),
  attach: (body: PaymentMethodAttach) =>
    api.post<SavedPaymentMethod>("/payment-methods", body),
  setDefault: (methodId: string) =>
    api.post<SavedPaymentMethod>(`/payment-methods/${methodId}/default`),
  remove: (methodId: string) =>
    api.delete<SavedPaymentMethod>(`/payment-methods/${methodId}`),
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

/** Admin reporting: snapshot window/currency filters plus AR ageing and the
 * overdue worklist with a CSV export (Sprint 2). */
export const analyticsApi = {
  snapshot: (
    filters: {
      start_date?: string;
      end_date?: string;
      currency?: string;
    } = {},
  ) => {
    const query: Record<string, string | number> = {};
    for (const [key, value] of Object.entries(filters)) {
      if (value !== undefined && value !== "") query[key] = value;
    }
    return api.getWithQuery<AnalyticsSnapshot>("/admin/analytics", query);
  },
  arAging: (currency?: string) =>
    currency === undefined || currency === ""
      ? api.get<ArAgingReport>("/admin/analytics/ar-aging")
      : api.getWithQuery<ArAgingReport>("/admin/analytics/ar-aging", {
          currency,
        }),
  margins: (currency?: string) =>
    currency === undefined || currency === ""
      ? api.get<MarginReport>("/admin/analytics/margins")
      : api.getWithQuery<MarginReport>("/admin/analytics/margins", {
          currency,
        }),
  overdue: (currency?: string) =>
    currency === undefined || currency === ""
      ? api.get<OverdueInvoice[]>("/admin/analytics/overdue")
      : api.getWithQuery<OverdueInvoice[]>("/admin/analytics/overdue", {
          currency,
        }),
  overdueCsv: (currency?: string) =>
    api.downloadText(
      currency === undefined || currency === ""
        ? "/admin/analytics/overdue.csv"
        : `/admin/analytics/overdue.csv?currency=${encodeURIComponent(currency)}`,
    ),
  /** MRR waterfall + ARR + NRR and logo/revenue churn for a window. */
  mrrMovement: (filters: {
    start_date?: string;
    end_date?: string;
    currency?: string;
  } = {}) =>
    api.getWithQuery<MrrMovementReport>(
      "/admin/analytics/mrr-movement",
      compactQuery(filters),
    ),
  /** Sign-up cohort logo and revenue retention matrix. */
  cohorts: (filters: { months?: number; currency?: string } = {}) =>
    api.getWithQuery<CohortReport>(
      "/admin/analytics/cohorts",
      compactQuery(filters),
    ),
  /** Cash collected vs revenue recognized vs deferred balance. */
  revenueRecognition: (filters: {
    start_date?: string;
    end_date?: string;
    currency?: string;
  } = {}) =>
    api.getWithQuery<RevenueRecognitionReport>(
      "/admin/analytics/revenue-recognition",
      compactQuery(filters),
    ),
  revenueRecognitionCsv: (filters: {
    start_date?: string;
    end_date?: string;
    currency?: string;
  } = {}) => {
    const query = compactQuery(filters);
    const suffix = Object.keys(query).length
      ? `?${new URLSearchParams(
          Object.entries(query).map(([k, v]) => [k, String(v)]),
        ).toString()}`
      : "";
    return api.downloadText(`/admin/analytics/revenue-recognition.csv${suffix}`);
  },
};

/** Admin-only audit trail (Phase 59): keyset-paginated, newest first. */
export const auditApi = {
  list: (filters: {
    entity_type?: string;
    entity_id?: string;
    actor?: string;
    action?: string;
    source?: string;
    cursor?: string;
    limit?: number;
  } = {}) => {
    const query: Record<string, string | number> = {};
    for (const [key, value] of Object.entries(filters)) {
      if (value !== undefined && value !== "") query[key] = value;
    }
    return api.getWithQuery<AuditLogPage>("/admin/audit-logs", query);
  },
};

/** Staff/admin alert log (Sprint 4): newest-first notifications recorded by
 * the authenticated Alertmanager webhook receiver. Read-only. */
export const alertsApi = {
  list: (filters: {
    status?: "firing" | "resolved" | "";
    alertname?: string;
    limit?: number;
    offset?: number;
  } = {}) => {
    const query: Record<string, string | number> = {};
    for (const [key, value] of Object.entries(filters)) {
      if (value !== undefined && value !== "") query[key] = value;
    }
    return api.getWithQuery<AlertListPage>("/admin/alerts", query);
  },
};

/** Billing Intelligence (Phase 62): staff/admin reads and the read-only
 * copilot. The copilot endpoint answers from committed figures only. */
export const intelligenceApi = {
  anomalies: () => api.get<AnomalyReport>("/admin/anomalies"),
  forecast: () => api.get<ForecastReport>("/admin/forecast"),
  churnRisk: () => api.get<ChurnRiskReport>("/admin/churn-risk"),
  churnEvaluation: () =>
    api.get<ChurnEvaluation>("/admin/churn-risk/evaluation"),
  persistChurnEvaluation: () =>
    api.post<ChurnEvaluationRunDetail>("/admin/churn-risk/evaluation/runs"),
  churnEvaluationRuns: () =>
    api.get<ChurnEvaluationRun[]>("/admin/churn-risk/evaluation/runs"),
  reviewChurnEvaluationRun: (
    runId: string,
    decision: ChurnPromotionDecision,
    note: string | null,
  ) =>
    api.post<ChurnEvaluationRunDetail>(
      `/admin/churn-risk/evaluation/runs/${runId}/review`,
      { decision, note },
    ),
  amendChurnEvaluationRunReview: (
    runId: string,
    decision: ChurnPromotionDecision,
    note: string | null,
  ) =>
    api.post<ChurnEvaluationRunDetail>(
      `/admin/churn-risk/evaluation/runs/${runId}/review/amendments`,
      { decision, note },
    ),
  churnModelStatus: (windowDays = 30) =>
    api.getWithQuery<ChurnModelStatus>(
      "/admin/churn-risk/model",
      compactQuery({ window_days: windowDays }),
    ),
  churnModels: (limit = 50) =>
    api.getWithQuery<ChurnModelArtifact[]>(
      "/admin/churn-risk/models",
      compactQuery({ limit }),
    ),
  activateChurnEvaluationRun: (runId: string) =>
    api.post<ChurnModelArtifact>(
      `/admin/churn-risk/evaluation/runs/${runId}/activate`,
    ),
  reactivateChurnModel: (artifactId: string) =>
    api.post<ChurnModelArtifact>(
      `/admin/churn-risk/models/${artifactId}/activate`,
    ),
  deactivateChurnModel: () =>
    api.post<ChurnModelDeactivation>("/admin/churn-risk/model/deactivate"),
  declineRecovery: () =>
    api.get<DeclineRecoveryReport>("/admin/payments/decline-recovery"),
  ask: (question: string) =>
    api.post<CopilotAnswer>("/admin/copilot/ask", { question }),
  listActions: () =>
    api.get<CopilotActionProposal[]>("/admin/copilot/actions"),
  proposeAction: (
    action: CopilotActionProposal["action"],
    subscriptionId: string,
  ) =>
    api.post<CopilotActionProposal>("/admin/copilot/actions/propose", {
      action,
      arguments: { subscription_id: subscriptionId },
    }),
  confirmAction: (proposalId: string) =>
    api.post<CopilotActionProposal>(
      `/admin/copilot/actions/${proposalId}/confirm`,
    ),
  cancelAction: (proposalId: string) =>
    api.post<CopilotActionProposal>(
      `/admin/copilot/actions/${proposalId}/cancel`,
    ),
};
