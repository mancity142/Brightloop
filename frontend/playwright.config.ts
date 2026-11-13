import { defineConfig } from "@playwright/test";

// E2E suite (Phase 10). Starts (or reuses) the Vite dev server and the
// backend against the local development database; see docs/E2E.md.
const FRONTEND = "http://localhost:5173";
const BACKEND = "http://localhost:8000";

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
      command: "npm run dev",
      url: FRONTEND,
      reuseExistingServer: true,
      timeout: 120_000,
    },
    {
      command: "uv run uvicorn app.main:app --port 8000",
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
      },
    },
  ],
});
