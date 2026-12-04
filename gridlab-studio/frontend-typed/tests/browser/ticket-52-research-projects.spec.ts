import { expect, test } from "@playwright/test";

test("creates, refreshes, and reopens a durable backend research project", async ({ page }) => {
  const name = `Ticket52 project ${Date.now()}`;

  await page.goto("/studio/#/research/projects");
  await expect(page.getByRole("heading", { name: "Research projects" })).toBeVisible();

  // Research and Operations authority stay visibly distinct in the shell nav.
  const nav = page.getByRole("navigation", { name: "Studio" });
  await expect(nav.getByRole("heading", { name: "Research" })).toBeVisible();
  await expect(nav.getByRole("heading", { name: "Operations" })).toBeVisible();

  await page.getByLabel("Project name").fill(name);
  await page.getByRole("button", { name: "Create project" }).click();

  // Opened project is backend-owned: URL carries the backend id.
  await expect(page.getByRole("heading", { name })).toBeVisible();
  await expect(page).toHaveURL(/#\/research\/projects\/[0-9a-f-]{36}$/);
  const openedUrl = page.url();
  const projectId = openedUrl.split("/").pop() ?? "";
  expect(projectId).not.toEqual("");

  // Move the resume step so the resume behaviour is observable after refresh.
  await page.getByRole("navigation", { name: "Project destinations" }).getByRole("link", { name: "Research" }).click();
  await expect(page.getByText("Destination · Research")).toBeVisible();

  // Refresh: the same backend project is restored, not a new browser draft.
  await page.reload();
  await expect(page.getByRole("heading", { name })).toBeVisible();
  await expect(page.getByText(projectId)).toBeVisible();

  // Reopen from the project list (a copied URL / fresh entry point).
  await page.goto("/studio/#/research/projects");
  await page.getByRole("link", { name: new RegExp(name.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")) }).click();
  await expect(page).toHaveURL(new RegExp(`#/research/projects/${projectId}$`));
  await expect(page.getByRole("heading", { name })).toBeVisible();

  // A valid lifecycle transition is accepted and increments the revision.
  await page.getByLabel("Lifecycle state").selectOption("ready");
  await page.getByRole("button", { name: "Update state" }).click();
  await expect(page.locator(".page-title-actions").getByText("ready")).toBeVisible();

  // Candidate decision/handoff lifecycle states require their verified routes.
  await page.getByLabel("Lifecycle state").selectOption("handed_off");
  await page.getByRole("button", { name: "Update state" }).click();
  await expect(page.getByRole("alert")).toContainText(
    "Candidate selection and handoff states require their verified decision endpoints.",
  );
});
