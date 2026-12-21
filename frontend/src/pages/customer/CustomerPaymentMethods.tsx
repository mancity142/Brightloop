import { useCallback, useEffect, useState } from "react";

import { ApiError } from "../../api/client";
import { paymentMethodsApi } from "../../api/endpoints";
import type {
  PaymentMethodAttach,
  SavedPaymentMethod,
} from "../../api/types";
import {
  EmptyState,
  ErrorNote,
  Section,
  Skeleton,
  StatusBadge,
  useToast,
} from "../../components/ui";
import { formatDate } from "../../lib/format";

const GATEWAYS: PaymentMethodAttach["gateway"][] = [
  "mock",
  "chaos",
  "razorpay",
  "stripe",
];

const BRANDS = ["visa", "mastercard", "amex", "rupay", "discover", "other"];

/** Customer portal: saved, tokenized payment methods.
 *
 * The portal never asks for a card number or CVV. Attaching a method receives
 * the opaque token the gateway's hosted setup flow produced; the remaining
 * fields (brand, last4, expiry) are display metadata. */
export function CustomerPaymentMethods() {
  const toast = useToast();
  const [methods, setMethods] = useState<SavedPaymentMethod[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busyId, setBusyId] = useState<string | null>(null);

  const [gateway, setGateway] = useState<PaymentMethodAttach["gateway"]>("mock");
  const [token, setToken] = useState("");
  const [brand, setBrand] = useState("visa");
  const [last4, setLast4] = useState("");
  const [expMonth, setExpMonth] = useState("");
  const [expYear, setExpYear] = useState("");
  const [makeDefault, setMakeDefault] = useState(true);

  const reload = useCallback(async () => {
    try {
      const rows = await paymentMethodsApi.list();
      setMethods(rows.filter((row) => row.status === "active"));
    } catch (err) {
      setError(
        err instanceof ApiError ? err.message : String((err as Error).message),
      );
    }
  }, []);

  useEffect(() => {
    void reload();
  }, [reload]);

  function reportError(err: unknown): void {
    setError(
      err instanceof ApiError ? err.message : String((err as Error).message),
    );
  }

  async function onAttach(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setError(null);
    const trimmedLast4 = last4.trim();
    if (trimmedLast4 !== "" && !/^\d{4}$/.test(trimmedLast4)) {
      setError("Last 4 must be exactly four digits.");
      return;
    }
    const month = expMonth === "" ? null : Number(expMonth);
    const year = expYear === "" ? null : Number(expYear);
    if (month !== null && (!Number.isInteger(month) || month < 1 || month > 12)) {
      setError("Expiry month must be between 1 and 12.");
      return;
    }
    if (year !== null && (!Number.isInteger(year) || year < 2000 || year > 2100)) {
      setError("Expiry year looks invalid.");
      return;
    }
    try {
      await paymentMethodsApi.attach({
        gateway,
        gateway_method_id: token.trim(),
        brand: brand === "" ? null : brand,
        last4: trimmedLast4 === "" ? null : trimmedLast4,
        exp_month: month,
        exp_year: year,
        make_default: makeDefault,
      });
      setToken("");
      setLast4("");
      setExpMonth("");
      setExpYear("");
      toast("Payment method saved");
      await reload();
    } catch (err) {
      reportError(err);
    }
  }

  async function onSetDefault(method: SavedPaymentMethod) {
    setBusyId(method.id);
    setError(null);
    try {
      await paymentMethodsApi.setDefault(method.id);
      toast("Default payment method updated");
      await reload();
    } catch (err) {
      reportError(err);
    } finally {
      setBusyId(null);
    }
  }

  async function onRemove(method: SavedPaymentMethod) {
    setBusyId(method.id);
    setError(null);
    try {
      await paymentMethodsApi.remove(method.id);
      toast("Payment method removed");
      await reload();
    } catch (err) {
      reportError(err);
    } finally {
      setBusyId(null);
    }
  }

  if (methods === null) {
    if (error !== null) {
      return (
        <Section title="Payment methods">
          <ErrorNote message={error} />
        </Section>
      );
    }
    return <Skeleton rows={3} />;
  }

  return (
    <>
      <Section title="Payment methods">
        <p className="muted">
          Saved cards are stored as gateway tokens only. Brightloop never sees
          or stores your full card number or CVV.
        </p>
        <ErrorNote message={error} />
        <table>
          <thead>
            <tr>
              <th>Method</th>
              <th>Expiry</th>
              <th>Status</th>
              <th>Actions</th>
            </tr>
          </thead>
          <tbody>
            {methods.map((method) => (
              <tr key={method.id}>
                <td>
                  <strong>{method.brand ?? "Card"}</strong>
                  {method.last4 !== null && <> •••• {method.last4}</>}
                  <div className="muted">Gateway: {method.gateway}</div>
                </td>
                <td>
                  {method.exp_month !== null && method.exp_year !== null
                    ? `${String(method.exp_month).padStart(2, "0")}/${method.exp_year}`
                    : "—"}
                </td>
                <td>
                  {method.is_default ? (
                    <StatusBadge value="default" />
                  ) : (
                    <StatusBadge value={method.status} />
                  )}
                  <div className="muted">Added {formatDate(method.created_at)}</div>
                </td>
                <td>
                  {!method.is_default && (
                    <button
                      type="button"
                      disabled={busyId === method.id}
                      onClick={() => void onSetDefault(method)}
                    >
                      Set default
                    </button>
                  )}{" "}
                  <button
                    type="button"
                    disabled={busyId === method.id}
                    onClick={() => void onRemove(method)}
                  >
                    Remove
                  </button>
                </td>
              </tr>
            ))}
            {methods.length === 0 && (
              <tr>
                <td colSpan={4}>
                  <EmptyState
                    title="No saved payment methods"
                    hint="Add a card below to make renewals automatic."
                  />
                </td>
              </tr>
            )}
          </tbody>
        </table>
      </Section>

      <Section title="Add a payment method">
        <p className="muted">
          Complete the gateway&apos;s hosted setup flow to obtain a token, then
          paste the token here. Do not enter a card number or CVV.
        </p>
        <form onSubmit={(event) => void onAttach(event)}>
          <label htmlFor="pm-gateway">Gateway</label>
          <select
            id="pm-gateway"
            value={gateway}
            onChange={(event) =>
              setGateway(event.target.value as PaymentMethodAttach["gateway"])
            }
          >
            {GATEWAYS.map((name) => (
              <option key={name} value={name}>
                {name}
              </option>
            ))}
          </select>

          <label htmlFor="pm-token">Gateway token</label>
          <input
            id="pm-token"
            type="text"
            required
            value={token}
            onChange={(event) => setToken(event.target.value)}
            placeholder="pm_..."
            autoComplete="off"
          />

          <label htmlFor="pm-brand">Brand</label>
          <select
            id="pm-brand"
            value={brand}
            onChange={(event) => setBrand(event.target.value)}
          >
            {BRANDS.map((name) => (
              <option key={name} value={name}>
                {name}
              </option>
            ))}
          </select>

          <label htmlFor="pm-last4">Last 4 digits</label>
          <input
            id="pm-last4"
            type="text"
            inputMode="numeric"
            maxLength={4}
            value={last4}
            onChange={(event) => setLast4(event.target.value)}
            placeholder="4242"
            autoComplete="off"
          />

          <label htmlFor="pm-exp-month">Expiry month</label>
          <input
            id="pm-exp-month"
            type="number"
            min={1}
            max={12}
            value={expMonth}
            onChange={(event) => setExpMonth(event.target.value)}
            placeholder="12"
          />

          <label htmlFor="pm-exp-year">Expiry year</label>
          <input
            id="pm-exp-year"
            type="number"
            min={2000}
            max={2100}
            value={expYear}
            onChange={(event) => setExpYear(event.target.value)}
            placeholder="2030"
          />

          <label htmlFor="pm-default" style={{ display: "inline-flex", gap: "0.5rem" }}>
            <input
              id="pm-default"
              type="checkbox"
              checked={makeDefault}
              onChange={(event) => setMakeDefault(event.target.checked)}
            />
            Make this my default payment method
          </label>

          <div style={{ marginTop: "0.75rem" }}>
            <button type="submit" disabled={token.trim() === ""}>
              Save payment method
            </button>
          </div>
        </form>
      </Section>
    </>
  );
}
