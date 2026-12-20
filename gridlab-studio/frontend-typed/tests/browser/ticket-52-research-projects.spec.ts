import { expect, test } from "@playwright/test";

test("creates, refreshes, and reopens a durable backend research project", async ({ page, request }) => {
  const name = `Ticket52 project ${Date.now()}`;

  await page.goto("/research-v2/#/projects");
  await expect(page.getByRole("heading", { name: "Research projects" })).toBeVisible();

  // Research and Operations authority stay visibly distinct in the shell nav.
  await expect(page.getByRole("link", { name: "Operations Studio" })).toHaveAttribute("href", /\/studio\//);

  await page.getByLabel("Project name").fill(name);
  await page.getByRole("button", { name: "Create project" }).click();

  // Opened project is backend-owned: URL carries the backend id.
  await expect(page.getByRole("heading", { name })).toBeVisible();
  await expect(page).toHaveURL(/#\/projects\/[0-9a-f-]{36}$/);
  const openedUrl = page.url();
  const projectId = openedUrl.split("/").pop() ?? "";
  expect(projectId).not.toEqual("");

  // Move the resume step so the resume behaviour is observable after refresh.
  await page.getByRole("navigation", { name: "Research workflow" }).getByRole("link", { name: /Results/ }).click();

  // Refresh: the same backend project is restored, not a new browser draft.
  await page.reload();
  await expect(page.getByRole("heading", { name })).toBeVisible();
  await expect(page.getByText(projectId)).toBeVisible();

  // Reopen from the project list (a copied URL / fresh entry point).
  await page.goto("/research-v2/#/projects");
  await page.getByRole("list", { name: "Existing projects" }).getByRole("link", { name }).click();
  await expect(page).toHaveURL(new RegExp(`#/projects/${projectId}$`));
  await expect(page.getByRole("heading", { name })).toBeVisible();

  // A valid lifecycle transition is accepted and increments the revision.
  await page.getByRole("button", { name: "Manage project" }).click();
  const dialog = page.getByRole("dialog");
  await dialog.getByLabel("Lifecycle state").selectOption("ready");
  await dialog.getByRole("button", { name: "Update state" }).click();
  await expect(dialog).toHaveCount(0);

  // Candidate decision/handoff lifecycle states require their verified routes.
  const projectResponse = await request.get(`/api/studio/research/projects/${projectId}`);
  const project = await projectResponse.json() as { revision: number; lifecycle_state: string };
  expect(project.lifecycle_state).toBe("ready");
  const forged = await request.patch(`/api/studio/research/projects/${projectId}`, {
    data: { expected_revision: project.revision, lifecycle_state: "handed_off" },
  });
  expect(forged.status()).toBe(400);
  expect((await forged.json()).detail).toBe("Candidate selection and handoff states require their verified decision endpoints.");
  const unchanged = await (await request.get(`/api/studio/research/projects/${projectId}`)).json();
  expect(unchanged.revision).toBe(project.revision);
  expect(unchanged.lifecycle_state).toBe("ready");
});
