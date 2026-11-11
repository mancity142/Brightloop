import { useCallback, useEffect, useState } from "react";

import { ApiError } from "../../api/client";
import { subscriptionsApi } from "../../api/endpoints";
import type { Subscription } from "../../api/types";
import { ErrorNote, Section, StatusBadge } from "../../components/ui";
import { formatDate, formatMoney } from "../../lib/format";

export function CustomerSubscriptions() {
  const [subs, setSubs] = useState<Subscription[] | null>(null);
  const [error, setError] = useState<string | null>(null);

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

  async function act(sub: Subscription, action: "pause" | "resume" | "cancel") {
    setError(null);
    try {
      await subscriptionsApi[action](sub.id);
      await reload();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : String((err as Error).message));
    }
  }

  if (subs === null) return <p className="muted">Loading your subscriptions…</p>;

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
              </td>
              <td>
                <StatusBadge value={sub.status} />
              </td>
              <td>
                {sub.status === "active" && (
                  <>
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
                {sub.status === "trialing" && (
                  <span className="muted">Trial ends {formatDate(sub.trial_ends_at)}</span>
                )}
              </td>
            </tr>
          ))}
          {subs.length === 0 && (
            <tr>
              <td colSpan={6} className="muted">
                You have no subscriptions yet. Accept a quote from our team to
                get started.
              </td>
            </tr>
          )}
        </tbody>
      </table>
    </Section>
  );
}
