import { useCallback, useEffect, useState } from "react";

import { ApiError } from "../../api/client";
import { catalogApi, subscriptionsApi } from "../../api/endpoints";
import type {
  PlanChangePreview,
  Price,
  Subscription,
} from "../../api/types";
import {
  ErrorNote,
  Section,
  Skeleton,
  StatCard,
  StatusBadge,
  useToast,
} from "../../components/ui";
import { formatDate, formatMoney } from "../../lib/format";

interface PlanOption {
  id: string;
  label: string;
  prices: Price[];
}

/** Every active plan with its live prices, for the change-plan select. */
async function loadPlanOptions(): Promise<PlanOption[]> {
  const products = await catalogApi.listProducts();
  const options: PlanOption[] = [];
  for (const product of products) {
    if (product.is_archived) continue;
    const plans = await catalogApi.listPlans(product.id);
    for (const plan of plans) {
      if (plan.status !== "active") continue;
      options.push({
        id: plan.id,
        label: `${product.name} · ${plan.name}`,
        prices: await catalogApi.listPrices(plan.id),
      });
    }
  }
  return options;
}

function errorMessage(err: unknown): string {
  return err instanceof ApiError ? err.message : String((err as Error).message);
}

function daysRemaining(seconds: number): number {
  return Math.max(1, Math.ceil(seconds / 86_400));
}

