import { useCallback, useEffect, useState } from "react";

import { ApiError } from "../../api/client";
import { invoicesApi, paymentsApi } from "../../api/endpoints";
import type { Invoice } from "../../api/types";
import {
  EmptyState,
  ErrorNote,
  Section,
  Skeleton,
  StatusBadge,
} from "../../components/ui";
import { formatDate, formatMoney } from "../../lib/format";
import { saveBlob } from "../../lib/download";

export function CustomerInvoices() {
  const [invoices, setInvoices] = useState<Invoice[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [payingId, setPayingId] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  const reload = useCallback(async () => {
    try {
      setInvoices(await invoicesApi.list());
    } catch (err) {
      setError(err instanceof ApiError ? err.message : String((err as Error).message));
    }
  }, []);

  useEffect(() => {
    void reload();
  }, [reload]);

  async function pay(invoice: Invoice) {
    setError(null);
    setNotice(null);
    setPayingId(invoice.id);
    try {
      const checkout = await paymentsApi.checkout(invoice.id, "mock");
      // The mock gateway completes through the signed webhook; in this phase
      // the checkout response confirms the intent was created.
      setNotice(
        `Payment started (ref ${checkout.payment.gateway_payment_id ?? ""}). ` +
          "Complete it in the mock checkout and your invoice updates automatically.",
      );
      await reload();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : String((err as Error).message));
    } finally {
      setPayingId(null);
    }
  }

  async function downloadPdf(invoice: Invoice) {
    setError(null);
    try {
      const { filename, blob } = await invoicesApi.pdf(invoice.id);
      saveBlob(filename ?? `${invoice.number}.pdf`, blob);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : String((err as Error).message));
    }
  }

  if (invoices === null) {
    if (error !== null) {
      return (
        <Section title="My invoices">
          <ErrorNote message={error} />
        </Section>
      );
    }
    return <Skeleton rows={3} />;
  }

  return (
    <Section title="My invoices">
      <ErrorNote message={error} />
      {notice !== null && <p className="notice-text">{notice}</p>}
      <table>
        <thead>
          <tr>
            <th>Number</th>
            <th>Period</th>
            <th>Total</th>
            <th>Paid</th>
            <th>Status</th>
            <th>Due</th>
            <th>Actions</th>
          </tr>
        </thead>
        <tbody>
          {invoices.map((invoice) => {
            const remaining = invoice.total_minor - invoice.amount_paid_minor;
            return (
              <tr key={invoice.id}>
                <td>
                  <code>{invoice.number}</code>
                </td>
                <td>
                  {formatDate(invoice.period_start)} – {formatDate(invoice.period_end)}
                </td>
                <td>{formatMoney(invoice.total_minor, invoice.currency)}</td>
                <td>{formatMoney(invoice.amount_paid_minor, invoice.currency)}</td>
                <td>
                  <StatusBadge value={invoice.status} />
                </td>
                <td>{formatDate(invoice.due_date)}</td>
                <td>
                  <button type="button" onClick={() => void downloadPdf(invoice)}>
                    PDF
                  </button>
                  {invoice.status === "open" && remaining > 0 && (
                    <button
                      type="button"
                      disabled={payingId === invoice.id}
                      onClick={() => pay(invoice)}
                    >
                      {payingId === invoice.id ? "Starting…" : "Pay now"}
                    </button>
                  )}
                </td>
              </tr>
            );
          })}
          {invoices.length === 0 && (
            <tr>
              <td colSpan={7}>
                <EmptyState
                  title="No invoices yet"
                  hint="Invoices appear here once a subscription is billed."
                />
              </td>
            </tr>
          )}
        </tbody>
      </table>
    </Section>
  );
}
