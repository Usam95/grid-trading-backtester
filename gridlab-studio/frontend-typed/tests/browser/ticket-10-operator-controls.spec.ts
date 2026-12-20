import { expect, test } from "@playwright/test";

test("presents Ticket 10 operator previews and terminal disposal without dispatch authority", async ({ page }) => {
  await page.goto("/studio/#/operations/command-center");

  await expect(page.getByRole("heading", { name: "Operate controls and terminal disposal" })).toBeVisible();
  const controls = page.getByRole("region", { name: "Operate controls and terminal disposal" });
  await expect(controls.getByText("ACTIVATION_PENDING", { exact: true })).toBeVisible();
  await expect(controls.getByText(/0\.80000000[\s\S]*reconciliation-ledger/i)).toBeVisible();
  await expect(controls.getByText(/cancel 2 obligations · retain 1/i)).toBeVisible();
  await expect(controls.getByText(/BLOCKED · current_evidence · reconciliation · command_authority/i)).toBeVisible();
  await expect(controls.getByText(/PREVIEW_REQUIRED · DISPOSE · 1 late fills admitted/i)).toBeVisible();
  await expect(controls.getByText(/NONE · DISPOSED/i)).toBeVisible();
  await expect(controls.getByText(/GAP_THROUGH .* RESIDUAL_HOLDINGS/i)).toBeVisible();
  await expect(page.getByRole("button", { name: /pause|resume|stop|emergency/i })).toHaveCount(0);
});