export function AdminSubscriptions() {
  const toast = useToast();
  const [subs, setSubs] = useState<Subscription[] | null>(null);
  const [options, setOptions] = useState<PlanOption[] | null>(null);
  const [error, setError] = useState<string | null>(null);

  const [changing, setChanging] = useState<Subscription | null>(null);
  const [planId, setPlanId] = useState("");
  const [quantity, setQuantity] = useState(1);
  const [preview, setPreview] = useState<PlanChangePreview | null>(null);
  const [busy, setBusy] = useState(false);

  const reload = useCallback(async () => {
    try {
      setSubs(await subscriptionsApi.list());
    } catch (err) {
      setError(errorMessage(err));
    }
  }, []);

  useEffect(() => {
    void reload();
    loadPlanOptions()
      .then(setOptions)
      .catch((err: unknown) => setError(errorMessage(err)));
  }, [reload]);

  async function act(sub: Subscription, action: "pause" | "resume" | "cancel") {
    setError(null);
    try {
      await subscriptionsApi[action](sub.id);
      await reload();
    } catch (err) {
      setError(errorMessage(err));
    }
  }

  function startChange(sub: Subscription) {
    setChanging(sub);
    setPlanId("");
    setQuantity(sub.quantity);
    setPreview(null);
    setError(null);
  }

  /** The selected plan's live price in the subscription's currency. */
  function selectedPrice(): Price | null {
    if (changing === null) return null;
    const option = options?.find((candidate) => candidate.id === planId);
    if (option === undefined) return null;
    return (
      option.prices.find(
        (price) => price.currency === changing.currency && !price.is_archived,
      ) ?? null
    );
  }

  async function requestPreview() {
    if (changing === null) return;
    const price = selectedPrice();
    if (price === null) return;
    setBusy(true);
    setError(null);
    try {
      setPreview(
        await subscriptionsApi.previewPlanChange(changing.id, {
          plan_id: planId,
          price_id: price.id,
          quantity,
        }),
      );
    } catch (err) {
      setPreview(null);
      setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  }

  async function confirmChange() {
    if (changing === null || preview === null) return;
    const price = selectedPrice();
    if (price === null) return;
    setBusy(true);
    setError(null);
    try {
      const result = await subscriptionsApi.changePlan(changing.id, {
        plan_id: planId,
        price_id: price.id,
        quantity,
      });
      toast(
        result.invoice === null
          ? "Plan changed. No charge today."
          : `Plan changed. Invoice ${result.invoice.number} for ${formatMoney(
              result.invoice.total_minor,
              result.invoice.currency,
            )}`,
      );
      setChanging(null);
      setPreview(null);
      await reload();
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  }

  if (subs === null) {
    if (error !== null) {
      return (
        <Section title="Subscriptions">
          <ErrorNote message={error} />
        </Section>
      );
    }
    return <Skeleton rows={4} />;
  }

  const price = selectedPrice();

  return (
    <Section title="Subscriptions">
      <ErrorNote message={error} />
      <table>
        <thead>
          <tr>
            <th>Subscription</th>
            <th>Customer</th>
            <th>Qty</th>
            <th>Amount</th>
            <th>Current period</th>
            <th>Status</th>
            <th>Actions</th>
          </tr>
        </thead>
        <tbody>
          {subs.map((sub) => (
            <tr key={sub.id}>
              <td>
                <code>{sub.id.slice(0, 8)}</code>
              </td>
              <td>
                <code>{sub.customer_id.slice(0, 8)}</code>
              </td>
              <td>{sub.quantity}</td>
              <td>
                {formatMoney(sub.unit_amount_minor, sub.currency)} / period
              </td>
              <td>
                {formatDate(sub.current_period_start)} –{" "}
                {formatDate(sub.current_period_end)}
              </td>
              <td>
                <StatusBadge value={sub.status} />
              </td>
              <td>
                {sub.status === "active" && (
                  <>
                    <button
                      type="button"
                      onClick={() => startChange(sub)}
                    >
                      Change plan
                    </button>
                    <button type="button" onClick={() => act(sub, "pause")}>
                      Pause
                    </button>
                    <button type="button" onClick={() => act(sub, "cancel")}>
                      Cancel
                    </button>
                  </>
                )}
                {sub.status === "paused" && (
                  <>
                    <button type="button" onClick={() => act(sub, "resume")}>
                      Resume
                    </button>
                    <button type="button" onClick={() => act(sub, "cancel")}>
                      Cancel
                    </button>
                  </>
                )}
                {sub.status === "past_due" && (
                  <>
                    <button
                      type="button"
                      onClick={() => startChange(sub)}
                    >
                      Change plan
                    </button>
                    <button type="button" onClick={() => act(sub, "cancel")}>
                      Cancel
                    </button>
                  </>
                )}
              </td>
            </tr>
          ))}
          {subs.length === 0 && (
            <tr>
              <td colSpan={7} className="muted">
                No subscriptions yet.
              </td>
            </tr>
          )}
        </tbody>
      </table>

      {changing !== null && (
        <div className="plan-change">
          <h3>
            Change plan — <code>{changing.id.slice(0, 8)}</code>
          </h3>
          <p className="muted">
            Changes apply immediately. You are charged only the positive
            difference for the rest of the current period; unused time on the
            current plan is not refunded.
          </p>
          <div className="inline-form">
            <label htmlFor="change-plan-select">New plan</label>
            <select
              id="change-plan-select"
              value={planId}
              onChange={(event) => {
                setPlanId(event.target.value);
                setPreview(null);
              }}
            >
              <option value="">Choose a plan…</option>
              {(options ?? []).map((option) => {
                const optionPrice = option.prices.find(
                  (candidate) =>
                    candidate.currency === changing.currency &&
                    !candidate.is_archived,
                );
                return (
                  <option
                    key={option.id}
                    value={option.id}
                    disabled={optionPrice === undefined}
                  >
                    {option.label}
                    {optionPrice !== undefined
                      ? ` — ${formatMoney(
                          optionPrice.unit_amount_minor,
                          optionPrice.currency,
                        )} / period`
                      : ` — no ${changing.currency} price`}
                  </option>
                );
              })}
            </select>
            <label htmlFor="change-plan-quantity">Quantity</label>
            <input
              id="change-plan-quantity"
              type="number"
              min={1}
              max={10_000}
              value={quantity}
              onChange={(event) => {
                setQuantity(Number(event.target.value));
                setPreview(null);
              }}
              style={{ width: "6rem" }}
            />
            <button
              type="button"
              className="btn-primary"
              disabled={price === null || busy || options === null}
              onClick={() => void requestPreview()}
            >
              Preview change
            </button>
            <button type="button" onClick={() => setChanging(null)}>
              Dismiss
            </button>
          </div>

          {price === null && planId !== "" && options !== null && (
            <p className="error-text">
              This plan has no active {changing.currency} price, so it cannot
              be selected.
            </p>
          )}

          {preview !== null && (
            <>
              <div className="stat-grid">
                <StatCard
                  label="Charge today"
                  value={formatMoney(
                    preview.charge_today.total_minor,
                    preview.currency,
                  )}
                  note={
                    preview.charge_today.total_minor === 0
                      ? "No invoice will be issued."
                      : [
                          preview.charge_today.discount_minor > 0
                            ? `discount ${formatMoney(
                                preview.charge_today.discount_minor,
                                preview.currency,
                              )}`
                            : null,
                          preview.charge_today.tax_minor > 0
                            ? `tax ${formatMoney(
                                preview.charge_today.tax_minor,
                                preview.currency,
                              )}`
                            : null,
                        ]
                          .filter((part) => part !== null)
                          .join(" · ") || "No discount or tax"
                  }
                />
                <StatCard
                  label="Next invoice"
                  value={formatMoney(
                    preview.next_invoice.total_minor,
                    preview.currency,
                  )}
                  note={`Due ${formatDate(preview.next_invoice.due_date)}`}
                />
              </div>
              <p className="muted">
                {preview.remaining_seconds > 0
                  ? `${daysRemaining(
                      preview.remaining_seconds,
                    )} day(s) remain in the current period. The new plan value for that time is ${formatMoney(
                      preview.new_remaining_value_minor,
                      preview.currency,
                    )}, less ${formatMoney(
                      preview.old_remaining_value_minor,
                      preview.currency,
                    )} already paid.`
                  : "The current period has ended; the next billing run renews on the new plan."}
              </p>
              {preview.credit_forfeited_minor > 0 && (
                <p className="error-text">
                  Unused time on the current plan (
                  {formatMoney(
                    preview.credit_forfeited_minor,
                    preview.currency,
                  )}
                  ) is not refunded.
                </p>
              )}
              <button
                type="button"
                className="btn-primary"
                disabled={busy}
                onClick={() => void confirmChange()}
              >
                Confirm change
              </button>
            </>
          )}
        </div>
      )}
    </Section>
  );
}
