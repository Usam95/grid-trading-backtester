import { expect, test } from "@playwright/test";


const SEEDED_PROJECT = "ticket-57-browser-results";


test("opens a backend-catalogued immutable result and restores it after refresh", async ({ page, request }) => {
  const response = await request.get(
    `/api/studio/research/projects/${SEEDED_PROJECT}/results/catalogue`,
  );
  expect(response.ok()).toBeTruthy();
  const catalogue = await response.json() as {
    items: Array<{
      job_id: string;
      job_type: string;
      candidates: Array<{ links: { result: string | null }; result_id: string | null }>;
    }>;
  };
  const search = catalogue.items.find((item) => item.job_type === "parameter_search_family");
  const candidate = search?.candidates.find((item) => item.links.result);
  expect(candidate?.links.result).toBeTruthy();

  await page.goto(`/research-v2/${candidate!.links.result}`);
  await expect(page.getByRole("heading", { name: "Selected result" })).toBeVisible();
  await expect(page.getByText(candidate!.result_id!, { exact: true }).first()).toBeVisible();
  await expect(page.getByText("10.00%", { exact: true })).toBeVisible();
  await expect(page.getByText("NOT EVALUATED", { exact: true })).toBeVisible();
  await expect(page.getByRole("navigation", { name: "Result sections" }).getByRole("link")).toHaveText([
    "Overview",
    "Grid & trades",
    "Performance",
    "Regimes & adaptation",
    "Robustness",
    "Evidence & audit",
    "Compare",
  ]);

  const copiedUrl = page.url();
  await page.reload();
  await expect(page).toHaveURL(copiedUrl);
  await expect(page.getByText(candidate!.result_id!, { exact: true }).first()).toBeVisible();
  await expect(page.getByText("10.00%", { exact: true })).toBeVisible();
});


test("shows actionable empty and exact-identity failure states from the real backend", async ({ page, request }) => {
  const created = await request.post("/api/studio/research/projects", {
    data: { name: `Ticket57 empty ${Date.now()}` },
  });
  expect(created.ok()).toBeTruthy();
  const project = await created.json() as { id: string };

  await page.goto(`/research-v2/#/projects/${project.id}/results`);
  await expect(page.getByRole("heading", { name: "No project results yet" })).toBeVisible();
  await expect(page.getByRole("link", { name: "Run research" })).toBeVisible();

  await page.goto(
    `/research-v2/#/projects/${SEEDED_PROJECT}/results/search/ticket-57-browser-search/trials/0?result=wrong-result`,
  );
  await expect(page.getByRole("heading", { name: "Result unavailable" })).toBeVisible();
  await expect(page.getByRole("alert")).toContainText("no longer identifies the current saved result");
  await expect(page).toHaveURL(/result=wrong-result/);
  await page.reload();
  await expect(page.getByRole("heading", { name: "Result unavailable" })).toBeVisible();
  await expect(page).toHaveURL(/result=wrong-result/);
});
