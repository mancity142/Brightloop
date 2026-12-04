import { useEffect, useState, type FormEvent } from "react";

import { catalogApi } from "../../api/endpoints";
import type {
  Plan,
  Price,
  Product,
  TaxRate,
  UsagePrice,
} from "../../api/types";
import { ErrorNote, Section, Skeleton } from "../../components/ui";
import { formatBasisPoints, formatMoney } from "../../lib/format";

interface CatalogState {
  products: Product[];
  plans: Record<string, Plan[]>;
  prices: Record<string, Price[]>;
  usagePrices: Record<string, UsagePrice[]>;
  taxes: TaxRate[];
}

const PAGE_SIZE = 50;

export function AdminCatalog() {
  const [state, setState] = useState<CatalogState | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [page, setPage] = useState(0);
  const [hasMore, setHasMore] = useState(false);
  const [formError, setFormError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const [planId, setPlanId] = useState("");
  const [metricKey, setMetricKey] = useState("");
  const [unitAmount, setUnitAmount] = useState("10");
  const [included, setIncluded] = useState("0");
  const [currency, setCurrency] = useState("INR");

  useEffect(() => {
    let cancelled = false;
    (async () => {
      try {
        const products = await catalogApi.listProducts(page * PAGE_SIZE, PAGE_SIZE);
        if (!cancelled) setHasMore(products.length === PAGE_SIZE);
        const plans: Record<string, Plan[]> = {};
        const prices: Record<string, Price[]> = {};
        const usagePrices: Record<string, UsagePrice[]> = {};
        for (const product of products) {
          plans[product.id] = await catalogApi.listPlans(product.id);
        }
        for (const planList of Object.values(plans)) {
          for (const plan of planList) {
            prices[plan.id] = await catalogApi.listPrices(plan.id);
            usagePrices[plan.id] = await catalogApi.listUsagePrices(plan.id);
          }
        }
        const taxes = await catalogApi.listTaxes();
        if (!cancelled) setState({ products, plans, prices, usagePrices, taxes });
      } catch (err) {
        if (!cancelled) setError(String((err as Error).message));
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [page]);

  async function addUsagePrice(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (planId === "" || metricKey.trim() === "" || saving) return;
    setSaving(true);
    setFormError(null);
    try {
      const created = await catalogApi.createUsagePrice(planId, {
        currency,
        metric_key: metricKey.trim(),
        unit_amount_minor: Number(unitAmount),
        included_quantity: Number(included),
      });
      setState((current) =>
        current === null
          ? current
          : {
              ...current,
              usagePrices: {
                ...current.usagePrices,
                [planId]: [...(current.usagePrices[planId] ?? []), created],
              },
            },
      );
      setMetricKey("");
    } catch (err) {
      setFormError(String((err as Error).message));
    } finally {
      setSaving(false);
    }
  }

  async function archiveUsagePrice(price: UsagePrice) {
    setFormError(null);
    try {
      const archived = await catalogApi.archiveUsagePrice(price.id);
      setState((current) =>
        current === null
          ? current
          : {
              ...current,
              usagePrices: {
                ...current.usagePrices,
                [price.plan_id]: (current.usagePrices[price.plan_id] ?? []).map(
                  (row) => (row.id === archived.id ? archived : row),
                ),
              },
            },
      );
    } catch (err) {
      setFormError(String((err as Error).message));
    }
  }

  if (error !== null) return <ErrorNote message={error} />;
  if (state === null) return <Skeleton rows={4} />;

  const allPlans = Object.values(state.plans).flat();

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
              <th>Metered</th>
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
                  <td>
                    {(state.usagePrices[plan.id] ?? []).filter(
                      (price) => price.archived_at === null,
                    ).length === 0 && <span className="muted">-</span>}
                    {(state.usagePrices[plan.id] ?? [])
                      .filter((price) => price.archived_at === null)
                      .map((price) => (
                        <div key={price.id}>
                          {price.metric_key}:{" "}
                          {formatMoney(price.unit_amount_minor, price.currency)}
                          /unit
                          {price.included_quantity > 0 &&
                            ` (${price.included_quantity} free)`}
                          {" "}
                          <button
                            type="button"
                            className="link"
                            onClick={() => archiveUsagePrice(price)}
                          >
                            Archive
                          </button>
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
      <Section title="Metered usage prices">
        <p className="muted">
          Metered prices bill usage in arrears at the end of each period. The
          price in force when a period starts governs that whole period; a
          mid-period change applies from the next period. Archiving keeps the
          old price for periods it already governed.
        </p>
        <form onSubmit={addUsagePrice}>
          <label htmlFor="usage-plan">Plan</label>
          <select
            id="usage-plan"
            value={planId}
            onChange={(event) => setPlanId(event.target.value)}
          >
            <option value="">Select a plan</option>
            {allPlans.map((plan) => (
              <option key={plan.id} value={plan.id}>
                {plan.name}
              </option>
            ))}
          </select>
          <label htmlFor="usage-metric">Metric key</label>
          <input
            id="usage-metric"
            value={metricKey}
            onChange={(event) => setMetricKey(event.target.value)}
            placeholder="api.calls"
          />
          <label htmlFor="usage-unit">Unit amount (minor)</label>
          <input
            id="usage-unit"
            type="number"
            min={1}
            value={unitAmount}
            onChange={(event) => setUnitAmount(event.target.value)}
          />
          <label htmlFor="usage-included">Included per period</label>
          <input
            id="usage-included"
            type="number"
            min={0}
            value={included}
            onChange={(event) => setIncluded(event.target.value)}
          />
          <label htmlFor="usage-currency">Currency</label>
          <input
            id="usage-currency"
            value={currency}
            maxLength={3}
            onChange={(event) => setCurrency(event.target.value.toUpperCase())}
          />
          <button
            type="submit"
            disabled={
              saving || planId === "" || metricKey.trim() === ""
            }
          >
            {saving ? "Adding…" : "Add metered price"}
          </button>
        </form>
        <ErrorNote message={formError} />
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
