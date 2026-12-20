import { defineConfig } from "@playwright/test";

export default defineConfig({
  testDir: "./tests/browser",
  testIgnore: [
    "**/ticket-59-candidate-evidence.spec.ts",
    "**/ticket-60-selection-persistence.spec.ts",
  ],
  globalSetup: "./tests/global-setup.ts",
  workers: 1,
  reporter: "line",
  use: {
    baseURL: "http://127.0.0.1:8014",
    trace: "retain-on-failure",
  },
  webServer: {
    command: "python ../../tools/run_studio_for_browser.py --port 8014",
    url: "http://127.0.0.1:8014/api/health",
    reuseExistingServer: false,
    timeout: 60_000,
  },
});
