import { useEffect, useState, type FormEvent } from "react";

import { catalogApi } from "../../api/endpoints";
import type {
  Plan,
  Price,
  Product,
  ProductVariant,
  StockMovement,
  TaxRate,
  UsagePrice,
  VariantStock,
} from "../../api/types";
import { ErrorNote, Section, Skeleton } from "../../components/ui";
import { formatBasisPoints, formatDate, formatMoney } from "../../lib/format";

interface CatalogState {
  products: Product[];
  plans: Record<string, Plan[]>;
  prices: Record<string, Price[]>;
  usagePrices: Record<string, UsagePrice[]>;
  variants: Record<string, ProductVariant[]>;
  stock: Record<string, VariantStock>;
  taxes: TaxRate[];
}

const PAGE_SIZE = 50;

function toIsoOrNull(value: string): string | null {
  if (value === "") return null;
  const parsed = new Date(value);
  return Number.isNaN(parsed.getTime()) ? null : parsed.toISOString();
}

function toLocalInput(value: string | null): string {
  if (value === null) return "";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return "";
  const offset = date.getTime() - date.getTimezoneOffset() * 60_000;
  return new Date(offset).toISOString().slice(0, 16);
}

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

  // Product cost price editing (Sprint 2).
  const [costDraft, setCostDraft] = useState<Record<string, string>>({});
  // Variant creation (Sprint 2).
  const [variantProductId, setVariantProductId] = useState("");
  const [variantName, setVariantName] = useState("");
  const [variantAttributeName, setVariantAttributeName] = useState("");
  const [variantAttributeValue, setVariantAttributeValue] = useState("");
  const [variantAdjustment, setVariantAdjustment] = useState("0");
  const [variantSeatsPerUnit, setVariantSeatsPerUnit] = useState("1");
  const [variantTrackInventory, setVariantTrackInventory] = useState(false);
  const [variantInitialStock, setVariantInitialStock] = useState("0");
  const [variantActive, setVariantActive] = useState(true);
  // Variant stock ledger / adjustments (Sprint 3).
  const [movementVariantId, setMovementVariantId] = useState("");
  const [stockDelta, setStockDelta] = useState("1");
  const [stockReason, setStockReason] = useState<
    "restock" | "correction" | "write_off"
  >("restock");
  const [stockNote, setStockNote] = useState("");
  const [movements, setMovements] = useState<StockMovement[]>([]);
  // Plan sell rules (Sprint 2).
  const [rulesPlanId, setRulesPlanId] = useState("");
  const [minimumQuantity, setMinimumQuantity] = useState("1");
  const [validFrom, setValidFrom] = useState("");
  const [validTo, setValidTo] = useState("");
  const [autoCloseOnEnd, setAutoCloseOnEnd] = useState(false);
  const [planStatus, setPlanStatus] = useState<Plan["status"]>("draft");

  useEffect(() => {
    let cancelled = false;
    (async () => {
      try {
        const products = await catalogApi.listProducts(page * PAGE_SIZE, PAGE_SIZE);
        if (!cancelled) setHasMore(products.length === PAGE_SIZE);
        const plans: Record<string, Plan[]> = {};
        const prices: Record<string, Price[]> = {};
        const usagePrices: Record<string, UsagePrice[]> = {};
        const variants: Record<string, ProductVariant[]> = {};
        for (const product of products) {
          plans[product.id] = await catalogApi.listPlans(product.id);
          variants[product.id] = await catalogApi.listVariants(product.id);
        }
        for (const planList of Object.values(plans)) {
          for (const plan of planList) {
            prices[plan.id] = await catalogApi.listPrices(plan.id);
            usagePrices[plan.id] = await catalogApi.listUsagePrices(plan.id);
          }
        }
        const taxes = await catalogApi.listTaxes();
        const allVariants = Object.values(variants).flat();
        const stock = Object.fromEntries(
          await Promise.all(
            allVariants.map(async (variant) => [
              variant.id,
              await catalogApi.getVariantStock(variant.id),
            ]),
          ),
        ) as Record<string, VariantStock>;
        if (!cancelled) {
          setState({ products, plans, prices, usagePrices, variants, stock, taxes });
          setCostDraft(
            Object.fromEntries(
              products.map((product) => [
                product.id,
                String(product.cost_price_minor),
              ]),
            ),
          );
          setVariantProductId((current) =>
            current === "" && products.length > 0 ? products[0].id : current,
          );
          const firstTracked = allVariants.find(
            (variant) => variant.track_inventory,
          );
          if (firstTracked !== undefined) {
            setMovementVariantId((current) => current || firstTracked.id);
          }
          const firstPlan = Object.values(plans).flat()[0];
          if (firstPlan !== undefined) {
            setRulesPlanId((current) => current || firstPlan.id);
          }
        }
      } catch (err) {
        if (!cancelled) setError(String((err as Error).message));
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [page]);

  useEffect(() => {
    if (movementVariantId === "") {
      setMovements([]);
      return;
    }
    let cancelled = false;
    (async () => {
      try {
        const rows =
          await catalogApi.listVariantStockMovements(movementVariantId);
        if (!cancelled) setMovements(rows);
      } catch (err) {
        if (!cancelled) setFormError(String((err as Error).message));
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [movementVariantId]);

  function loadRules(plan: Plan) {
    setRulesPlanId(plan.id);
    setMinimumQuantity(String(plan.minimum_quantity));
    setValidFrom(toLocalInput(plan.valid_from));
    setValidTo(toLocalInput(plan.valid_to));
    setAutoCloseOnEnd(plan.auto_close_on_end);
    setPlanStatus(plan.status);
  }

  async function saveCost(product: Product) {
    setFormError(null);
    const value = Number(costDraft[product.id] ?? "");
    if (!Number.isInteger(value) || value < 0) {
      setFormError("Cost price must be a non-negative integer in minor units.");
      return;
    }
    try {
      const updated = await catalogApi.updateProduct(product.id, {
        cost_price_minor: value,
      });
      setState((current) =>
        current === null
          ? current
          : {
              ...current,
              products: current.products.map((row) =>
                row.id === updated.id ? updated : row,
              ),
            },
      );
    } catch (err) {
      setFormError(String((err as Error).message));
    }
  }

  async function addVariant(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (variantProductId === "" || variantName.trim() === "" || saving) return;
    setSaving(true);
    setFormError(null);
    try {
      const initialStock = variantTrackInventory
        ? Number(variantInitialStock)
        : 0;
      const created = await catalogApi.createVariant(variantProductId, {
        name: variantName.trim(),
        attribute_name: variantAttributeName.trim() || null,
        attribute_value: variantAttributeValue.trim() || null,
        price_adjustment_minor: Number(variantAdjustment),
        seats_per_unit: Number(variantSeatsPerUnit),
        track_inventory: variantTrackInventory,
        stock_on_hand: initialStock,
        is_active: variantActive,
      });
      setState((current) =>
        current === null
          ? current
          : {
              ...current,
              variants: {
                ...current.variants,
                [variantProductId]: [
                  ...(current.variants[variantProductId] ?? []),
                  created,
                ],
              },
              stock: {
                ...current.stock,
                [created.id]: {
                  variant_id: created.id,
                  track_inventory: created.track_inventory,
                  seats_per_unit: created.seats_per_unit,
                  stock_on_hand: created.stock_on_hand,
                  reserved_seats: 0,
                  available_seats: created.track_inventory
                    ? created.stock_on_hand
                    : 0,
                },
              },
            },
      );
      if (created.track_inventory) setMovementVariantId(created.id);
      setVariantName("");
      setVariantAttributeName("");
      setVariantAttributeValue("");
      setVariantAdjustment("0");
      setVariantSeatsPerUnit("1");
      setVariantTrackInventory(false);
      setVariantInitialStock("0");
    } catch (err) {
      setFormError(String((err as Error).message));
    } finally {
      setSaving(false);
    }
  }

  async function adjustStock(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (movementVariantId === "" || saving) return;
    const delta = Number(stockDelta);
    if (!Number.isInteger(delta) || delta === 0) {
      setFormError("A stock movement must be a non-zero whole number.");
      return;
    }
    setSaving(true);
    setFormError(null);
    try {
      const updated = await catalogApi.adjustVariantStock(movementVariantId, {
        delta,
        reason: stockReason,
        note: stockNote.trim() || null,
      });
      setState((current) =>
        current === null
          ? current
          : {
              ...current,
              stock: { ...current.stock, [updated.variant_id]: updated },
              variants: Object.fromEntries(
                Object.entries(current.variants).map(([productId, rows]) => [
                  productId,
                  rows.map((row) =>
                    row.id === updated.variant_id
                      ? { ...row, stock_on_hand: updated.stock_on_hand }
                      : row,
                  ),
                ]),
              ),
            },
      );
      const rows =
        await catalogApi.listVariantStockMovements(movementVariantId);
      setMovements(rows);
      setStockDelta("1");
      setStockNote("");
    } catch (err) {
      setFormError(String((err as Error).message));
    } finally {
      setSaving(false);
    }
  }

  async function toggleVariant(variant: ProductVariant) {
    setFormError(null);
    try {
      const updated = await catalogApi.updateVariant(variant.id, {
        is_active: !variant.is_active,
      });
      setState((current) =>
        current === null
          ? current
          : {
              ...current,
              variants: {
                ...current.variants,
                [variant.product_id]: (
                  current.variants[variant.product_id] ?? []
                ).map((row) => (row.id === updated.id ? updated : row)),
              },
            },
      );
    } catch (err) {
      setFormError(String((err as Error).message));
    }
  }

  async function toggleTracking(variant: ProductVariant) {
    setFormError(null);
    try {
      const updated = await catalogApi.updateVariant(variant.id, {
        track_inventory: !variant.track_inventory,
      });
      const stock = await catalogApi.getVariantStock(updated.id);
      setState((current) =>
        current === null
          ? current
          : {
              ...current,
              variants: {
                ...current.variants,
                [variant.product_id]: (
                  current.variants[variant.product_id] ?? []
                ).map((row) => (row.id === updated.id ? updated : row)),
              },
              stock: { ...current.stock, [updated.id]: stock },
            },
      );
      if (updated.track_inventory) setMovementVariantId(updated.id);
    } catch (err) {
      setFormError(String((err as Error).message));
    }
  }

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

  async function savePlanRules(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (rulesPlanId === "" || saving) return;
    setSaving(true);
    setFormError(null);
    try {
      const from = toIsoOrNull(validFrom);
      const to = toIsoOrNull(validTo);
      const updated = await catalogApi.updatePlan(rulesPlanId, {
        minimum_quantity: Number(minimumQuantity),
        valid_from: from,
        valid_to: to,
        clear_valid_from: from === null,
        clear_valid_to: to === null,
        auto_close_on_end: autoCloseOnEnd,
        status: planStatus,
      });
      setState((current) =>
        current === null
          ? current
          : {
              ...current,
              plans: {
                ...current.plans,
                [updated.product_id]: (
                  current.plans[updated.product_id] ?? []
                ).map((row) => (row.id === updated.id ? updated : row)),
              },
            },
      );
    } catch (err) {
      setFormError(String((err as Error).message));
    } finally {
      setSaving(false);
    }
  }

  if (error !== null) return <ErrorNote message={error} />;
  if (state === null) return <Skeleton rows={4} />;

  const allPlans = Object.values(state.plans).flat();
  const trackedVariants = Object.values(state.variants)
    .flat()
    .filter((variant) => variant.track_inventory);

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
              <th>Sell rules</th>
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
                    <div>Min qty: {plan.minimum_quantity}</div>
                    {plan.valid_from !== null && (
                      <div>From {formatDate(plan.valid_from)}</div>
                    )}
                    {plan.valid_to !== null && (
                      <div>Until {formatDate(plan.valid_to)}</div>
                    )}
                    {plan.auto_close_on_end && (
                      <div className="muted">Auto-closes at end</div>
                    )}
                    <button
                      type="button"
                      className="link"
                      onClick={() => loadRules(plan)}
                    >
                      Edit rules
                    </button>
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

      <Section title="Product cost prices">
        <p className="muted">
          Cost price feeds margin reporting; it is integer minor units and
          never changes an issued invoice.
        </p>
        <table>
          <thead>
            <tr>
              <th>Product</th>
              <th>Cost price (minor)</th>
              <th>Action</th>
            </tr>
          </thead>
          <tbody>
            {state.products.map((product) => (
              <tr key={product.id}>
                <td>{product.name}</td>
                <td>
                  <input
                    type="number"
                    min={0}
                    aria-label={`Cost price for ${product.name}`}
                    value={
                      costDraft[product.id] ?? String(product.cost_price_minor)
                    }
                    onChange={(event) =>
                      setCostDraft((draft) => ({
                        ...draft,
                        [product.id]: event.target.value,
                      }))
                    }
                  />
                </td>
                <td>
                  <button type="button" onClick={() => saveCost(product)}>
                    Save cost
                  </button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </Section>

      <Section title="Product variants">
        <p className="muted">
          A variant adds a signed price adjustment to the plan price; quotes and
          subscriptions freeze the label and adjustment they were sold with.
          When inventory tracking is on, a variant also reserves seats and can
          only be sold while stock covers live subscriptions.
        </p>
        <table>
          <thead>
            <tr>
              <th>Product</th>
              <th>Variant</th>
              <th>Attribute</th>
              <th>Adjustment</th>
              <th>Seats / unit</th>
              <th>Stock</th>
              <th>Reserved</th>
              <th>Available</th>
              <th>Status</th>
              <th>Action</th>
            </tr>
          </thead>
          <tbody>
            {state.products.flatMap((product) =>
              (state.variants[product.id] ?? []).map((variant) => {
                const stock = state.stock[variant.id];
                return (
                  <tr key={variant.id}>
                    <td>{product.name}</td>
                    <td>{variant.name}</td>
                    <td>
                      {variant.attribute_name === null
                        ? "-"
                        : `${variant.attribute_name}: ${
                            variant.attribute_value ?? "-"
                          }`}
                    </td>
                    <td>
                      {formatMoney(
                        variant.price_adjustment_minor,
                        (state.prices[
                          (state.plans[product.id] ?? [])[0]?.id ?? ""
                        ] ?? [])[0]?.currency ?? "INR",
                      )}
                    </td>
                    <td>{variant.seats_per_unit}</td>
                    <td>
                      {variant.track_inventory
                        ? (stock?.stock_on_hand ?? variant.stock_on_hand)
                        : "untracked"}
                    </td>
                    <td>
                      {variant.track_inventory
                        ? (stock?.reserved_seats ?? 0)
                        : "-"}
                    </td>
                    <td>
                      {variant.track_inventory
                        ? (stock?.available_seats ?? variant.stock_on_hand)
                        : "-"}
                    </td>
                    <td>{variant.is_active ? "active" : "inactive"}</td>
                    <td>
                      <button
                        type="button"
                        onClick={() => toggleVariant(variant)}
                      >
                        {variant.is_active ? "Deactivate" : "Activate"}
                      </button>
                      {" "}
                      <button
                        type="button"
                        className="link"
                        onClick={() => toggleTracking(variant)}
                      >
                        {variant.track_inventory
                          ? "Stop tracking"
                          : "Track inventory"}
                      </button>
                      {variant.track_inventory && (
                        <>
                          {" "}
                          <button
                            type="button"
                            className="link"
                            onClick={() => setMovementVariantId(variant.id)}
                          >
                            Adjust stock
                          </button>
                        </>
                      )}
                    </td>
                  </tr>
                );
              }),
            )}
            {Object.values(state.variants).flat().length === 0 && (
              <tr>
                <td colSpan={10} className="muted">
                  No variants yet.
                </td>
              </tr>
            )}
          </tbody>
        </table>
        <form onSubmit={addVariant}>
          <label htmlFor="variant-product">Product for variant</label>
          <select
            id="variant-product"
            value={variantProductId}
            onChange={(event) => setVariantProductId(event.target.value)}
          >
            {state.products.map((product) => (
              <option key={product.id} value={product.id}>
                {product.name}
              </option>
            ))}
          </select>
          <label htmlFor="variant-name">Variant name</label>
          <input
            id="variant-name"
            value={variantName}
            onChange={(event) => setVariantName(event.target.value)}
            placeholder="Odoo"
          />
          <label htmlFor="variant-attribute-name">Attribute name</label>
          <input
            id="variant-attribute-name"
            value={variantAttributeName}
            onChange={(event) => setVariantAttributeName(event.target.value)}
            placeholder="Brand"
          />
          <label htmlFor="variant-attribute-value">Attribute value</label>
          <input
            id="variant-attribute-value"
            value={variantAttributeValue}
            onChange={(event) => setVariantAttributeValue(event.target.value)}
            placeholder="Odoo"
          />
          <label htmlFor="variant-adjustment">Price adjustment (minor)</label>
          <input
            id="variant-adjustment"
            type="number"
            value={variantAdjustment}
            onChange={(event) => setVariantAdjustment(event.target.value)}
          />
          <label htmlFor="variant-seats">Seats per unit</label>
          <input
            id="variant-seats"
            type="number"
            min={1}
            value={variantSeatsPerUnit}
            onChange={(event) => setVariantSeatsPerUnit(event.target.value)}
          />
          <label htmlFor="variant-track">Track inventory</label>
          <input
            id="variant-track"
            type="checkbox"
            checked={variantTrackInventory}
            onChange={(event) => {
              setVariantTrackInventory(event.target.checked);
              if (!event.target.checked) setVariantInitialStock("0");
            }}
          />
          <label htmlFor="variant-initial-stock">Initial stock (units)</label>
          <input
            id="variant-initial-stock"
            type="number"
            min={0}
            disabled={!variantTrackInventory}
            value={variantInitialStock}
            onChange={(event) => setVariantInitialStock(event.target.value)}
          />
          <label htmlFor="variant-active">Active</label>
          <input
            id="variant-active"
            type="checkbox"
            checked={variantActive}
            onChange={(event) => setVariantActive(event.target.checked)}
          />
          <button
            type="submit"
            disabled={
              saving || variantProductId === "" || variantName.trim() === ""
            }
          >
            Add variant
          </button>
        </form>

        <h3>Stock movements</h3>
        <p className="muted">
          Stock changes only by appending a movement to the ledger. Live
          subscriptions hold reservations, so stock cannot drop below the seats
          they already reserve.
        </p>
        <form onSubmit={adjustStock}>
          <label htmlFor="stock-variant">Variant for stock movement</label>
          <select
            id="stock-variant"
            value={movementVariantId}
            onChange={(event) => setMovementVariantId(event.target.value)}
          >
            <option value="">Select a tracked variant</option>
            {trackedVariants.map((variant) => (
              <option key={variant.id} value={variant.id}>
                {variant.name}
              </option>
            ))}
          </select>
          <label htmlFor="stock-delta">Stock change (units)</label>
          <input
            id="stock-delta"
            type="number"
            value={stockDelta}
            onChange={(event) => setStockDelta(event.target.value)}
          />
          <label htmlFor="stock-reason">Reason</label>
          <select
            id="stock-reason"
            value={stockReason}
            onChange={(event) =>
              setStockReason(
                event.target.value as "restock" | "correction" | "write_off",
              )
            }
          >
            <option value="restock">restock</option>
            <option value="correction">correction</option>
            <option value="write_off">write_off</option>
          </select>
          <label htmlFor="stock-note">Note</label>
          <input
            id="stock-note"
            value={stockNote}
            onChange={(event) => setStockNote(event.target.value)}
            placeholder="New batch"
          />
          <button
            type="submit"
            disabled={saving || movementVariantId === ""}
          >
            Record stock movement
          </button>
        </form>
        {movements.length > 0 && (
          <table>
            <thead>
              <tr>
                <th>When</th>
                <th>Change</th>
                <th>Balance after</th>
                <th>Reason</th>
                <th>Note</th>
              </tr>
            </thead>
            <tbody>
              {movements.map((movement) => (
                <tr key={movement.id}>
                  <td>{formatDate(movement.created_at)}</td>
                  <td>{movement.delta > 0 ? `+${movement.delta}` : movement.delta}</td>
                  <td>{movement.stock_after}</td>
                  <td>{movement.reason}</td>
                  <td>{movement.note ?? "-"}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
        <ErrorNote message={formError} />
      </Section>

      <Section title="Plan sell rules">
        <p className="muted">
          Minimum quantity and the availability window are enforced when a
          quote or subscription is created. Auto-close plans bill open usage and
          expire at the window end instead of renewing.
        </p>
        <form onSubmit={savePlanRules}>
          <label htmlFor="rules-plan">Plan for sell rules</label>
          <select
            id="rules-plan"
            value={rulesPlanId}
            onChange={(event) => {
              const plan = allPlans.find((row) => row.id === event.target.value);
              if (plan !== undefined) loadRules(plan);
            }}
          >
            {allPlans.map((plan) => (
              <option key={plan.id} value={plan.id}>
                {plan.name}
              </option>
            ))}
          </select>
          <label htmlFor="rules-minimum">Minimum quantity</label>
          <input
            id="rules-minimum"
            type="number"
            min={1}
            value={minimumQuantity}
            onChange={(event) => setMinimumQuantity(event.target.value)}
          />
          <label htmlFor="rules-valid-from">Valid from</label>
          <input
            id="rules-valid-from"
            type="datetime-local"
            value={validFrom}
            onChange={(event) => setValidFrom(event.target.value)}
          />
          <label htmlFor="rules-valid-to">Valid to</label>
          <input
            id="rules-valid-to"
            type="datetime-local"
            value={validTo}
            onChange={(event) => setValidTo(event.target.value)}
          />
          <label htmlFor="rules-auto-close">Auto-close at end</label>
          <input
            id="rules-auto-close"
            type="checkbox"
            checked={autoCloseOnEnd}
            onChange={(event) => setAutoCloseOnEnd(event.target.checked)}
          />
          <label htmlFor="rules-status">Status</label>
          <select
            id="rules-status"
            value={planStatus}
            onChange={(event) =>
              setPlanStatus(event.target.value as Plan["status"])
            }
          >
            <option value="draft">draft</option>
            <option value="active">active</option>
            <option value="archived">archived</option>
          </select>
          <button type="submit" disabled={saving || rulesPlanId === ""}>
            Save plan rules
          </button>
        </form>
      </Section>

      <Section title="Metered usage prices">
        <p className="muted">
          Metered prices bill usage in arrears at the end of each period. The
          price in force when a period starts governs that whole period; a
          mid-period change applies from the next period. Archiving keeps the
          old price for periods it already governed.
        </p>
        <form onSubmit={addUsagePrice}>
          <label htmlFor="usage-plan">Plan for metered price</label>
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
