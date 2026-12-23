import { defineConfig } from "@playwright/test";

const port = Number(process.env.GRIDLAB_OPERATIONS_TEST_PORT ?? 8013);
if (!Number.isInteger(port) || port < 1024 || port > 65535) throw new Error("Invalid Studio test port");
const baseURL = `http://127.0.0.1:${port}`;

export default defineConfig({
  testDir: "./tests/browser",
  workers: 1,
  reporter: "line",
  use: {
    baseURL,
    trace: "retain-on-failure",
  },
  webServer: {
    command: `python -B ../../tools/run_studio_for_browser.py --port ${port} --offline-testnet-report`,
    url: `${baseURL}/api/health`,
    reuseExistingServer: false,
    timeout: 60_000,
  },
});
