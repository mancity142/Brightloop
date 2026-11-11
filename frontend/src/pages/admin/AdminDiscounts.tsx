import { useEffect, useState } from "react";

import { ApiError } from "../../api/client";
import { discountsApi } from "../../api/endpoints";
import type { Discount } from "../../api/types";
import { ErrorNote, Section } from "../../components/ui";
import { formatDate, titleCase } from "../../lib/format";

export function AdminDiscounts() {
  const [discounts, setDiscounts] = useState<Discount[] | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    discountsApi
      .list()
      .then((list) => {
        if (!cancelled) setDiscounts(list);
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
  }, []);

  if (error !== null) return <ErrorNote message={error} />;
  if (discounts === null) return <p className="muted">Loading discounts…</p>;

  return (
    <Section title="Discounts">
      <table>
        <thead>
          <tr>
            <th>Code</th>
            <th>Name</th>
            <th>Type</th>
            <th>Value</th>
            <th>Duration</th>
            <th>Redemptions</th>
            <th>Expires</th>
            <th>Active</th>
          </tr>
        </thead>
        <tbody>
          {discounts.map((discount) => (
            <tr key={discount.id}>
              <td>
                <code>{discount.code}</code>
              </td>
              <td>{discount.name}</td>
              <td>{titleCase(discount.type)}</td>
              <td>
                {discount.type === "percent"
                  ? `${discount.value / 100}%`
                  : `${discount.value} ${discount.currency ?? ""} (minor)`}
              </td>
              <td>{titleCase(discount.duration)}</td>
              <td>
                {discount.times_redeemed}
                {discount.max_redemptions !== null
                  ? ` / ${discount.max_redemptions}`
                  : ""}
              </td>
              <td>{formatDate(discount.expires_at)}</td>
              <td>{discount.is_active ? "yes" : "no"}</td>
            </tr>
          ))}
          {discounts.length === 0 && (
            <tr>
              <td colSpan={8} className="muted">
                No discounts yet.
              </td>
            </tr>
          )}
        </tbody>
      </table>
    </Section>
  );
}
