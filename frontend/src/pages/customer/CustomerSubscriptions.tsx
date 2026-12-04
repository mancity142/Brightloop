import { useCallback, useEffect, useState } from "react";

import { ApiError } from "../../api/client";
import { subscriptionsApi, usageApi } from "../../api/endpoints";
import type { Subscription, UsageEstimate } from "../../api/types";
import { PlanChangePanel } from "../../components/PlanChangePanel";
import {
  EmptyState,
  ErrorNote,
  Section,
  Skeleton,
  StatusBadge,
} from "../../components/ui";
import { formatDate, formatMoney } from "../../lib/format";

export function CustomerSubscriptions() {
  const [subs, setSubs] = useState<Subscription[] | null>(null);
  const [estimates, setEstimates] = useState<Record<string, UsageEstimate>>({});
  const [error, setError] = useState<string | null>(null);
  const [changing, setChanging] = useState<Subscription | null>(null);

  const reload = useCallback(async () => {
    try {
      const rows = await subscriptionsApi.list();
      setSubs(rows);
      const settled = await Promise.allSettled(
        rows.map(async (sub) => [sub.id, await usageApi.estimate(sub.id)] as const),
      );
      const next: Record<string, UsageEstimate> = {};
      for (const result of settled) {
        if (result.status === "fulfilled") {
          next[result.value[0]] = result.value[1];
        }
      }
      setEstimates(next);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : String((err as Error).message));
    }
  }, []);

  useEffect(() => {
    void reload();
  }, [reload]);

  async function cancel(sub: Subscription, atPeriodEnd: boolean) {
    setError(null);
    try {
      await subscriptionsApi.cancel(sub.id, { at_period_end: atPeriodEnd });
      await reload();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : String((err as Error).message));
    }
  }

  if (subs === null) {
    // A failed first fetch must surface as an error, not spin forever.
    if (error !== null) {
      return (
        <Section title="My subscriptions">
          <ErrorNote message={error} />
        </Section>
      );
    }
    return <Skeleton rows={3} />;
  }

  return (
    <Section title="My subscriptions">
      <ErrorNote message={error} />
      <table>
        <thead>
          <tr>
            <th>Subscription</th>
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
              <td>{sub.quantity}</td>
              <td>
                {formatMoney(sub.unit_amount_minor, sub.currency)} / period
              </td>
              <td>
                {formatDate(sub.current_period_start)} –{" "}
                {formatDate(sub.current_period_end)}
                {estimates[sub.id] !== undefined &&
                  estimates[sub.id].lines.length > 0 && (
                    <div className="muted">
                      Metered so far:{" "}
                      {formatMoney(
                        estimates[sub.id].estimated_subtotal_minor,
                        estimates[sub.id].currency,
                      )}{" "}
                      (before tax)
                      {estimates[sub.id].unpriced_metrics.length > 0 &&
                        ` · unpriced: ${estimates[sub.id].unpriced_metrics.join(
                          ", ",
                        )}`}
                    </div>
                  )}
              </td>
              <td>
                <StatusBadge value={sub.status} />
                {sub.cancel_at_period_end && (
                  <div className="muted">Cancels at period end</div>
                )}
              </td>
              <td>
                {sub.status === "active" && (
                  <>
                    <button type="button" onClick={() => setChanging(sub)}>
                      Change plan
                    </button>
                    <button type="button" onClick={() => cancel(sub, true)}>
                      Cancel at period end
                    </button>
                    <button type="button" onClick={() => cancel(sub, false)}>
                      Cancel now
                    </button>
                  </>
                )}
                {sub.status === "paused" && (
                  <button type="button" onClick={() => cancel(sub, false)}>
                    Cancel now
                  </button>
                )}
                {sub.status === "trialing" && (
                  <>
                    <button type="button" onClick={() => setChanging(sub)}>
                      Change plan
                    </button>
                    <button type="button" onClick={() => cancel(sub, true)}>
                      Cancel at trial end
                    </button>
                    <button type="button" onClick={() => cancel(sub, false)}>
                      Cancel now
                    </button>
                    <span className="muted">
                      Trial ends {formatDate(sub.trial_ends_at)}
                    </span>
                  </>
                )}
              </td>
            </tr>
          ))}
          {subs.length === 0 && (
            <tr>
              <td colSpan={6}>
                <EmptyState
                  title="You have no subscriptions yet"
                  hint="Accept a quote from our team to get started."
                />
              </td>
            </tr>
          )}
        </tbody>
      </table>

      {changing !== null && (
        <PlanChangePanel
          subscription={changing}
          onClose={() => setChanging(null)}
          onChanged={reload}
        />
      )}
    </Section>
  );
}
