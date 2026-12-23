/** API types mirroring the backend Pydantic response schemas (subset the UI
 * consumes). Monetary fields are integer minor units - see lib/format. */

export type Role = "admin" | "staff" | "customer";

export interface User {
  id: string;
  email: string;
  full_name: string;
  role: Role;
  is_active: boolean;
  created_at?: string;
}

/** Result of the GDPR erasure endpoint (anonymization, not deletion). */
export interface ErasureResult {
  user_id: string;
  anonymized_email: string;
  sessions_revoked: boolean;
  reset_tokens_deleted: boolean;
  note: string;
}

export interface Product {
  id: string;
  name: string;
  description: string | null;
  cost_price_minor: number;
  is_archived: boolean;
}

export interface ProductVariant {
  id: string;
  product_id: string;
  name: string;
  attribute_name: string | null;
  attribute_value: string | null;
  price_adjustment_minor: number;
  /** Seats one sold unit consumes (Phase 78 inventory dimension). */
  seats_per_unit: number;
  /** When false the variant is only a price/presentation delta. */
  track_inventory: boolean;
  stock_on_hand: number;
  is_active: boolean;
  created_at?: string;
  updated_at?: string;
}

export type StockMovementReason =
  | "initial"
  | "restock"
  | "correction"
  | "write_off";

/** One append-only stock-ledger row; the balance only changes here. */
export interface StockMovement {
  id: string;
  variant_id: string;
  delta: number;
  stock_after: number;
  reason: StockMovementReason;
  note: string | null;
  created_by_id: string | null;
  created_at: string;
}

/** Current balance plus the live seats reserved by subscriptions. */
export interface VariantStock {
  variant_id: string;
  track_inventory: boolean;
  seats_per_unit: number;
  stock_on_hand: number;
  reserved_seats: number;
  available_seats: number;
}

export interface Plan {
  id: string;
  product_id: string;
  name: string;
  description: string | null;
  status: "draft" | "active" | "archived";
  interval_unit: "day" | "week" | "month" | "year";
  interval_count: number;
  trial_days: number;
  minimum_quantity: number;
  valid_from: string | null;
  valid_to: string | null;
  auto_close_on_end: boolean;
}

export interface Price {
  id: string;
  plan_id: string;
  currency: string;
  unit_amount_minor: number;
  is_archived: boolean;
}

/** A metered price per plan/currency/metric, with a free allowance. */
export interface UsagePrice {
  id: string;
  plan_id: string;
  currency: string;
  metric_key: string;
  unit_amount_minor: number;
  included_quantity: number;
  archived_at: string | null;
  created_at: string;
}

export interface UsageEstimateLine {
  metric_key: string;
  quantity: number;
  included_quantity: number;
  billable_quantity: number;
  unit_amount_minor: number | null;
  estimated_amount_minor: number | null;
  priced: boolean;
}

export interface UsageEstimate {
  subscription_id: string;
  currency: string;
  period_start: string;
  period_end: string | null;
  as_of: string;
  lines: UsageEstimateLine[];
  estimated_subtotal_minor: number;
  unpriced_metrics: string[];
}

export interface TaxRate {
  id: string;
  name: string;
  basis_points: number;
  jurisdiction: string | null;
  is_default: boolean;
  is_active: boolean;
}

export interface Discount {
  id: string;
  code: string;
  name: string;
  type: "percent" | "fixed";
  value: number;
  currency: string | null;
  duration: "once" | "forever";
  max_redemptions: number | null;
  times_redeemed: number;
  expires_at: string | null;
  is_active: boolean;
}

export interface QuoteLineItem {
  id: string;
  product_id: string | null;
  variant_id: string | null;
  description: string;
  quantity: number;
  unit_amount_minor: number;
  tax_rate_id: string | null;
  tax_basis_points: number;
  line_subtotal_minor: number;
  discount_minor: number;
  tax_minor: number;
  line_total_minor: number;
  variant_label: string | null;
  variant_price_adjustment_minor: number;
  seats_per_unit: number;
  seats_total: number;
  position: number;
}

export interface Quote {
  id: string;
  number: string | null;
  customer_id: string;
  created_by_id: string | null;
  template_id: string | null;
  plan_id: string;
  price_id: string;
  discount_id: string | null;
  tax_rate_id: string | null;
  quantity: number;
  variant_id: string | null;
  variant_label: string | null;
  variant_price_adjustment_minor: number;
  seats_per_unit: number;
  seats_total: number;
  payment_terms_days: number | null;
  status: "draft" | "sent" | "accepted" | "declined" | "expired";
  currency: string;
  unit_amount_minor: number;
  subtotal_minor: number;
  discount_minor: number;
  tax_minor: number;
  total_minor: number;
  notes: string | null;
  expires_at: string | null;
  accepted_at: string | null;
  created_at: string;
  line_items: QuoteLineItem[];
}

