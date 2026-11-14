import { useEffect, useState } from "react";

import { catalogApi } from "../../api/endpoints";
import type { Plan, Price, Product, TaxRate } from "../../api/types";
import { ErrorNote, Section } from "../../components/ui";
import { formatBasisPoints, formatMoney } from "../../lib/format";

interface CatalogState {
  products: Product[];
  plans: Record<string, Plan[]>;
  prices: Record<string, Price[]>;
  taxes: TaxRate[];
}

const PAGE_SIZE = 50;

export function AdminCatalog() {
  const [state, setState] = useState<CatalogState | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [page, setPage] = useState(0);
  const [hasMore, setHasMore] = useState(false);

  useEffect(() => {
    let cancelled = false;
    (async () => {
      try {
        const products = await catalogApi.listProducts(page * PAGE_SIZE, PAGE_SIZE);
        if (!cancelled) setHasMore(products.length === PAGE_SIZE);
        const plans: Record<string, Plan[]> = {};
        const prices: Record<string, Price[]> = {};
        for (const product of products) {
          plans[product.id] = await catalogApi.listPlans(product.id);
        }
        for (const planList of Object.values(plans)) {
          for (const plan of planList) {
            prices[plan.id] = await catalogApi.listPrices(plan.id);
          }
        }
        const taxes = await catalogApi.listTaxes();
        if (!cancelled) setState({ products, plans, prices, taxes });
      } catch (err) {
        if (!cancelled) setError(String((err as Error).message));
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [page]);

  if (error !== null) return <ErrorNote message={error} />;
  if (state === null) return <p className="muted">Loading catalog…</p>;

  return (
    <>
      <Section title="Products & plans">
        <table>
          <thead>
            <tr>
              <th>Product</th>
              <th>Plan</th>
              <th>Status</th>
              <th>Interval</th>
              <th>Trial</th>
              <th>Prices</th>
            </tr>
          </thead>
          <tbody>
            {state.products.flatMap((product) =>
              (state.plans[product.id] ?? []).map((plan) => (
                <tr key={plan.id}>
                  <td>{product.name}</td>
                  <td>{plan.name}</td>
                  <td>{plan.status}</td>
                  <td>
                    {plan.interval_count} {plan.interval_unit}(s)
                  </td>
                  <td>{plan.trial_days > 0 ? `${plan.trial_days} days` : "-"}</td>
                  <td>
                    {(state.prices[plan.id] ?? [])
                      .filter((price) => !price.is_archived)
                      .map((price) => (
                        <div key={price.id}>
                          {formatMoney(price.unit_amount_minor, price.currency)}
                        </div>
                      ))}
                  </td>
                </tr>
              )),
            )}
          </tbody>
        </table>
        <p className="muted">
          Showing products {page * PAGE_SIZE + 1}–
          {page * PAGE_SIZE + state.products.length} (newest first){" "}
          <button
            type="button"
            className="link"
            disabled={page === 0}
            onClick={() => setPage((p) => Math.max(0, p - 1))}
          >
            Previous
          </button>{" "}
          <button
            type="button"
            className="link"
            disabled={!hasMore}
            onClick={() => setPage((p) => p + 1)}
          >
            Next
          </button>
        </p>
      </Section>
      <Section title="Tax rates">
        <table>
          <thead>
            <tr>
              <th>Name</th>
              <th>Rate</th>
              <th>Jurisdiction</th>
              <th>Default</th>
              <th>Active</th>
            </tr>
          </thead>
          <tbody>
            {state.taxes.map((tax) => (
              <tr key={tax.id}>
                <td>{tax.name}</td>
                <td>{formatBasisPoints(tax.basis_points)}</td>
                <td>{tax.jurisdiction ?? "-"}</td>
                <td>{tax.is_default ? "yes" : "no"}</td>
                <td>{tax.is_active ? "yes" : "no"}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </Section>
    </>
  );
}
