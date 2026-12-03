import { execSync } from "node:child_process";
import { existsSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const HERE = dirname(fileURLToPath(import.meta.url));
const ROOT = resolve(HERE, "..", "..", "..");
const CLASSIC_DIR = resolve(HERE, "..", "..", "frontend-typed");
const CLASSIC_DIST = resolve(HERE, "..", "..", "frontend-typed-dist", "index.html");
const TICKET57_SEED = resolve(HERE, "seed-ticket57-results.py");
const TICKET58_SEED = resolve(HERE, "seed-ticket58-grid-trades.py");

/**
 * The V2 browser flow probes that both `/research-v2/` and the unchanged
 * Classic `/studio/` are served by the same Shared Studio backend. V2's own
 * dist is produced by the `pretest:browser` build; the Classic dist is built
 * here only if it is missing, so the Classic-availability assertion is honest
 * and self-contained without coupling V2 source to Classic source.
 */
export default function globalSetup(): void {
  if (!existsSync(CLASSIC_DIST)) {
    const vite = resolve(CLASSIC_DIR, "node_modules", "vite", "bin", "vite.js");
    if (!existsSync(vite)) {
      throw new Error(
        `Classic Studio dist is missing and its toolchain was not found at ${vite}. ` +
          "Build the Classic frontend (pnpm --dir gridlab-studio/frontend-typed build) first.",
      );
    }
    execSync(`node "${vite}" build`, { cwd: CLASSIC_DIR, stdio: "inherit" });
  }
  execSync(`python "${TICKET57_SEED}"`, { cwd: ROOT, stdio: "inherit" });
  if (process.env.TICKET58_REUSE_SEED !== "1") {
    execSync(`python "${TICKET58_SEED}"`, { cwd: ROOT, stdio: "inherit" });
  }
}