export interface QuoteTemplateLineItem {
  id: string;
  product_id: string;
  variant_id: string | null;
  description: string;
  quantity: number;
  unit_amount_minor: number;
  tax_rate_id: string | null;
  position: number;
}

export interface QuoteTemplate {
  id: string;
  name: string;
  description: string | null;
  default_plan_id: string | null;
  default_validity_days: number;
  default_payment_terms_days: number | null;
  is_active: boolean;
  created_at: string;
  updated_at: string;
  line_items: QuoteTemplateLineItem[];
}

export interface Subscription {
  id: string;
  number: string | null;
  customer_id: string;
  plan_id: string;
  price_id: string;
  quantity: number;
  status:
    | "trialing"
    | "active"
    | "past_due"
    | "paused"
    | "canceled"
    | "expired";
  currency: string;
  unit_amount_minor: number;
  variant_id: string | null;
  variant_label: string | null;
  variant_price_adjustment_minor: number;
  seats_per_unit: number;
  seats_total: number;
  payment_terms_days: number | null;
  ends_at: string | null;
  current_period_start: string | null;
  current_period_end: string | null;
  trial_ends_at: string | null;
  canceled_at: string | null;
  canceled_reason: string | null;
  /** Scheduled cancellation: service continues until the paid period ends. */
  cancel_at_period_end: boolean;
  created_at: string;
}

export interface AvailablePlan {
  plan_id: string;
  plan_name: string;
  product_name: string;
  interval_unit: "day" | "week" | "month" | "year";
  interval_count: number;
  price_id: string;
  currency: string;
  unit_amount_minor: number;
}

export interface InvoiceLineItem {
  id: string;
  description: string;
  quantity: number;
  unit_amount_minor: number;
  amount_minor: number;
  metric_key: string | null;
  variant_label: string | null;
  variant_price_adjustment_minor: number;
  seats_per_unit: number;
  seats_total: number;
}

export interface Invoice {
  id: string;
  number: string;
  subscription_id: string;
  customer_id: string;
  currency: string;
  period_start: string;
  period_end: string;
  subtotal_minor: number;
  discount_minor: number;
  tax_minor: number;
  total_minor: number;
  amount_paid_minor: number;
  status: "open" | "paid" | "void";
  kind: "subscription" | "proration" | "usage";
  issued_at: string;
  due_date: string;
  paid_at: string | null;
  voided_at: string | null;
  sent_at: string | null;
  line_items: InvoiceLineItem[];
}

export interface MoneyBreakdown {
  subtotal_minor: number;
  discount_minor: number;
  tax_minor: number;
  total_minor: number;
}

export interface NextInvoicePreview {
  period_start: string;
  period_end: string;
  due_date: string;
  subtotal_minor: number;
  discount_minor: number;
  tax_minor: number;
  total_minor: number;
}

export interface PlanChangePreview {
  subscription_id: string;
  currency: string;
  effective: string;
  current_plan_id: string;
  current_price_id: string;
  current_unit_amount_minor: number;
  current_quantity: number;
  new_plan_id: string;
  new_price_id: string;
  new_unit_amount_minor: number;
  new_quantity: number;
  period_start: string;
  period_end: string;
  remaining_seconds: number;
  period_seconds: number;
  old_remaining_value_minor: number;
  new_remaining_value_minor: number;
  charge_today: MoneyBreakdown;
  credit_forfeited_minor: number;
  next_invoice: NextInvoicePreview;
}

export interface PlanChangeRequest {
  plan_id: string;
  price_id?: string;
  quantity?: number;
}

export interface PlanChangeResult {
  subscription: Subscription;
  invoice: Invoice | null;
  preview: PlanChangePreview;
}

export type PaymentMethod =
  | "bank_transfer"
  | "cash"
  | "check"
  | "wire"
  | "card"
  | "upi"
  | "other";

export interface Payment {
  id: string;
  invoice_id: string;
  customer_id: string;
  gateway: string;
  gateway_payment_id: string | null;
  amount_minor: number;
  currency: string;
  status: "pending" | "succeeded" | "failed" | "refunded" | "unapplied";
  note: string | null;
  payment_method: PaymentMethod | null;
  payment_date: string | null;
  created_at: string;
  succeeded_at: string | null;
}

