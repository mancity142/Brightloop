import { useCallback, useEffect, useState } from "react";

import { ApiError } from "../../api/client";
import { subscriptionsApi } from "../../api/endpoints";
import type { Subscription } from "../../api/types";
import { PlanChangePanel } from "../../components/PlanChangePanel";
import { ErrorNote, Section, Skeleton, StatusBadge } from "../../components/ui";
import { formatDate, formatMoney } from "../../lib/format";

export function AdminSubscriptions() {
  const [subs, setSubs] = useState<Subscription[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [changing, setChanging] = useState<Subscription | null>(null);

  const reload = useCallback(async () => {
    try {
      setSubs(await subscriptionsApi.list());
    } catch (err) {
      setError(err instanceof ApiError ? err.message : String((err as Error).message));
    }
  }, []);

  useEffect(() => {
    void reload();
  }, [reload]);

  async function act(sub: Subscription, action: "pause" | "resume") {
    setError(null);
    try {
      await subscriptionsApi[action](sub.id);
      await reload();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : String((err as Error).message));
    }
  }

  async function cancel(sub: Subscription, atPeriodEnd: boolean) {
    setError(null);
    try {
      await subscriptionsApi.cancel(sub.id, { at_period_end: atPeriodEnd });
      await reload();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : String((err as Error).message));
    }
  }

  async function undoCancel(sub: Subscription) {
    setError(null);
    try {
      await subscriptionsApi.undoCancel(sub.id);
      await reload();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : String((err as Error).message));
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

  return (
    <Section title="Subscriptions">
      <ErrorNote message={error} />
      <table>
        <thead>
          <tr>
            <th>Subscription</th>
            <th>Customer</th>
            <th>Qty</th>
            <th>Variant</th>
            <th>Amount</th>
            <th>Current period</th>
            <th>Ends</th>
            <th>Status</th>
            <th>Actions</th>
          </tr>
        </thead>
        <tbody>
          {subs.map((sub) => (
            <tr key={sub.id}>
              <td>
                <code>{sub.number ?? sub.id.slice(0, 8)}</code>
              </td>
              <td>
                <code>{sub.customer_id.slice(0, 8)}</code>
              </td>
              <td>{sub.quantity}</td>
              <td>{sub.variant_label ?? "-"}</td>
              <td>
                {formatMoney(sub.unit_amount_minor, sub.currency)} / period
                {sub.payment_terms_days !== null && (
                  <div className="muted">
                    Net {sub.payment_terms_days} days
                  </div>
                )}
              </td>
              <td>
                {formatDate(sub.current_period_start)} –{" "}
                {formatDate(sub.current_period_end)}
              </td>
              <td>{formatDate(sub.ends_at)}</td>
              <td>
                <StatusBadge value={sub.status} />
                {sub.cancel_at_period_end && (
                  <div className="muted">Cancels at period end</div>
                )}
              </td>
              <td>
                {sub.cancel_at_period_end && (
                  <button type="button" onClick={() => undoCancel(sub)}>
                    Undo cancellation
                  </button>
                )}
                {sub.status === "active" && (
                  <>
                    <button type="button" onClick={() => setChanging(sub)}>
                      Change plan
                    </button>
                    <button type="button" onClick={() => act(sub, "pause")}>
                      Pause
                    </button>
                    <button type="button" onClick={() => cancel(sub, true)}>
                      Cancel at period end
                    </button>
                    <button type="button" onClick={() => cancel(sub, false)}>
                      Cancel now
                    </button>
                  </>
                )}
                {sub.status === "trialing" && (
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
                  <>
                    <button type="button" onClick={() => act(sub, "resume")}>
                      Resume
                    </button>
                    <button type="button" onClick={() => cancel(sub, false)}>
                      Cancel now
                    </button>
                  </>
                )}
                {sub.status === "past_due" && (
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
              </td>
            </tr>
          ))}
          {subs.length === 0 && (
            <tr>
              <td colSpan={9} className="muted">
                No subscriptions yet.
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
