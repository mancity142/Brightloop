import { useCallback, useEffect, useState } from "react";

import { ApiError } from "../../api/client";
import { invoicesApi } from "../../api/endpoints";
import type { Invoice, PaymentMethod } from "../../api/types";
import { ErrorNote, Section, Skeleton, StatusBadge } from "../../components/ui";
import { formatDate, formatMoney } from "../../lib/format";
import { saveBlob } from "../../lib/download";

const PAYMENT_METHODS: PaymentMethod[] = [
  "bank_transfer",
  "cash",
  "check",
  "wire",
  "card",
  "upi",
  "other",
];

export function AdminInvoices() {
  const [invoices, setInvoices] = useState<Invoice[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  // Reporting filters (Sprint 2): status and issue-date window.
  const [statusFilter, setStatusFilter] = useState<"" | Invoice["status"]>("");
  const [startFilter, setStartFilter] = useState("");
  const [endFilter, setEndFilter] = useState("");
  // Per-invoice manual payment form state.
  const [amountDraft, setAmountDraft] = useState<Record<string, string>>({});
  const [noteDraft, setNoteDraft] = useState<Record<string, string>>({});
  const [methodDraft, setMethodDraft] = useState<Record<string, PaymentMethod>>(
    {},
  );
  const [dateDraft, setDateDraft] = useState<Record<string, string>>({});
  // Per-invoice refund form state (paid invoices only).
  const [refundDraft, setRefundDraft] = useState<Record<string, string>>({});
  const [reasonDraft, setReasonDraft] = useState<Record<string, string>>({});

  const reload = useCallback(async () => {
    try {
      setInvoices(
        await invoicesApi.list({
          invoice_status: statusFilter === "" ? undefined : statusFilter,
          start_date:
            startFilter === "" ? undefined : `${startFilter}T00:00:00Z`,
          end_date: endFilter === "" ? undefined : `${endFilter}T23:59:59Z`,
        }),
      );
    } catch (err) {
      setError(err instanceof ApiError ? err.message : String((err as Error).message));
    }
  }, [statusFilter, startFilter, endFilter]);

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

  async function sendInvoice(invoice: Invoice) {
    setError(null);
    try {
      await invoicesApi.send(invoice.id);
      await reload();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : String((err as Error).message));
    }
  }

  async function recordPayment(invoice: Invoice) {
    setError(null);
    const amountText = amountDraft[invoice.id] ?? "";
    const amount = Number(amountText);
    if (!Number.isInteger(amount) || amount <= 0) {
      setError("Enter the payment amount as a positive integer in minor units.");
      return;
    }
    const method = methodDraft[invoice.id] ?? "bank_transfer";
    const dateValue = dateDraft[invoice.id] ?? "";
    const paymentDate =
      dateValue === "" ? null : new Date(`${dateValue}T12:00:00Z`).toISOString();
    try {
      await invoicesApi.recordManualPayment(
        invoice.id,
        amount,
        noteDraft[invoice.id] || null,
        method,
        paymentDate,
      );
      // Only clear the fields this request submitted: a draft the user typed
      // while the request was in flight must not be wiped by the late reply.
      setAmountDraft((draft) =>
        draft[invoice.id] === amountText
          ? { ...draft, [invoice.id]: "" }
          : draft,
      );
      setNoteDraft((draft) => ({ ...draft, [invoice.id]: "" }));
      setMethodDraft((draft) => ({ ...draft, [invoice.id]: "bank_transfer" }));
      setDateDraft((draft) => ({ ...draft, [invoice.id]: "" }));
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
    const amountText = refundDraft[invoice.id] ?? "";
    const amount = Number(amountText);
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
      // Only clear the fields this request submitted: the list reload can
      // resolve while the user is already typing the next refund.
      setRefundDraft((draft) =>
        draft[invoice.id] === amountText
          ? { ...draft, [invoice.id]: "" }
          : draft,
      );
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
      <div className="inline-form" role="group" aria-label="Invoice filters">
        <label htmlFor="invoice-status-filter">Status</label>
        <select
          id="invoice-status-filter"
          value={statusFilter}
          onChange={(event) =>
            setStatusFilter(event.target.value as "" | Invoice["status"])
          }
        >
          <option value="">All statuses</option>
          <option value="open">Open</option>
          <option value="paid">Paid</option>
          <option value="void">Void</option>
        </select>
        <label htmlFor="invoice-start-filter">Issued from</label>
        <input
          id="invoice-start-filter"
          type="date"
          value={startFilter}
          onChange={(event) => setStartFilter(event.target.value)}
        />
        <label htmlFor="invoice-end-filter">Issued to</label>
        <input
          id="invoice-end-filter"
          type="date"
          value={endFilter}
          onChange={(event) => setEndFilter(event.target.value)}
        />
      </div>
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
            <th>Sent</th>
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
                  {invoice.line_items.length > 0 && (
                    <ul className="line-items">
                      {invoice.line_items.map((line) => (
                        <li key={line.id}>
                          {line.quantity} × {line.description}
                          {line.variant_label !== null &&
                            ` (${line.variant_label})`}{" "}
                          = {formatMoney(line.amount_minor, invoice.currency)}
                        </li>
                      ))}
                    </ul>
                  )}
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
                <td>{formatDate(invoice.sent_at)}</td>
                <td>
                  <button type="button" onClick={() => void downloadPdf(invoice)}>
                    PDF
                  </button>
                  {invoice.status !== "void" && (
                    <button type="button" onClick={() => void sendInvoice(invoice)}>
                      {invoice.sent_at === null ? "Send" : "Resend"}
                    </button>
                  )}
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
                      <select
                        aria-label={`Payment method for ${invoice.number}`}
                        value={methodDraft[invoice.id] ?? "bank_transfer"}
                        onChange={(e) =>
                          setMethodDraft((d) => ({
                            ...d,
                            [invoice.id]: e.target.value as PaymentMethod,
                          }))
                        }
                      >
                        {PAYMENT_METHODS.map((method) => (
                          <option key={method} value={method}>
                            {method}
                          </option>
                        ))}
                      </select>
                      <input
                        type="date"
                        aria-label={`Payment date for ${invoice.number}`}
                        value={dateDraft[invoice.id] ?? ""}
                        onChange={(e) =>
                          setDateDraft((d) => ({ ...d, [invoice.id]: e.target.value }))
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
              <td colSpan={9} className="muted">
                No invoices match these filters.
              </td>
            </tr>
          )}
        </tbody>
      </table>
    </Section>
  );
}
