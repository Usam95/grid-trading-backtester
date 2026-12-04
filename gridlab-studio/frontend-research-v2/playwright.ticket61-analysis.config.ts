import { defineConfig } from "@playwright/test";

export default defineConfig({
  testDir: "./tests/integration",
  testMatch: "ticket-61-analysis-parity.spec.ts",
  workers: 1,
  reporter: "line",
  use: { baseURL: "http://127.0.0.1:8015" },
  webServer: {
    command: "python tests/integration/run-analysis-parity-server.py --port 8015",
    url: "http://127.0.0.1:8015/api/health",
    reuseExistingServer: false,
    timeout: 60_000,
  },
});