export interface Refund {
  id: string;
  number: string;
  invoice_id: string;
  payment_id: string;
  customer_id: string;
  gateway: string;
  gateway_payment_id: string | null;
  amount_minor: number;
  currency: string;
  reason: string | null;
  created_at: string;
}

export interface BankStatementRow {
  id: string;
  statement_id: string;
  line_number: number;
  occurred_on: string;
  description: string;
  amount_minor: number;
  currency: string;
  status: "matched" | "unmatched" | "ambiguous" | "amount_mismatch";
  invoice_id: string | null;
  payment_id: string | null;
  note: string | null;
}

export interface BankStatement {
  id: string;
  filename: string;
  row_count: number;
  created_at: string;
  rows?: BankStatementRow[];
  status_counts?: Record<string, number>;
  recorded_payments_minor?: number;
}

export interface CheckoutResponse {
  payment: Payment;
  checkout_url: string | null;
}

/** One subscription row inside the Customer 360 overview. */
export interface CustomerSubscriptionRow {
  id: string;
  plan_name: string;
  product_name: string;
  status: Subscription["status"];
  quantity: number;
  unit_amount_minor: number;
  currency: string;
  current_period_start: string | null;
  current_period_end: string | null;
  trial_ends_at: string | null;
}

export interface CustomerAmount {
  currency: string;
  amount_minor: number;
}

/** Admin analytics snapshot with an explicit reporting window (Sprint 2). */
export interface AnalyticsSnapshot {
  as_of: string;
  window: { start_date: string; end_date: string };
  subscription_counts: Record<string, number>;
  mrr_by_currency: CustomerAmount[];
  revenue_this_month_by_currency: CustomerAmount[];
  refunds_this_month_by_currency: CustomerAmount[];
  open_receivables_by_currency: CustomerAmount[];
  overdue_invoices: number;
}

export interface ArAgingBucket {
  amount_minor: number;
  invoice_count: number;
}

export interface ArAgingCurrency {
  currency: string;
  current: ArAgingBucket;
  "1_30_days": ArAgingBucket;
  "31_60_days": ArAgingBucket;
  "61_90_days": ArAgingBucket;
  "90_plus_days": ArAgingBucket;
  total_minor: number;
  invoice_count: number;
}

export interface ArAgingReport {
  as_of: string;
  buckets: string[];
  by_currency: ArAgingCurrency[];
}

export interface OverdueInvoice {
  invoice_id: string;
  number: string;
  customer_id: string;
  customer_email: string | null;
  customer_name: string | null;
  currency: string;
  remaining_minor: number;
  due_date: string | null;
  issued_at: string | null;
  days_overdue: number;
}

/** One product's recurring-book margin in a currency (monthly normalized). */
export interface ProductMargin {
  product_id: string;
  product_name: string;
  subscription_count: number;
  quantity: number;
  revenue_minor: number;
  cost_minor: number;
  margin_minor: number;
  /** Gross margin in basis points (6000 = 60%); null without revenue. */
  margin_bps: number | null;
}

export interface MarginCurrency {
  currency: string;
  subscription_count: number;
  quantity: number;
  revenue_minor: number;
  cost_minor: number;
  margin_minor: number;
  margin_bps: number | null;
  products: ProductMargin[];
}

/** Gross margin on the recurring subscription book, using product cost price. */
export interface MarginReport {
  as_of: string;
  basis: string;
  by_currency: MarginCurrency[];
}

/** Aggregate totals: sums of recorded rows, never forecasts. */
export interface CustomerTotals {
  paid: CustomerAmount[];
  refunded: CustomerAmount[];
  open_balance: CustomerAmount[];
  overdue_invoices: number;
  active_subscriptions: number;
}

export interface CustomerOverview {
  customer: User;
  subscriptions: CustomerSubscriptionRow[];
  invoices: Invoice[];
  payments: Payment[];
  refunds: Refund[];
  totals: CustomerTotals;
}

/** One immutable audit-log row (Phase 59, admin-only read API). */
export interface AuditLogEntry {
  id: number;
  occurred_at: string;
  actor_id: string | null;
  actor_role: string | null;
  source: string;
  correlation_id: string | null;
  request_id: string | null;
  action: string;
  entity_type: string;
  entity_id: string;
  before_state: Record<string, unknown> | null;
  after_state: Record<string, unknown> | null;
}

