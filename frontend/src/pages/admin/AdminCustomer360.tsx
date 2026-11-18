import { useEffect, useState } from "react";
import { Link, useParams } from "react-router-dom";

import { ApiError } from "../../api/client";
import { customersApi } from "../../api/endpoints";
import type { CustomerAmount, CustomerOverview } from "../../api/types";
import {
  EmptyState,
  ErrorNote,
  Section,
  Skeleton,
  StatCard,
  StatusBadge,
} from "../../components/ui";
import { formatDate, formatMoney } from "../../lib/format";

/** Multi-currency totals: never summed across currencies, because that
 * would require an exchange rate the platform does not have. */
function moneyList(rows: CustomerAmount[]): string {
  if (rows.length === 0) return formatMoney(0, "INR");
  return rows
    .map((row) => formatMoney(row.amount_minor, row.currency))
    .join(" · ");
}

interface Activity {
  key: string;
  at: string;
  text: string;
}

/** One honest activity line per recorded row, newest first. */
function buildActivity(overview: CustomerOverview): Activity[] {
  const items: Activity[] = [];
  for (const invoice of overview.invoices) {
    items.push({
      key: `invoice-${invoice.id}`,
      at: invoice.issued_at,
      text: `Invoice ${invoice.number} issued — ${formatMoney(
        invoice.total_minor,
        invoice.currency,
      )} (${invoice.status})`,
    });
  }
  for (const payment of overview.payments) {
    items.push({
      key: `payment-${payment.id}`,
      at: payment.created_at,
      text: `Payment ${formatMoney(payment.amount_minor, payment.currency)} via ${
        payment.gateway
      } — ${payment.status}`,
    });
  }
  for (const refund of overview.refunds) {
    items.push({
      key: `refund-${refund.id}`,
      at: refund.created_at,
      text: `Refund ${refund.number} — ${formatMoney(
        refund.amount_minor,
        refund.currency,
      )}${refund.reason !== null ? ` (${refund.reason})` : ""}`,
    });
  }
  return items
    .sort((left, right) => Date.parse(right.at) - Date.parse(left.at))
    .slice(0, 10);
}

