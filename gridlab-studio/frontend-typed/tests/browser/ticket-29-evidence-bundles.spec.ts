import { createHash } from "node:crypto";
import { readFile } from "node:fs/promises";
import { expect, test } from "@playwright/test";

test("builds and downloads a server-owned evidence recipe", async ({ page }) => {
  await page.goto("/studio/#/operations/evidence-audit");
  const region = page.getByRole("region", { name: "Verified evidence bundles" });
  await expect(region.getByText("Recipe browser-recipe", { exact: true })).toBeVisible();
  const initial = await page.request.get("/api/studio/runtime-evidence/bundles");
  expect(await initial.json()).toEqual([]);
  const recipes = await (await page.request.get("/api/studio/runtime-evidence/recipes")).json();
  expect(recipes).toEqual([{ id: "browser-recipe", sha256: expect.stringMatching(/^[a-f0-9]{64}$/) }]);

  const buildResponse = page.waitForResponse(response =>
    response.url().includes("/api/studio/runtime-evidence/recipes/browser-recipe/build")
      && response.request().method() === "POST",
  );
  await region.getByRole("button", { name: "Build evidence bundle" }).click();
  const response = await buildResponse;
  expect(response.ok()).toBe(true);
  expect(new URL(response.url()).searchParams.get("sha256")).toBe(recipes[0].sha256);
  const bundle = await response.json();
  expect(bundle.id).toBe("browser-recipe");
  expect(bundle.sha256).toMatch(/^[a-f0-9]{64}$/);
  await expect(region.getByText(bundle.bundle_id, { exact: true })).toBeVisible();

  const downloadPromise = page.waitForEvent("download");
  await region.getByRole("button", { name: "Download ZIP" }).click();
  const download = await downloadPromise;
  expect(download.suggestedFilename()).toBe(`evidence-${bundle.sha256}.zip`);
  const path = await download.path();
  expect(path).not.toBeNull();
  const bytes = await readFile(path!);
  expect(bytes.subarray(0, 4).toString("hex")).toBe("504b0304");
  expect(createHash("sha256").update(bytes).digest("hex")).toBe(bundle.sha256);
  const catalogue = await (await page.request.get("/api/studio/runtime-evidence/bundles")).json();
  expect(catalogue).toEqual([bundle]);
});
