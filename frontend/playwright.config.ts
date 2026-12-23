import { defineConfig } from "@playwright/test";

// E2E suite (Phase 10). Starts (or reuses) its own Vite dev server and
// backend on DEDICATED ports (DECISIONS-025) so the suite never reuses a
// developer's dev server or the container demo stack (different rate
// limits, different proxy wiring). See docs/E2E.md.
const FRONTEND = "http://localhost:5174";
const BACKEND = "http://localhost:8010";

export default defineConfig({
  testDir: "./e2e",
  timeout: 60_000,
  expect: { timeout: 10_000 },
  // Sequential on purpose: the specs share the dev database.
  fullyParallel: false,
  workers: 1,
  retries: process.env.CI ? 1 : 0,
  reporter: [["list"]],
  use: {
    baseURL: FRONTEND,
    trace: "retain-on-failure",
  },
  webServer: [
    {
      // strictPort: never silently drift to another port - the browser,
      // proxy and helpers all agree on 5174.
      command: "npm run dev -- --port 5174 --strictPort",
      url: FRONTEND,
      reuseExistingServer: true,
      timeout: 120_000,
      env: {
        // Proxy /api to the E2E backend, not the developer's :8000 server.
        VITE_API_PROXY: "http://localhost:8010",
      },
    },
    {
      command: "uv run uvicorn app.main:app --port 8010",
      cwd: "../backend",
      url: `${BACKEND}/api/v1/health`,
      reuseExistingServer: true,
      timeout: 120_000,
      // Several specs log in as the same accounts within the limiter's
      // window; raise the dev limits so tests don't trip 429s. The real
      // limits stay in place outside E2E.
      env: {
        LOGIN_RATE_LIMIT: "50",
        FORGOT_RATE_LIMIT: "50",
        RESET_RATE_LIMIT: "50",
        // Registration is per-IP, and rerunning the suite locally would
        // otherwise exhaust the default bucket across runs.
        REGISTER_RATE_LIMIT: "50",
        // The browser sends `Origin: http://localhost:5174` on cookie-
        // authenticated unsafe requests; the CSRF origin check (Sprint 3)
        // only accepts configured origins, so allow this dedicated origin.
        CORS_ORIGINS: "http://localhost:5174",
        // A dedicated bearer token lets the alert-log E2E test POST a
        // synthetic Alertmanager notification. Paging stays log-only.
        ALERT_WEBHOOK_TOKEN: "e2e-alert-webhook-token",
        ALERT_PAGING_WEBHOOK_URL: "",
      },
    },
  ],
});