/** Keyset page: `next_cursor` is the last row of this page, or null. */
export interface AuditLogPage {
  items: AuditLogEntry[];
  next_cursor: string | null;
}

/** Operational alert notifications recorded from Alertmanager (Sprint 4). */
export interface AlertEvent {
  id: string;
  receiver: string;
  status: "firing" | "resolved";
  alertname: string;
  severity: string | null;
  fingerprint: string;
  starts_at: string;
  ends_at: string | null;
  group_key: string | null;
  labels: Record<string, string>;
  annotations: Record<string, string>;
  generator_url: string | null;
  received_at: string;
}

/** Offset page for the staff/admin alert log. */
export interface AlertListPage {
  items: AlertEvent[];
  total: number;
  limit: number;
  offset: number;
  paging_enabled: boolean;
}

export interface ApiErrorBody {
  error: {
    code: string;
    message: string;
    details: Record<string, unknown> | null;
    request_id: string | null;
  };
}

/* --- Billing Intelligence (Phase 62) ---------------------------------- */

export interface Amount {
  currency: string;
  amount_minor: number;
}

export interface AnomalyFlag {
  kind: string;
  severity: string;
  subject: string;
  observed: number;
  expected: number;
  detail: string;
}

export interface AnomalyReport {
  as_of: string;
  lookback_days: number;
  flags: AnomalyFlag[];
  counts: Record<string, number>;
  total: number;
}

export interface ForecastHorizon {
  days: number;
  projected_mrr_by_currency: Amount[];
  scheduled_drops_by_currency: Amount[];
  expected_recovery_by_currency: Amount[];
  run_rate_scenario_by_currency: Amount[] | null;
}

export interface PlanChangeWindow {
  days: number;
  upgrades: number;
  downgrades: number;
  lateral: number;
  net_mrr_delta_by_currency: Amount[];
}

export interface PlanChangeRunRate {
  available: boolean;
  reason: string | null;
  observed_days: number;
  monthly_net_delta_by_currency: Amount[];
  assumption: string;
}

export interface PlanChangeActivity {
  first_change_at: string | null;
  coverage_days: number;
  lookback_days: number;
  changes_in_window: number;
  windows: PlanChangeWindow[];
  run_rate: PlanChangeRunRate;
}

export interface ForecastBasis {
  billable_subscriptions: number;
  scheduled_cancellations: number;
  past_due_invoices: number;
  recovery_window_days: number;
  plan_change_history: {
    lookback_days: number;
    changes_in_window: number;
    run_rate_available: boolean;
  };
  method: string;
}

export interface ForecastReport {
  as_of: string;
  horizons: ForecastHorizon[];
  current_mrr_by_currency: Amount[];
  dunning_recovery_rates: Record<string, number>;
  plan_change_activity: PlanChangeActivity;
  basis: ForecastBasis;
}

export interface ChurnRiskFactor {
  code: string;
  label: string;
  points: number;
  detail: string;
}

export interface ChurnRisk {
  customer_id: string;
  customer_email: string;
  score: number;
  tier: "low" | "watch" | "at_risk" | "critical";
  factors: ChurnRiskFactor[];
  action: string;
}

export interface ChurnRiskReport {
  as_of: string;
  scored_customers: number;
  counts: Record<string, number>;
  risks: ChurnRisk[];
}

export interface ChurnRanking {
  precision_at_k: number | null;
  churned_in_top_k: number | null;
}

export interface ChurnModelDetails {
  coefficients: Record<string, number>;
  intercept: number;
  train_churn_rate: number;
  features: string[];
}

export interface ChurnCoverage {
  expected_days: number;
  snapshot_days: number;
  coverage_ratio: number;
  customer_days_expected: number | null;
  customer_days_present: number | null;
  customer_coverage_ratio: number | null;
  customers: number;
  latest_snapshot_date: string | null;
  warning: boolean;
}

export interface ChurnDrift {
  score_mean_train: number | null;
  score_mean_test: number | null;
  score_mean_delta: number | null;
  score_mean_p_value: number | null;
  score_mean_p_adjusted: number | null;
  churn_rate_train: number | null;
  churn_rate_test: number | null;
  churn_rate_delta: number | null;
  churn_rate_p_value: number | null;
  churn_rate_p_adjusted: number | null;
  p_value_adjustment: string | null;
  max_tier_share_delta: number;
  drift_detected: boolean;
  method: string | null;
  warning: string | null;
}

