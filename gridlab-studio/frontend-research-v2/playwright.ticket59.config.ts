import { delimiter, dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { defineConfig } from "@playwright/test";

const frontendRoot = dirname(fileURLToPath(import.meta.url));
const repositoryRoot = resolve(frontendRoot, "../..");
const studioRoot = resolve(repositoryRoot, "gridlab-studio");
const database = process.env.TICKET59_DATABASE;
const archive = process.env.TICKET59_ARCHIVE;
const python = process.env.TICKET59_PYTHON ?? "python";
const viteCli = resolve(frontendRoot, "node_modules/vite/bin/vite.js");

if (!database || !archive) {
  throw new Error("Set TICKET59_DATABASE and TICKET59_ARCHIVE to an isolated E2E run.");
}

const pythonPath = [
  resolve(repositoryRoot, "gridlab", "src"),
  studioRoot,
  process.env.PYTHONPATH,
].filter((value): value is string => Boolean(value)).join(delimiter);

export default defineConfig({
  testDir: "./tests/browser",
  testMatch: ["ticket-59-candidate-evidence.spec.ts"],
  workers: 1,
  timeout: 2_700_000,
  use: {
    baseURL: "http://127.0.0.1:5174",
    trace: "retain-on-failure",
  },
  webServer: [
    {
      command: `"${python}" -m uvicorn backend.app:app --host 127.0.0.1 --port 8000 --app-dir "${studioRoot}"`,
      cwd: repositoryRoot,
      url: "http://127.0.0.1:8000/api/health",
      env: {
        GRIDLAB_STUDIO_DATABASE: database,
        GRIDLAB_STUDIO_PRODUCTION_ARCHIVE: archive,
        PYTHONPATH: pythonPath,
      },
      reuseExistingServer: false,
      timeout: 60_000,
    },
    {
      command: `"${process.execPath}" "${viteCli}" --host 127.0.0.1 --port 5174 --strictPort`,
      cwd: frontendRoot,
      url: "http://127.0.0.1:5174/research-v2/",
      reuseExistingServer: false,
      timeout: 60_000,
    },
  ],
});
