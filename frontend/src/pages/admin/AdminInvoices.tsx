import { useCallback, useEffect, useState } from "react";

import { ApiError } from "../../api/client";
import { invoicesApi } from "../../api/endpoints";
import type { Invoice } from "../../api/types";
import { ErrorNote, Section, Skeleton, StatusBadge } from "../../components/ui";
import { formatDate, formatMoney } from "../../lib/format";
import { saveBlob } from "../../lib/download";

export function AdminInvoices() {
  const [invoices, setInvoices] = useState<Invoice[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  // Per-invoice manual payment form state.
  const [amountDraft, setAmountDraft] = useState<Record<string, string>>({});
  const [noteDraft, setNoteDraft] = useState<Record<string, string>>({});
  // Per-invoice refund form state (paid invoices only).
  const [refundDraft, setRefundDraft] = useState<Record<string, string>>({});
  const [reasonDraft, setReasonDraft] = useState<Record<string, string>>({});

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

  async function voidInvoice(invoice: Invoice) {
    setError(null);
    try {
      await invoicesApi.void(invoice.id);
      await reload();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : String((err as Error).message));
    }
  }

  async function recordPayment(invoice: Invoice) {
    setError(null);
    const amount = Number(amountDraft[invoice.id] ?? "");
    if (!Number.isInteger(amount) || amount <= 0) {
      setError("Enter the payment amount as a positive integer in minor units.");
      return;
    }
    try {
      await invoicesApi.recordManualPayment(
        invoice.id,
        amount,
        noteDraft[invoice.id] || null,
      );
      setAmountDraft((draft) => ({ ...draft, [invoice.id]: "" }));
      setNoteDraft((draft) => ({ ...draft, [invoice.id]: "" }));
      await reload();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : String((err as Error).message));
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

  async function recordRefund(invoice: Invoice) {
    setError(null);
    const amount = Number(refundDraft[invoice.id] ?? "");
    if (!Number.isInteger(amount) || amount <= 0) {
      setError("Enter the refund amount as a positive integer in minor units.");
      return;
    }
    try {
      await invoicesApi.recordRefund(
        invoice.id,
        amount,
        reasonDraft[invoice.id] || null,
      );
      setRefundDraft((draft) => ({ ...draft, [invoice.id]: "" }));
      setReasonDraft((draft) => ({ ...draft, [invoice.id]: "" }));
      await reload();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : String((err as Error).message));
    }
  }

  if (invoices === null) {
    if (error !== null) {
      return (
        <Section title="Invoices">
          <ErrorNote message={error} />
        </Section>
      );
    }
    return <Skeleton rows={4} />;
  }

  return (
    <Section title="Invoices">
      <ErrorNote message={error} />
      <table>
        <thead>
          <tr>
            <th>Number</th>
            <th>Period</th>
            <th>Total</th>
            <th>Paid</th>
            <th>Remaining</th>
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
                  {invoice.status === "open"
                    ? formatMoney(remaining, invoice.currency)
                    : "-"}
                </td>
                <td>
                  <StatusBadge value={invoice.status} />
                </td>
                <td>{formatDate(invoice.due_date)}</td>
                <td>
                  <button type="button" onClick={() => void downloadPdf(invoice)}>
                    PDF
                  </button>
                  {invoice.status === "open" && (
                    <div className="inline-form">
                      <input
                        type="number"
                        placeholder="Amount (minor)"
                        min={1}
                        value={amountDraft[invoice.id] ?? ""}
                        onChange={(e) =>
                          setAmountDraft((d) => ({
                            ...d,
                            [invoice.id]: e.target.value,
                          }))
                        }
                      />
                      <input
                        type="text"
                        placeholder="Note (optional)"
                        value={noteDraft[invoice.id] ?? ""}
                        onChange={(e) =>
                          setNoteDraft((d) => ({ ...d, [invoice.id]: e.target.value }))
                        }
                      />
                      <button type="button" onClick={() => recordPayment(invoice)}>
                        Record payment
                      </button>
                      <button type="button" onClick={() => voidInvoice(invoice)}>
                        Void
                      </button>
                    </div>
                  )}
                  {invoice.status === "paid" && (
                    <div className="inline-form">
                      <input
                        type="number"
                        placeholder="Refund (minor)"
                        min={1}
                        value={refundDraft[invoice.id] ?? ""}
                        onChange={(e) =>
                          setRefundDraft((d) => ({
                            ...d,
                            [invoice.id]: e.target.value,
                          }))
                        }
                      />
                      <input
                        type="text"
                        placeholder="Reason (optional)"
                        value={reasonDraft[invoice.id] ?? ""}
                        onChange={(e) =>
                          setReasonDraft((d) => ({
                            ...d,
                            [invoice.id]: e.target.value,
                          }))
                        }
                      />
                      <button type="button" onClick={() => recordRefund(invoice)}>
                        Refund
                      </button>
                    </div>
                  )}
                </td>
              </tr>
            );
          })}
          {invoices.length === 0 && (
            <tr>
              <td colSpan={8} className="muted">
                No invoices yet.
              </td>
            </tr>
          )}
        </tbody>
      </table>
    </Section>
  );
}
