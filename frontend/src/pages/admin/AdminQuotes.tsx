import { useCallback, useEffect, useState, type FormEvent } from "react";

import { ApiError } from "../../api/client";
import { catalogApi, quotesApi } from "../../api/endpoints";
import type {
  Plan,
  Price,
  Product,
  ProductVariant,
  Quote,
  QuoteTemplate,
} from "../../api/types";
import { ErrorNote, Section, Skeleton, StatusBadge } from "../../components/ui";
import { formatDate, formatMoney } from "../../lib/format";

interface LineDraft {
  productId: string;
  variantId: string;
  description: string;
  quantity: string;
  unitAmount: string;
}

const EMPTY_LINE: LineDraft = {
  productId: "",
  variantId: "",
  description: "",
  quantity: "1",
  unitAmount: "",
};

export function AdminQuotes() {
  const [quotes, setQuotes] = useState<Quote[] | null>(null);
  const [templates, setTemplates] = useState<QuoteTemplate[]>([]);
  const [products, setProducts] = useState<Product[]>([]);
  const [plans, setPlans] = useState<Plan[]>([]);
  const [prices, setPrices] = useState<Record<string, Price[]>>({});
  const [variants, setVariants] = useState<Record<string, ProductVariant[]>>({});
  const [error, setError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);

  // Create-quote form state.
  const [customerId, setCustomerId] = useState("");
  const [createPlanId, setCreatePlanId] = useState("");
  const [createPriceId, setCreatePriceId] = useState("");
  const [createVariantId, setCreateVariantId] = useState("");
  const [createTemplateId, setCreateTemplateId] = useState("");
  const [createQuantity, setCreateQuantity] = useState("1");
  const [paymentTerms, setPaymentTerms] = useState("");
  const [expiresInDays, setExpiresInDays] = useState("30");
  const [notes, setNotes] = useState("");
  const [quoteLines, setQuoteLines] = useState<LineDraft[]>([]);

  // Create-template form state (one demo line item per template).
  const [templateName, setTemplateName] = useState("");
  const [templateDescription, setTemplateDescription] = useState("");
  const [templateValidity, setTemplateValidity] = useState("30");
  const [templateTerms, setTemplateTerms] = useState("");
  const [templatePlanId, setTemplatePlanId] = useState("");
  const [templateProductId, setTemplateProductId] = useState("");
  const [templateVariantId, setTemplateVariantId] = useState("");
  const [templateLineDescription, setTemplateLineDescription] = useState("");
  const [templateQuantity, setTemplateQuantity] = useState("1");
  const [templateUnitAmount, setTemplateUnitAmount] = useState("10000");

  const reload = useCallback(async () => {
    try {
      const [quoteList, templateList, productList] = await Promise.all([
        quotesApi.list(),
        quotesApi.listTemplates(),
        catalogApi.listProducts(0, 100),
      ]);
      const planList = (
        await Promise.all(
          productList.map((product) => catalogApi.listPlans(product.id)),
        )
      ).flat();
      const priceMap: Record<string, Price[]> = {};
      for (const plan of planList) {
        priceMap[plan.id] = await catalogApi.listPrices(plan.id);
      }
      const variantMap: Record<string, ProductVariant[]> = {};
      for (const product of productList) {
        variantMap[product.id] = await catalogApi.listVariants(product.id);
      }
      setQuotes(quoteList);
      setTemplates(templateList);
      setProducts(productList);
      setPlans(planList);
      setPrices(priceMap);
      setVariants(variantMap);
      setCreatePlanId((current) => current || planList[0]?.id || "");
      setCreatePriceId(
        (current) => current || (priceMap[planList[0]?.id ?? ""] ?? [])[0]?.id || "",
      );
      setTemplatePlanId((current) => current || planList[0]?.id || "");
      setTemplateProductId((current) => current || productList[0]?.id || "");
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

  function applyTemplate(templateId: string) {
    setCreateTemplateId(templateId);
    const template = templates.find((row) => row.id === templateId);
    if (template === undefined) return;
    if (
      template.default_plan_id !== null &&
      plans.some((plan) => plan.id === template.default_plan_id)
    ) {
      setCreatePlanId(template.default_plan_id);
      setCreatePriceId(
        (prices[template.default_plan_id] ?? [])[0]?.id ?? "",
      );
      setCreateVariantId("");
    }
    setExpiresInDays(String(template.default_validity_days));
    setPaymentTerms(
      template.default_payment_terms_days === null
        ? ""
        : String(template.default_payment_terms_days),
    );
    setQuoteLines(
      template.line_items.map((line) => ({
        productId: line.product_id,
        variantId: line.variant_id ?? "",
        description: line.description,
        quantity: String(line.quantity),
        unitAmount: String(line.unit_amount_minor),
      })),
    );
  }

  function updateLine(index: number, patch: Partial<LineDraft>) {
    setQuoteLines((current) =>
      current.map((line, position) =>
        position === index ? { ...line, ...patch } : line,
      ),
    );
  }

  async function createQuote(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (saving) return;
    if (customerId.trim() === "" || createPlanId === "" || createPriceId === "") {
      setError("Customer, plan and price are required.");
      return;
    }
    setSaving(true);
    setError(null);
    try {
      const lineItems = quoteLines
        .filter((line) => line.productId !== "")
        .map((line) => ({
          product_id: line.productId,
          variant_id: line.variantId || null,
          description: line.description.trim() || null,
          quantity: Number(line.quantity),
          unit_amount_minor:
            line.unitAmount.trim() === ""
              ? undefined
              : Number(line.unitAmount),
        }));
      await quotesApi.create({
        customer_id: customerId.trim(),
        plan_id: createPlanId,
        price_id: createPriceId,
        variant_id: createVariantId || null,
        quantity: Number(createQuantity),
        template_id: createTemplateId || null,
        payment_terms_days:
          paymentTerms === "" ? null : Number(paymentTerms),
        expires_in_days: Number(expiresInDays),
        notes: notes.trim() || null,
        ...(lineItems.length > 0 ? { line_items: lineItems } : {}),
      });
      setNotes("");
      setQuoteLines([]);
      await reload();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : String((err as Error).message));
    } finally {
      setSaving(false);
    }
  }

  async function createTemplate(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (saving) return;
    if (templateName.trim() === "" || templateProductId === "") {
      setError("A template name and product are required.");
      return;
    }
    setSaving(true);
    setError(null);
    try {
      await quotesApi.createTemplate({
        name: templateName.trim(),
        description: templateDescription.trim() || null,
        default_plan_id: templatePlanId || null,
        default_validity_days: Number(templateValidity),
        default_payment_terms_days:
          templateTerms === "" ? null : Number(templateTerms),
        line_items: [
          {
            product_id: templateProductId,
            variant_id: templateVariantId || null,
            description:
              templateLineDescription.trim() || templateName.trim(),
            quantity: Number(templateQuantity),
            unit_amount_minor: Number(templateUnitAmount),
            position: 0,
          },
        ],
      });
      setTemplateName("");
      setTemplateDescription("");
      setTemplateLineDescription("");
      setTemplateVariantId("");
      await reload();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : String((err as Error).message));
    } finally {
      setSaving(false);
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
    return <Skeleton rows={4} />;
  }

  const createPrices = prices[createPlanId] ?? [];
  const createPlan = plans.find((plan) => plan.id === createPlanId) ?? null;
  const planVariants =
    createPlan === null ? [] : variants[createPlan.product_id] ?? [];
  const templateVariants = variants[templateProductId] ?? [];

  return (
    <>
      <Section title="Quote templates">
        <table>
          <thead>
            <tr>
              <th>Template</th>
              <th>Validity</th>
              <th>Payment terms</th>
              <th>Lines</th>
              <th>Active</th>
            </tr>
          </thead>
          <tbody>
            {templates.map((template) => (
              <tr key={template.id}>
                <td>
                  {template.name}
                  {template.description !== null && (
                    <div className="muted">{template.description}</div>
                  )}
                </td>
                <td>{template.default_validity_days} days</td>
                <td>
                  {template.default_payment_terms_days === null
                    ? "-"
                    : `${template.default_payment_terms_days} days`}
                </td>
                <td>
                  {template.line_items.map((line) => (
                    <div key={line.id}>
                      {line.quantity} × {line.description} @{" "}
                      {formatMoney(line.unit_amount_minor, "INR")}
                    </div>
                  ))}
                </td>
                <td>{template.is_active ? "yes" : "no"}</td>
              </tr>
            ))}
            {templates.length === 0 && (
              <tr>
                <td colSpan={5} className="muted">
                  No templates yet.
                </td>
              </tr>
            )}
          </tbody>
        </table>
        <form onSubmit={createTemplate}>
          <label htmlFor="template-name">Template name</label>
          <input
            id="template-name"
            value={templateName}
            onChange={(event) => setTemplateName(event.target.value)}
            placeholder="Standard renewal"
          />
          <label htmlFor="template-description">Description</label>
          <input
            id="template-description"
            value={templateDescription}
            onChange={(event) => setTemplateDescription(event.target.value)}
          />
          <label htmlFor="template-validity">Default validity (days)</label>
          <input
            id="template-validity"
            type="number"
            min={1}
            value={templateValidity}
            onChange={(event) => setTemplateValidity(event.target.value)}
          />
          <label htmlFor="template-terms">Default payment terms (days)</label>
          <input
            id="template-terms"
            type="number"
            min={0}
            value={templateTerms}
            onChange={(event) => setTemplateTerms(event.target.value)}
          />
          <label htmlFor="template-plan">Default plan</label>
          <select
            id="template-plan"
            value={templatePlanId}
            onChange={(event) => setTemplatePlanId(event.target.value)}
          >
            <option value="">No default</option>
            {plans.map((plan) => (
              <option key={plan.id} value={plan.id}>
                {plan.name}
              </option>
            ))}
          </select>
          <label htmlFor="template-product">Line product</label>
          <select
            id="template-product"
            value={templateProductId}
            onChange={(event) => {
              setTemplateProductId(event.target.value);
              setTemplateVariantId("");
            }}
          >
            {products.map((product) => (
              <option key={product.id} value={product.id}>
                {product.name}
              </option>
            ))}
          </select>
          <label htmlFor="template-variant">Line variant (optional)</label>
          <select
            id="template-variant"
            value={templateVariantId}
            onChange={(event) => setTemplateVariantId(event.target.value)}
          >
            <option value="">No variant</option>
            {templateVariants
              .filter((variant) => variant.is_active)
              .map((variant) => (
                <option key={variant.id} value={variant.id}>
                  {variant.name}
                </option>
              ))}
          </select>
          <label htmlFor="template-line-description">Line description</label>
          <input
            id="template-line-description"
            value={templateLineDescription}
            onChange={(event) => setTemplateLineDescription(event.target.value)}
            placeholder="Suite seats"
          />
          <label htmlFor="template-quantity">Line quantity</label>
          <input
            id="template-quantity"
            type="number"
            min={1}
            value={templateQuantity}
            onChange={(event) => setTemplateQuantity(event.target.value)}
          />
          <label htmlFor="template-unit">Line unit amount (minor)</label>
          <input
            id="template-unit"
            type="number"
            min={1}
            value={templateUnitAmount}
            onChange={(event) => setTemplateUnitAmount(event.target.value)}
          />
          <button type="submit" disabled={saving || templateName.trim() === ""}>
            Create template
          </button>
        </form>
      </Section>

      <Section title="Quotes">
        <ErrorNote message={error} />
        <table>
          <thead>
            <tr>
              <th>Quote</th>
              <th>Customer</th>
              <th>Line items</th>
              <th>Variant</th>
              <th>Terms</th>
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
                  <code>{quote.number ?? quote.id.slice(0, 8)}</code>
                  {quote.template_id !== null && (
                    <div className="muted">
                      {templates.find((row) => row.id === quote.template_id)
                        ?.name ?? "Template"}
                    </div>
                  )}
                </td>
                <td>
                  <code>{quote.customer_id.slice(0, 8)}</code>
                </td>
                <td>
                  {quote.line_items.length === 0 && (
                    <span className="muted">1 × plan</span>
                  )}
                  {quote.line_items.map((line) => (
                    <div key={line.id}>
                      {line.quantity} × {line.description}
                      {line.variant_label !== null && ` (${line.variant_label})`}{" "}
                      = {formatMoney(line.line_total_minor, quote.currency)}
                    </div>
                  ))}
                </td>
                <td>{quote.variant_label ?? "-"}</td>
                <td>
                  {quote.payment_terms_days === null
                    ? "-"
                    : `${quote.payment_terms_days} days`}
                </td>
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
                <td colSpan={9} className="muted">
                  No quotes yet.
                </td>
              </tr>
            )}
          </tbody>
        </table>

        <form onSubmit={createQuote}>
          <label htmlFor="quote-customer">Customer ID</label>
          <input
            id="quote-customer"
            value={customerId}
            onChange={(event) => setCustomerId(event.target.value)}
            placeholder="customer UUID"
          />
          <label htmlFor="quote-plan">Plan</label>
          <select
            id="quote-plan"
            value={createPlanId}
            onChange={(event) => {
              const nextPlan = event.target.value;
              setCreatePlanId(nextPlan);
              setCreatePriceId((prices[nextPlan] ?? [])[0]?.id ?? "");
              setCreateVariantId("");
            }}
          >
            {plans.map((plan) => (
              <option key={plan.id} value={plan.id}>
                {plan.name}
              </option>
            ))}
          </select>
          <label htmlFor="quote-price">Price</label>
          <select
            id="quote-price"
            value={createPriceId}
            onChange={(event) => setCreatePriceId(event.target.value)}
          >
            {createPrices
              .filter((price) => !price.is_archived)
              .map((price) => (
                <option key={price.id} value={price.id}>
                  {formatMoney(price.unit_amount_minor, price.currency)}
                </option>
              ))}
          </select>
          <label htmlFor="quote-variant">Variant (optional)</label>
          <select
            id="quote-variant"
            value={createVariantId}
            onChange={(event) => setCreateVariantId(event.target.value)}
          >
            <option value="">No variant</option>
            {planVariants
              .filter((variant) => variant.is_active)
              .map((variant) => (
                <option key={variant.id} value={variant.id}>
                  {variant.name}
                  {variant.price_adjustment_minor !== 0 &&
                    ` (${
                      variant.price_adjustment_minor > 0 ? "+" : ""
                    }${formatMoney(
                      variant.price_adjustment_minor,
                      createPrices[0]?.currency ?? "INR",
                    )})`}
                </option>
              ))}
          </select>
          <label htmlFor="quote-template">Template (optional)</label>
          <select
            id="quote-template"
            value={createTemplateId}
            onChange={(event) => applyTemplate(event.target.value)}
          >
            <option value="">No template</option>
            {templates
              .filter((template) => template.is_active)
              .map((template) => (
                <option key={template.id} value={template.id}>
                  {template.name}
                </option>
              ))}
          </select>
          <label htmlFor="quote-quantity">Quantity</label>
          <input
            id="quote-quantity"
            type="number"
            min={1}
            value={createQuantity}
            onChange={(event) => setCreateQuantity(event.target.value)}
          />
          <label htmlFor="quote-terms">Payment terms (days)</label>
          <input
            id="quote-terms"
            type="number"
            min={0}
            value={paymentTerms}
            onChange={(event) => setPaymentTerms(event.target.value)}
          />
          <label htmlFor="quote-expiry">Expires in (days)</label>
          <input
            id="quote-expiry"
            type="number"
            min={1}
            value={expiresInDays}
            onChange={(event) => setExpiresInDays(event.target.value)}
          />
          <label htmlFor="quote-notes">Notes</label>
          <input
            id="quote-notes"
            value={notes}
            onChange={(event) => setNotes(event.target.value)}
          />

          <fieldset>
            <legend>Additional line items</legend>
            {quoteLines.map((line, index) => {
              const lineVariants = variants[line.productId] ?? [];
              return (
                <div key={`line-${index}`} className="quote-line">
                  <label htmlFor={`quote-line-product-${index}`}>Product</label>
                  <select
                    id={`quote-line-product-${index}`}
                    value={line.productId}
                    onChange={(event) =>
                      updateLine(index, {
                        productId: event.target.value,
                        variantId: "",
                      })
                    }
                  >
                    <option value="">Select product</option>
                    {products.map((product) => (
                      <option key={product.id} value={product.id}>
                        {product.name}
                      </option>
                    ))}
                  </select>
                  <label htmlFor={`quote-line-variant-${index}`}>Variant</label>
                  <select
                    id={`quote-line-variant-${index}`}
                    value={line.variantId}
                    onChange={(event) =>
                      updateLine(index, { variantId: event.target.value })
                    }
                  >
                    <option value="">No variant</option>
                    {lineVariants
                      .filter((variant) => variant.is_active)
                      .map((variant) => (
                        <option key={variant.id} value={variant.id}>
                          {variant.name}
                        </option>
                      ))}
                  </select>
                  <label htmlFor={`quote-line-description-${index}`}>
                    Description
                  </label>
                  <input
                    id={`quote-line-description-${index}`}
                    value={line.description}
                    onChange={(event) =>
                      updateLine(index, { description: event.target.value })
                    }
                  />
                  <label htmlFor={`quote-line-quantity-${index}`}>Quantity</label>
                  <input
                    id={`quote-line-quantity-${index}`}
                    type="number"
                    min={1}
                    value={line.quantity}
                    onChange={(event) =>
                      updateLine(index, { quantity: event.target.value })
                    }
                  />
                  <label htmlFor={`quote-line-unit-${index}`}>
                    Unit amount (minor, optional)
                  </label>
                  <input
                    id={`quote-line-unit-${index}`}
                    type="number"
                    min={1}
                    value={line.unitAmount}
                    onChange={(event) =>
                      updateLine(index, { unitAmount: event.target.value })
                    }
                  />
                  <button
                    type="button"
                    onClick={() =>
                      setQuoteLines((current) =>
                        current.filter((_row, position) => position !== index),
                      )
                    }
                  >
                    Remove line
                  </button>
                </div>
              );
            })}
            <button
              type="button"
              onClick={() =>
                setQuoteLines((current) => [...current, { ...EMPTY_LINE }])
              }
            >
              Add line item
            </button>
          </fieldset>

          <button
            type="submit"
            disabled={
              saving ||
              customerId.trim() === "" ||
              createPlanId === "" ||
              createPriceId === ""
            }
          >
            Create quote
          </button>
        </form>
      </Section>
    </>
  );
}
