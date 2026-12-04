import { expect, test } from "@playwright/test";

test("legacy Grid Lab deep link reads its exact persisted synthetic record", async ({ page, request }) => {
  const id = "ticket61-synthetic-legacy-run";
  const response = await request.get(`/api/studio/legacy/gridlab-run?job_id=${encodeURIComponent(id)}`);
  expect(response.status()).toBe(200);
  const record = await response.json() as { id: string; status: string; error: string };
  expect(record).toMatchObject({ id, status: "FAILED", error: "Synthetic browser fixture; no production dataset was read." });

  await page.goto(`/research-v2/#/legacy/gridlab/${encodeURIComponent(id)}`);
  await expect(page.getByRole("heading", { name: "Classic Grid Lab run" })).toBeVisible();
  await expect(page.getByText(id, { exact: true })).toBeVisible();
  await expect(page.getByText("Status", { exact: true }).locator("..").getByText("FAILED", { exact: true })).toBeVisible();
  await expect(page.getByText("Persisted job error: Synthetic browser fixture; no production dataset was read.")).toBeVisible();
  await expect(page.getByText(/not attached to a V2 project or candidate/)).toBeVisible();
});

test("Classic Experiments job URL opens the exact persisted job in V2 after refresh and shows missing state", async ({ page, request }) => {
  const id = "ticket61-synthetic-classic-experiment";
  const response = await request.get(`/api/studio/legacy/experiments-job?job_id=${encodeURIComponent(id)}`);
  expect(response.status()).toBe(200);
  const record = await response.json() as { id: string; status: string; error: string; identity: { dataset: string } };
  expect(record).toMatchObject({
    id, status: "FAILED", error: "Synthetic browser fixture; no production dataset was read.",
    identity: { dataset: "synthetic-dataset" },
  });

  // This is the bookmarked Classic Studio hash. Open it in V2's compatibility shell.
  await page.goto(`/research-v2/#/research/experiments/jobs/${encodeURIComponent(id)}`);
  await expect(page.getByRole("heading", { name: "Classic Experiments job" })).toBeVisible();
  await expect(page.getByText(id, { exact: true })).toBeVisible();
  await expect(page.getByText("ticket61-synthetic-classic-experiment", { exact: true })).toBeVisible();
  await expect(page.getByText("Synthetic browser fixture; no production dataset was read.")).toBeVisible();
  await expect(page.getByRole("link", { name: "Open full record in Classic Studio" })).toHaveCount(0);

  await page.reload();
  await expect(page.getByRole("heading", { name: "Classic Experiments job" })).toBeVisible();
  await expect(page.getByText(id, { exact: true })).toBeVisible();

  await page.goto("/research-v2/#/research/experiments/jobs/ticket61-missing-experiment");
  await expect(page.getByRole("heading", { name: "Record unavailable" })).toBeVisible();
  await expect(page.getByText("This legacy record was not found.")).toBeVisible();
});

test("older Classic run bookmark preserves an encoded slash in the persisted job ID", async ({ page, request }) => {
  const id = "ticket61/classic-experiment";
  const response = await request.get(`/api/studio/legacy/experiments-job?job_id=${encodeURIComponent(id)}`);
  expect(response.status()).toBe(200);
  const record = await response.json() as { id: string; error: string };
  expect(record).toMatchObject({
    id, error: "Synthetic browser fixture; no production dataset was read.",
  });

  await page.goto(`/research-v2/#/research/runs/${encodeURIComponent(id)}`);
  await expect(page.getByRole("heading", { name: "Classic Experiments job" })).toBeVisible();
  await expect(page.getByText(id, { exact: true })).toBeVisible();
  await expect(page.getByText("Synthetic browser fixture; no production dataset was read.")).toBeVisible();
  await page.reload();
  await expect(page.getByRole("heading", { name: "Classic Experiments job" })).toBeVisible();
  await expect(page.getByText(id, { exact: true })).toBeVisible();
});

test("Classic panel bookmark opens the exact persisted panel job", async ({ page, request }) => {
  const id = "ticket61-synthetic/panel-job";
  const response = await request.get(`/api/studio/legacy/panel-robustness-job?job_id=${encodeURIComponent(id)}`);
  expect(response.status()).toBe(200);
  expect(await response.json()).toMatchObject({
    id, status: "FAILED", error: "Synthetic browser fixture; no production dataset was read.",
    identity: { proposed_dataset: "synthetic-panel-dataset" },
  });

  await page.goto(`/research-v2/#/research/evidence-audit/panel-jobs/${encodeURIComponent(id)}`);
  await expect(page.getByRole("heading", { name: "Classic panel robustness job" })).toBeVisible();
  await expect(page.getByText(id, { exact: true })).toBeVisible();
  await expect(page.getByText("synthetic-panel-dataset", { exact: true })).toBeVisible();
  await expect(page.getByText(/not attached to a V2 project or candidate/)).toBeVisible();
  await page.reload();
  await expect(page.getByText(id, { exact: true })).toBeVisible();
});

test("adaptive research history opens the exact persisted record without project gates", async ({ page, request }) => {
  const id = "ticket61-synthetic/adaptive-job";
  const response = await request.get(`/api/studio/legacy/research-job?job_id=${encodeURIComponent(id)}`);
  expect(response.status()).toBe(200);
  expect(await response.json()).toMatchObject({
    id, status: "FAILED", error: "Synthetic browser fixture; no production dataset was read.",
    identity: { dataset: "synthetic-adaptive-dataset", job: "synthetic-adaptive-job-identity" },
  });

  await page.goto(`/research-v2/#/legacy/adaptive/${encodeURIComponent(id)}`);
  await expect(page.getByRole("heading", { name: "Classic adaptive research job" })).toBeVisible();
  await expect(page.getByText(id, { exact: true })).toBeVisible();
  await expect(page.getByText("synthetic-adaptive-dataset", { exact: true })).toBeVisible();
  await expect(page.getByText(/not attached to a V2 project or candidate/)).toBeVisible();
  await expect(page.locator("main").getByText(/gate/i)).toHaveCount(0);
  await page.reload();
  await expect(page.getByText(id, { exact: true })).toBeVisible();

  await page.goto("/research-v2/#/legacy/adaptive/missing");
  await expect(page.getByRole("heading", { name: "Record unavailable" })).toBeVisible();
  await expect(page.getByText("This legacy record was not found.")).toBeVisible();
});
