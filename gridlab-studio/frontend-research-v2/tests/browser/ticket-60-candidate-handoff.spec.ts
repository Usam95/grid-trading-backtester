import { expect, test } from "@playwright/test";

/** Real-backend smoke for fail-closed Candidate review and refresh stability.
 * Uses a project with no bound Search family; it asserts the backend's exact
 * unavailable reason and proves the UI cannot submit a candidate decision.
 */
test("Candidates keeps unavailable evidence blocked across refresh", async ({ page, request }) => {
  const projectResponse = await request.post("/api/studio/research/projects", {
    data: { name: `Ticket 60 blocked review ${Date.now()}` },
  });
  expect(projectResponse.status()).toBe(201);
  const project = await projectResponse.json() as { id: string };

  const path = `/api/studio/research/projects/${project.id}/candidates`;
  const response = await request.get(path);
  expect(response.ok()).toBeTruthy();
  const view = await response.json() as {
    candidates: Array<{ eligibility: string }>;
    handoff: { eligible: boolean; blocking_reasons: string[] };
  };
  expect(view.candidates).toEqual([]);
  expect(view.handoff.eligible).toBe(false);
  expect(view.handoff.blocking_reasons).toContain(
    "A backend-bound Search job and strict development selection are required.",
  );

  await page.goto(`/research-v2/#/projects/${project.id}`);
  await page.getByRole("navigation", { name: "Research workflow" })
    .getByRole("link", { name: /Candidates/ }).click();
  await expect(page.getByRole("heading", { name: "Review the search family" })).toBeVisible();
  await expect(page.getByText(
    "A backend-bound Search job and strict development selection are required.",
    { exact: true },
  )).toBeVisible();
  await expect(page.getByRole("button", { name: "Record candidate decision" })).toBeDisabled();

  await page.reload();
  await expect(page.getByRole("heading", { name: "Review the search family" })).toBeVisible();
  await expect(page.getByText(
    "A backend-bound Search job and strict development selection are required.",
    { exact: true },
  )).toBeVisible();
  await expect(page.getByRole("button", { name: "Prepare handoff manifest" })).toBeDisabled();
});