export function AdminCustomer360() {
  const { customerId } = useParams<{ customerId: string }>();
  const [overview, setOverview] = useState<CustomerOverview | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (customerId === undefined) return;
    let cancelled = false;
    customersApi
      .overview(customerId)
      .then((data) => {
        if (!cancelled) setOverview(data);
      })
      .catch((err: unknown) => {
        if (!cancelled) {
          setError(
            err instanceof ApiError ? err.message : String((err as Error).message),
          );
        }
      });
    return () => {
      cancelled = true;
    };
  }, [customerId]);

  if (error !== null) {
    return (
      <Section title="Customer 360">
        <ErrorNote message={error} />
        <p>
          <Link to="/admin/users">Back to users</Link>
        </p>
      </Section>
    );
  }

  if (overview === null) {
    return <Skeleton rows={6} />;
  }

  const { customer, totals } = overview;
  const activity = buildActivity(overview);

  return (
    <Section title={`Customer 360 — ${customer.full_name}`}>
      <p className="muted">
        {customer.email} · joined {formatDate(customer.created_at)} ·{" "}
        {customer.is_active ? "active account" : "disabled account"}
      </p>

      <div className="stat-grid">
        <StatCard
          label="Open balance"
          value={moneyList(totals.open_balance)}
          note={
            totals.overdue_invoices > 0
              ? `${totals.overdue_invoices} overdue invoice(s)`
              : "Nothing overdue"
          }
        />
        <StatCard label="Paid to date" value={moneyList(totals.paid)} />
        <StatCard label="Refunded" value={moneyList(totals.refunded)} />
        <StatCard
          label="Subscriptions"
          value={String(totals.active_subscriptions)}
          note="Active, trialing or past due"
        />
      </div>

      <h3>Subscriptions</h3>
      <table>
        <thead>
          <tr>
            <th>Subscription</th>
            <th>Plan</th>
            <th>Qty</th>
            <th>Amount</th>
            <th>Current period</th>
            <th>Status</th>
          </tr>
        </thead>
        <tbody>
          {overview.subscriptions.map((subscription) => (
            <tr key={subscription.id}>
              <td>
                <code>{subscription.id.slice(0, 8)}</code>
              </td>
              <td>
                {subscription.product_name} · {subscription.plan_name}
              </td>
              <td>{subscription.quantity}</td>
              <td>
                {formatMoney(subscription.unit_amount_minor, subscription.currency)}{" "}
                / period
              </td>
              <td>
                {formatDate(subscription.current_period_start)} –{" "}
                {formatDate(subscription.current_period_end)}
              </td>
              <td>
                <StatusBadge value={subscription.status} />
              </td>
            </tr>
          ))}
          {overview.subscriptions.length === 0 && (
            <tr>
              <td colSpan={6}>
                <EmptyState
                  title="No subscriptions"
                  hint="This customer has never been subscribed to a plan."
                />
              </td>
            </tr>
          )}
        </tbody>
      </table>

      <h3>Invoices</h3>
      <table>
        <thead>
          <tr>
            <th>Number</th>
            <th>Issued</th>
            <th>Due</th>
            <th>Total</th>
            <th>Paid</th>
            <th>Status</th>
          </tr>
        </thead>
        <tbody>
          {overview.invoices.map((invoice) => (
            <tr key={invoice.id}>
              <td>{invoice.number}</td>
              <td>{formatDate(invoice.issued_at)}</td>
              <td>{formatDate(invoice.due_date)}</td>
              <td>{formatMoney(invoice.total_minor, invoice.currency)}</td>
              <td>{formatMoney(invoice.amount_paid_minor, invoice.currency)}</td>
              <td>
                <StatusBadge value={invoice.status} />
              </td>
            </tr>
          ))}
          {overview.invoices.length === 0 && (
            <tr>
              <td colSpan={6} className="muted">
                No invoices yet.
              </td>
            </tr>
          )}
        </tbody>
      </table>

      <h3>Payments</h3>
      <table>
        <thead>
          <tr>
            <th>Date</th>
            <th>Gateway</th>
            <th>Amount</th>
            <th>Status</th>
            <th>Note</th>
          </tr>
        </thead>
        <tbody>
          {overview.payments.map((payment) => (
            <tr key={payment.id}>
              <td>{formatDate(payment.created_at)}</td>
              <td>{payment.gateway}</td>
              <td>{formatMoney(payment.amount_minor, payment.currency)}</td>
              <td>
                <StatusBadge value={payment.status} />
              </td>
              <td>{payment.note ?? "—"}</td>
            </tr>
          ))}
          {overview.payments.length === 0 && (
            <tr>
              <td colSpan={5} className="muted">
                No payments yet.
              </td>
            </tr>
          )}
        </tbody>
      </table>

      <h3>Refunds</h3>
      <table>
        <thead>
          <tr>
            <th>Credit note</th>
            <th>Date</th>
            <th>Amount</th>
            <th>Reason</th>
          </tr>
        </thead>
        <tbody>
          {overview.refunds.map((refund) => (
            <tr key={refund.id}>
              <td>{refund.number}</td>
              <td>{formatDate(refund.created_at)}</td>
              <td>{formatMoney(refund.amount_minor, refund.currency)}</td>
              <td>{refund.reason ?? "—"}</td>
            </tr>
          ))}
          {overview.refunds.length === 0 && (
            <tr>
              <td colSpan={4} className="muted">
                No refunds yet.
              </td>
            </tr>
          )}
        </tbody>
      </table>

      <h3>Recent activity</h3>
      <ul className="activity">
        {activity.map((item) => (
          <li key={item.key}>
            <span className="muted">{formatDate(item.at)}</span> — {item.text}
          </li>
        ))}
        {activity.length === 0 && <li className="muted">Nothing recorded yet.</li>}
      </ul>

      <p>
        <Link to="/admin/users">Back to users</Link>
      </p>
    </Section>
  );
}
