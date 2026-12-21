import { expect, test, type APIRequestContext } from "@playwright/test";

import { PASSWORD, runId } from "./helpers";

// Rate limiting (DECISIONS-023) surfaced through the frontend proxy:
// the browser and the API calls both reach the backend through the Vite
// dev server's /api proxy (VITE_API_PROXY), the same wire a real
// deployment's edge path uses.
//
// The E2E backend deliberately raises the limits (LOGIN_RATE_LIMIT=50,
// see playwright.config.ts) so other specs never trip 429s. These tests
// therefore do NOT assume a specific limit: they exhaust a bucket with
// a unique throwaway email and assert the invariant properties -
// everything before the limit is a 401, the limit is a 429 carrying the
// rate_limited envelope, and a hot bucket locks out even the correct
// password. The limiter keys on ip+email, so unique emails cannot
// poison other tests' buckets (window is 300s).

const CAP = 60; // > the highest limit E2E configures (50)

/** POST failed logins until the limiter fires; returns the status trail
 * and the final (429) envelope body. */
async function exhaustLoginBucket(
  request: APIRequestContext,
  email: string,
): Promise<{
  statuses: number[];
  limitedBody: { error?: { code?: string; details?: { retry_after_seconds?: number } } };
}> {
  const statuses: number[] = [];
  let limitedBody: { error?: { code?: string; details?: { retry_after_seconds?: number } } } = {};
  for (let attempt = 0; attempt < CAP; attempt += 1) {
    const resp = await request.post("/api/v1/auth/login", {
      data: { email, password: "WrongPass1!" },
    });
    statuses.push(resp.status());
    if (resp.status() === 429) {
      limitedBody = (await resp.json()) as typeof limitedBody;
      return { statuses, limitedBody };
    }
  }
  return { statuses, limitedBody };
}

test("proxy passes 429 through with the rate_limited envelope", async ({
  request,
}) => {
  const { statuses, limitedBody } = await exhaustLoginBucket(
    request,
    `e2e-rl-${runId()}@example.com`,
  );
  // The limiter must actually fire within the cap.
  expect(statuses.at(-1)).toBe(429);
  // Everything before the limit was a plain credential failure, and
  // nothing else ever leaked through the proxy.
  expect(statuses.slice(0, -1).every((s) => s === 401)).toBe(true);
  // The full envelope survives the proxy hop intact.
  expect(limitedBody.error?.code).toBe("rate_limited");
  expect(limitedBody.error?.details?.retry_after_seconds).toBeGreaterThan(0);
});

test("a hot bucket locks out even the correct password, in the UI", async ({
  request,
  page,
}) => {
  const email = `e2e-rl-ui-${runId()}@example.com`;
  const { statuses } = await exhaustLoginBucket(request, email);
  expect(statuses.at(-1)).toBe(429);

  // Now from the browser, through the same proxy: attempt 6th... Nth
  // login shows the limiter's message, not a credential error.
  await page.goto("/login");
  await page.getByLabel("Email").fill(email);
  await page.getByLabel("Password").fill("WrongPass1!");
  await page.getByRole("button", { name: "Log in" }).click();
  // After five failed sign-ins the account lockout (Sprint 3) fires before
  // the IP+email limiter; both are 429 rate_limited and both refuse entry.
  const blocked = /Too many attempts\. Please try again later\.|temporarily locked/;
  await expect(page.getByText(blocked)).toBeVisible();

  // The CORRECT password cannot get in either while the window is hot:
  // brute-force protection wins over credential validity.
  await page.getByLabel("Password").fill(PASSWORD);
  await page.getByRole("button", { name: "Log in" }).click();
  await expect(page.getByText(blocked)).toBeVisible();
});
