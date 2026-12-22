/** Lazy Stripe.js loader for the customer portal's card form.
 *
 * Stripe.js is loaded only when the backend's payment-method config reports
 * the Elements flow enabled, so the default token-paste deployment makes no
 * third-party request. The publishable key is non-secret; card details are
 * entered inside Stripe's hosted Element (iframe) and never reach this app's
 * state or API - only the resulting ``pm_...`` id is sent to the backend.
 */

export const STRIPE_JS_URL = "https://js.stripe.com/v3";

export interface StripeCardElement {
  mount(domElement: HTMLElement): void;
  destroy(): void;
  clear(): void;
}

export interface StripeElements {
  create(
    elementType: "card",
    options?: Record<string, unknown>,
  ): StripeCardElement;
}

export interface StripePaymentMethodCard {
  brand?: string;
  last4?: string;
  exp_month?: number;
  exp_year?: number;
}

export interface StripePaymentMethod {
  id: string;
  card?: StripePaymentMethodCard | null;
}

export interface StripeCreatePaymentMethodResult {
  paymentMethod?: StripePaymentMethod;
  error?: { message?: string } | null;
}

export interface StripeClient {
  elements(): StripeElements;
  createPaymentMethod(options: {
    type: "card";
    card: StripeCardElement;
  }): Promise<StripeCreatePaymentMethodResult>;
}

declare global {
  interface Window {
    Stripe?: (publishableKey: string) => StripeClient;
  }
}

let loading: Promise<void> | null = null;

/** Ensure Stripe.js is present; resolves immediately if already loaded. */
export function loadStripeJs(): Promise<void> {
  if (typeof window !== "undefined" && typeof window.Stripe === "function") {
    return Promise.resolve();
  }
  if (loading !== null) return loading;
  loading = new Promise<void>((resolve, reject) => {
    if (typeof document === "undefined") {
      loading = null;
      reject(new Error("Stripe.js can only load in a browser."));
      return;
    }
    const script = document.createElement("script");
    script.src = STRIPE_JS_URL;
    script.async = true;
    script.onload = () => {
      if (typeof window.Stripe === "function") {
        loading = null;
        resolve();
      } else {
        loading = null;
        reject(new Error("Stripe.js loaded but did not expose Stripe()."));
      }
    };
    script.onerror = () => {
      loading = null;
      script.remove();
      reject(new Error("Could not load Stripe.js."));
    };
    document.head.appendChild(script);
  });
  return loading;
}

/** Load Stripe.js and initialize it with the publishable key. */
export async function createStripeClient(
  publishableKey: string,
): Promise<StripeClient> {
  await loadStripeJs();
  const factory = window.Stripe;
  if (typeof factory !== "function") {
    throw new Error("Stripe.js is unavailable.");
  }
  return factory(publishableKey);
}
