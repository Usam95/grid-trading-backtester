import { defineConfig } from "@playwright/test";

/** Isolated real-backend proof for the read-only legacy record view. */
export default defineConfig({
  testDir: "./tests",
  testMatch: ["**/browser/ticket-61-legacy-compatibility.spec.ts", "**/integration/ticket-61-project-api-parity.spec.ts"],
  workers: 1,
  reporter: "line",
  use: { baseURL: "http://127.0.0.1:8016", trace: "retain-on-failure" },
  webServer: {
    command: '"../../.venv/Scripts/python.exe" tests/browser/run-ticket61-legacy-server.py --port 8016',
    url: "http://127.0.0.1:8016/api/health",
    reuseExistingServer: false,
    timeout: 30_000,
  },
});
