import { useEffect, useState } from "react";

import { ApiError } from "../api/client";
import { catalogApi, subscriptionsApi } from "../api/endpoints";
import type { AvailablePlan, PlanChangePreview, Subscription } from "../api/types";
import { ErrorNote, StatCard, useToast } from "./ui";
import { formatDate, formatMoney } from "../lib/format";

interface PlanOption {
  planId: string;
  priceId: string;
  label: string;
}

function errorMessage(err: unknown): string {
  return err instanceof ApiError ? err.message : String((err as Error).message);
}

function daysRemaining(seconds: number): number {
  return Math.max(1, Math.ceil(seconds / 86_400));
}

/** Shared plan-change panel (Phase 44/45): same preview and money rules
 * for admins and customers; permissions are enforced server-side. */
export function PlanChangePanel({
  subscription,
  onClose,
  onChanged,
}: {
  subscription: Subscription;
  onClose: () => void;
  onChanged: () => void | Promise<void>;
}) {
  const toast = useToast();
  const [options, setOptions] = useState<PlanOption[] | null>(null);
  const [planId, setPlanId] = useState("");
  const [quantity, setQuantity] = useState(subscription.quantity);
  const [preview, setPreview] = useState<PlanChangePreview | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    catalogApi
      .availablePlans(subscription.currency)
      .then((plans: AvailablePlan[]) => {
        if (cancelled) return;
        setOptions(
          plans.map((plan) => ({
            planId: plan.plan_id,
            priceId: plan.price_id,
            label: `${plan.product_name} · ${plan.plan_name} — ${formatMoney(
              plan.unit_amount_minor,
              plan.currency,
            )} / period`,
          })),
        );
      })
      .catch((err: unknown) => {
        if (!cancelled) setError(errorMessage(err));
      });
    return () => {
      cancelled = true;
    };
  }, [subscription.currency]);

  /** The selected plan's price entry (already currency-filtered). */
  function selectedOption(): PlanOption | null {
    return options?.find((candidate) => candidate.planId === planId) ?? null;
  }

  async function requestPreview() {
    const option = selectedOption();
    if (option === null) return;
    setBusy(true);
    setError(null);
    try {
      setPreview(
        await subscriptionsApi.previewPlanChange(subscription.id, {
          plan_id: option.planId,
          price_id: option.priceId,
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
    if (preview === null) return;
    const option = selectedOption();
    if (option === null) return;
    setBusy(true);
    setError(null);
    try {
      const result = await subscriptionsApi.changePlan(subscription.id, {
        plan_id: option.planId,
        price_id: option.priceId,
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
      onClose();
      await onChanged();
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  }

  const option = selectedOption();

  return (
    <div className="plan-change">
      <h3>
        Change plan — <code>{subscription.id.slice(0, 8)}</code>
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
          {(options ?? []).map((candidate) => (
            <option key={candidate.planId} value={candidate.planId}>
              {candidate.label}
            </option>
          ))}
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
          disabled={option === null || busy || options === null}
          onClick={() => void requestPreview()}
        >
          Preview change
        </button>
        <button type="button" onClick={onClose}>
          Dismiss
        </button>
      </div>

      <ErrorNote message={error} />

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
              {formatMoney(preview.credit_forfeited_minor, preview.currency)})
              is not refunded.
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
  );
}
