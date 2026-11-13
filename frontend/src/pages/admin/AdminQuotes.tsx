import { useCallback, useEffect, useState } from "react";

import { ApiError } from "../../api/client";
import { quotesApi } from "../../api/endpoints";
import type { Quote } from "../../api/types";
import { ErrorNote, Section, StatusBadge } from "../../components/ui";
import { formatDate, formatMoney } from "../../lib/format";

export function AdminQuotes() {
  const [quotes, setQuotes] = useState<Quote[] | null>(null);
  const [error, setError] = useState<string | null>(null);

  const reload = useCallback(async () => {
    try {
      setQuotes(await quotesApi.list());
    } catch (err) {
      setError(err instanceof ApiError ? err.message : String((err as Error).message));
    }
  }, []);

  useEffect(() => {
    void reload();
  }, [reload]);

  async function act(quote: Quote, action: "send" | "accept" | "decline") {
    setError(null);
    try {
      await quotesApi[action](quote.id);
      await reload();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : String((err as Error).message));
    }
  }

  if (quotes === null) {
    if (error !== null) {
      return (
        <Section title="Quotes">
          <ErrorNote message={error} />
        </Section>
      );
    }
    return <p className="muted">Loading quotes…</p>;
  }

  return (
    <Section title="Quotes">
      <ErrorNote message={error} />
      <table>
        <thead>
          <tr>
            <th>Quote</th>
            <th>Customer</th>
            <th>Qty</th>
            <th>Subtotal</th>
            <th>Discount</th>
            <th>Tax</th>
            <th>Total</th>
            <th>Status</th>
            <th>Expires</th>
            <th>Actions</th>
          </tr>
        </thead>
        <tbody>
          {quotes.map((quote) => (
            <tr key={quote.id}>
              <td>
                <code>{quote.id.slice(0, 8)}</code>
              </td>
              <td>
                <code>{quote.customer_id.slice(0, 8)}</code>
              </td>
              <td>{quote.quantity}</td>
              <td>{formatMoney(quote.subtotal_minor, quote.currency)}</td>
              <td>{formatMoney(quote.discount_minor, quote.currency)}</td>
              <td>{formatMoney(quote.tax_minor, quote.currency)}</td>
              <td>
                <strong>{formatMoney(quote.total_minor, quote.currency)}</strong>
              </td>
              <td>
                <StatusBadge value={quote.status} />
              </td>
              <td>{formatDate(quote.expires_at)}</td>
              <td>
                {quote.status === "draft" && (
                  <button type="button" onClick={() => act(quote, "send")}>
                    Send
                  </button>
                )}
                {quote.status === "sent" && (
                  <>
                    <button type="button" onClick={() => act(quote, "accept")}>
                      Accept
                    </button>
                    <button type="button" onClick={() => act(quote, "decline")}>
                      Decline
                    </button>
                  </>
                )}
              </td>
            </tr>
          ))}
          {quotes.length === 0 && (
            <tr>
              <td colSpan={10} className="muted">
                No quotes yet.
              </td>
            </tr>
          )}
        </tbody>
      </table>
    </Section>
  );
}
