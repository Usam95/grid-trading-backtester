import { expect, test } from "@playwright/test";

test("fails closed until a calendar-backed evidence dataset is selected", async ({ page, request }) => {
  const created = await request.post("/api/studio/research/projects", {
    data: { name: `Ticket39 evidence boundary ${Date.now()}` },
  });
  expect(created.status()).toBe(201);
  const project = await created.json() as { id: string };
  const candidateResponse = await request.get(`/api/studio/research/projects/${project.id}/candidates`);
  expect(candidateResponse.ok()).toBeTruthy();
  const candidateView = await candidateResponse.json() as {
    candidates: unknown[];
    handoff: { eligible: boolean; blocking_reasons: string[] };
  };
  expect(candidateView.candidates).toEqual([]);
  expect(candidateView.handoff.eligible).toBe(false);
  expect(candidateView.handoff.blocking_reasons).toContain(
    "A backend-bound Search job and strict development selection are required.",
  );

  await page.goto(`/research-v2/#/projects/${project.id}/candidates`);
  await expect(page.getByRole("heading", { name: "No candidate results yet" })).toBeVisible();
  await expect(page.getByRole("button", { name: "Run Ticket 16 evidence" })).toHaveCount(0);
  await expect(page.getByRole("button", { name: "Run Ticket 17 robustness" })).toHaveCount(0);
  await expect(page.getByRole("button", { name: "Prepare handoff manifest" })).toHaveCount(0);
});
