import { defineConfig } from "@playwright/test";

export default defineConfig({
  testDir: "./tests/browser",
  testMatch: "ticket-60-selection-persistence.spec.ts",
  workers: 1,
  reporter: "line",
  use: {
    baseURL: "http://127.0.0.1:8015",
    trace: "retain-on-failure",
  },
  webServer: {
    command: "python tests/browser/run-ticket60-test-server.py --port 8015",
    url: "http://127.0.0.1:8015/api/health",
    reuseExistingServer: false,
    timeout: 60_000,
  },
});
