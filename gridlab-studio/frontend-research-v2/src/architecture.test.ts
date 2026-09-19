import { readdirSync, readFileSync } from "node:fs";
import { dirname, extname, relative, resolve } from "node:path";
import { fileURLToPath } from "node:url";

import { describe, expect, it } from "vitest";

/**
 * Executable architecture guard for Ticket 62.
 *
 * Research Studio V2 must not import Classic Studio frontend source, its shell,
 * page modules, global stylesheet, or compiled assets. Only a small explicit
 * shared contract/tooling seam is allowed (the generated OpenAPI schema is
 * regenerated locally, not imported from Classic). This test fails if any V2
 * source module imports outside its own `src` tree or references the Classic
 * frontend directory or its build output.
 */
const SRC_DIR = resolve(dirname(fileURLToPath(import.meta.url)));
const SELF = fileURLToPath(import.meta.url);

const FORBIDDEN_TOKENS = [
  "frontend-typed",
  "frontend-typed-dist",
  "/studio/src",
];

function sourceFiles(dir: string): string[] {
  const out: string[] = [];
  for (const entry of readdirSync(dir, { withFileTypes: true })) {
    const full = resolve(dir, entry.name);
    if (entry.isDirectory()) {
      out.push(...sourceFiles(full));
    } else if ([".ts", ".tsx"].includes(extname(entry.name))) {
      out.push(full);
    }
  }
  return out;
}

function importSpecifiers(source: string): string[] {
  const specifiers: string[] = [];
  const patterns = [
    /\bfrom\s+["']([^"']+)["']/g,
    /\bimport\s+["']([^"']+)["']/g,
    /\bimport\s*\(\s*["']([^"']+)["']\s*\)/g,
    /\brequire\s*\(\s*["']([^"']+)["']\s*\)/g,
  ];
  for (const pattern of patterns) {
    let match: RegExpExecArray | null;
    while ((match = pattern.exec(source)) !== null) {
      specifiers.push(match[1]);
    }
  }
  return specifiers;
}

describe("V2 architecture isolation from Classic Studio frontend", () => {
  const files = sourceFiles(SRC_DIR);

  it("scans a non-trivial number of source files", () => {
    expect(files.length).toBeGreaterThan(5);
  });

  it("never references the Classic frontend directory or its build output", () => {
    const offenders: string[] = [];
    for (const file of files) {
      if (file === SELF) continue; // this guard lists the tokens by design
      const content = readFileSync(file, "utf-8");
      for (const token of FORBIDDEN_TOKENS) {
        if (content.includes(token)) {
          offenders.push(`${relative(SRC_DIR, file)} references "${token}"`);
        }
      }
    }
    expect(offenders).toEqual([]);
  });

  it("only imports bare packages or paths within its own src tree", () => {
    const offenders: string[] = [];
    for (const file of files) {
      const content = readFileSync(file, "utf-8");
      for (const specifier of importSpecifiers(content)) {
        if (!specifier.startsWith(".")) continue; // bare package (react, vitest, ...)
        const resolved = resolve(dirname(file), specifier);
        const rel = relative(SRC_DIR, resolved);
        if (rel.startsWith("..")) {
          offenders.push(`${relative(SRC_DIR, file)} imports "${specifier}" outside src`);
        }
      }
    }
    expect(offenders).toEqual([]);
  });

  it("keeps durable-job persistence in the backend visibility port", () => {
    const header = readFileSync(resolve(SRC_DIR, "components/ProductHeader.tsx"), "utf-8");
    expect(header).toContain("loadDurableJobSummary");
    expect(header).not.toMatch(/localStorage|sessionStorage|indexedDB/);
  });
});