export interface ChurnEvaluation {
  as_of: string;
  horizon_days: number;
  train_days: number;
  test_days: number;
  train_window_start: string;
  train_window_end: string;
  test_window_start: string;
  test_window_end: string;
  train_samples: number;
  test_samples: number;
  train_churned: number;
  test_churned: number;
  insufficient_data: boolean;
  reasons: string[];
  k: number;
  baseline: ChurnRanking;
  model: ChurnRanking;
  model_details: ChurnModelDetails | null;
  precision_at_k_improvement: number | null;
  promotion_recommended: boolean;
  served: boolean;
  coverage: ChurnCoverage;
  drift: ChurnDrift;
  note: string;
}

export type ChurnPromotionDecision = "promote" | "hold" | "reject";

export interface ChurnPromotionReview {
  id: string;
  decision: ChurnPromotionDecision;
  note: string | null;
  reviewer_email: string | null;
  created_at: string;
  kind: "review" | "amendment";
}

export interface ChurnEvaluationRun {
  id: string;
  as_of: string;
  train_days: number;
  test_days: number;
  horizon_days: number;
  train_window_start: string;
  train_window_end: string;
  test_window_start: string;
  test_window_end: string;
  train_samples: number;
  test_samples: number;
  train_churned: number;
  test_churned: number;
  insufficient_data: boolean;
  reasons: string[];
  k: number;
  baseline_precision_at_k: number | null;
  model_precision_at_k: number | null;
  precision_at_k_improvement: number | null;
  promotion_recommended: boolean;
  served: boolean;
  coverage: ChurnCoverage;
  drift: ChurnDrift;
  created_by_email: string | null;
  created_at: string;
  review: ChurnPromotionReview | null;
  review_history: ChurnPromotionReview[];
  effective_decision: ChurnPromotionDecision | null;
}

/* --- Sprint 3: saved methods, retention, revenue recognition ---------- */

/**
 * A saved, tokenized payment method. Only non-sensitive display metadata is
 * exposed; the gateway token never comes back from the API (PCI-DSS).
 */
export interface SavedPaymentMethod {
  id: string;
  customer_id: string;
  gateway: string;
  gateway_customer_id: string | null;
  brand: string | null;
  last4: string | null;
  exp_month: number | null;
  exp_year: number | null;
  is_default: boolean;
  status: "active" | "removed";
  created_at: string;
}

export interface PaymentMethodConfig {
  stripe_elements_enabled: boolean;
  stripe_publishable_key: string | null;
  token_attach_enabled: boolean;
}

export interface PaymentMethodAttach {
  customer_id?: string | null;
  gateway: "mock" | "chaos" | "razorpay" | "stripe";
  gateway_method_id: string;
  gateway_customer_id?: string | null;
  brand?: string | null;
  last4?: string | null;
  exp_month?: number | null;
  exp_year?: number | null;
  make_default?: boolean;
}

export type CancellationReason =
  | "too_expensive"
  | "missing_features"
  | "switching_competitor"
  | "temporary_pause"
  | "other";

export type RetentionSaveAction =
  | "none"
  | "pause_one_month"
  | "retention_discount";

export interface CancellationFeedback {
  id: string;
  subscription_id: string;
  customer_id: string;
  reason: CancellationReason;
  feedback: string | null;
  save_action: RetentionSaveAction;
  offer_percent: number | null;
  applied: boolean;
  canceled: boolean;
  created_at: string;
}

export interface CancellationRequest {
  reason: CancellationReason;
  feedback?: string | null;
  /** Accept the platform's configured save offer instead of leaving. */
  accept_save_action?: boolean;
}

/** One currency's MRR movement over the reporting window. */
export interface MrrMovementCurrency {
  currency: string;
  starting_mrr_minor: number;
  ending_mrr_minor: number;
  new_mrr_minor: number;
  expansion_mrr_minor: number;
  contraction_mrr_minor: number;
  churned_mrr_minor: number;
  net_new_mrr_minor: number;
  nrr_bps: number | null;
  starting_logos: number;
  new_logos: number;
  churned_logos: number;
  logo_churn_bps: number | null;
  revenue_churn_bps: number | null;
}

export interface MrrMovementReport {
  as_of: string;
  window: { start_date: string; end_date: string };
  movement_by_currency: MrrMovementCurrency[];
  arr_by_currency: CustomerAmount[];
}

export interface CohortMonthPoint {
  month_offset: number;
  period_start: string;
  retained_logos: number;
  logo_retention_bps: number | null;
  retained_mrr_minor: number;
  revenue_retention_bps: number | null;
}

