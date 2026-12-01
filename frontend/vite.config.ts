// `defineConfig` comes from vitest/config (re-exported from Vite) so the
// `test` block below is type-checked; importing it from "vite" would make
// the block an unknown property.
import { defineConfig } from "vitest/config";
import react from "@vitejs/plugin-react";

// Dev server proxies /api to the FastAPI backend so the httpOnly session
// cookie stays same-origin (no cross-site cookie complications). The proxy
// target is overridable for the container stack (VITE_API_PROXY), which
// points it at the backend service instead of localhost.
export default defineConfig({
  plugins: [react()],
  server: {
    port: 5173,
    proxy: {
      "/api": {
        target: process.env.VITE_API_PROXY ?? "http://localhost:8000",
        changeOrigin: true,
      },
    },
  },
  test: {
    environment: "jsdom",
    globals: true,
    include: ["src/**/*.test.{ts,tsx}"],
  },
});