export interface RetentionCohort {
  cohort: string;
  cohort_size: number;
  cohort_mrr_minor: number;
  months: CohortMonthPoint[];
}

export interface CohortReport {
  as_of: string;
  months: number;
  cohorts: RetentionCohort[];
}

export interface RevenueRecognitionCurrency {
  currency: string;
  cash_collected_minor: number;
  recognized_minor: number;
  deferred_balance_minor: number;
}

export interface RevenueRecognitionReport {
  as_of: string;
  window: { start_date: string; end_date: string };
  by_currency: RevenueRecognitionCurrency[];
}

export interface ChurnEvaluationRunDetail extends ChurnEvaluationRun {
  report: ChurnEvaluation;
}

/** Sprint 4.1: versioned, review-gated churn model artifacts and monitoring. */
export interface ChurnModelArtifact {
  id: string;
  version: string;
  run_id: string;
  algorithm: string;
  features: string[];
  coefficients: Record<string, number>;
  means: number[];
  stds: number[];
  weights: number[];
  bias: number | null;
  train_churn_rate: number | null;
  train_window_start: string | null;
  train_window_end: string | null;
  test_window_start: string | null;
  test_window_end: string | null;
  horizon_days: number | null;
  score_bin_edges: number[];
  score_bin_reference: number[];
  metrics: Record<string, unknown>;
  active: boolean;
  created_at: string;
  activated_at: string | null;
  deactivated_at: string | null;
}

export interface ChurnFeatureDrift {
  feature: string;
  reference_mean: number;
  reference_std: number;
  current_mean: number | null;
  delta_std: number | null;
  shifted: boolean;
}

export interface ChurnCalibration {
  horizon_days: number | null;
  matured_predictions: number;
  min_matured: number;
  actual_churn_rate: number | null;
  mean_predicted_probability: number | null;
  calibration_gap: number | null;
  brier_score: number | null;
}

export interface ChurnModelDrift {
  as_of: string;
  model_version: string;
  window_days: number;
  window_start: string;
  window_end: string;
  predictions: number;
  min_predictions: number;
  psi: number | null;
  psi_level: string;
  predicted_probability_mean: number | null;
  train_churn_rate: number | null;
  feature_drift: ChurnFeatureDrift[];
  calibration: ChurnCalibration;
  drift_detected: boolean;
  status: string;
  method: string;
  note: string;
}

export interface ChurnModelStatus {
  active: boolean;
  model: ChurnModelArtifact | null;
  drift: ChurnModelDrift | null;
}

export interface ChurnModelDeactivation {
  deactivated: boolean;
  version: string | null;
}

export interface RecoveryStats {
  declines: number;
  recovered: number;
  recovery_rate: number;
  median_days_to_recovery: number | null;
}

export interface ClassRecovery extends RecoveryStats {
  decline_class: string;
  label: string;
  retryable: boolean;
  next_retry_days: number | null;
  recommended_action: string;
}

export interface CodeRecovery extends RecoveryStats {
  code: string;
  decline_class: string;
}

export interface DeclinePolicy {
  decline_class: string;
  label: string;
  retryable: boolean;
  next_retry_days: number | null;
  recommended_action: string;
  customer_guidance: string;
}

export interface DeclineRecoveryReport {
  as_of: string;
  window_days: number;
  recovery_window_days: number;
  policy_version: string;
  totals: RecoveryStats;
  by_class: ClassRecovery[];
  by_code: CodeRecovery[];
  dunning_observed: {
    after_attempt: RecoveryStats;
    no_attempt: RecoveryStats;
  };
  policies: DeclinePolicy[];
  note: string;
}

export interface CopilotToolCall {
  tool: string;
  arguments: Record<string, unknown>;
  result: Record<string, unknown>;
}

export interface CopilotAnswer {
  answer: string;
  provider: string;
  tool_calls: CopilotToolCall[];
}

/** A propose -> human-confirm workflow; proposing never mutates. */
export interface CopilotActionProposal {
  id: string;
  action: "pause_subscription" | "resume_subscription";
  arguments: Record<string, unknown>;
  summary: string;
  status: "proposed" | "confirmed" | "cancelled" | "expired";
  proposed_by_id: string;
  proposed_by_email: string | null;
  proposed_at: string;
  expires_at: string;
  decided_by_id: string | null;
  decided_by_email: string | null;
  decided_at: string | null;
  result: Record<string, unknown> | null;
}
