import { expect, test } from "@playwright/test";

test("presents Ticket 16 first and then Ticket 17 evidence dimensions", async ({ page }) => {
  await page.route("**/api/research/walk-forward-evidence", async (route) => {
    await route.fulfill({ json: {
      schema: "walk-forward-return-activity-evidence/v1",
      summary: { fold_count: 8, linked_annualized_return: 0.071 },
      selection: { primary_path: "rolling_primary", expanding_influences_primary: false },
      folds: [],
      identity: { artifact_id: "sha256:" + "w".repeat(64) },
    } });
  });
  await page.route("**/api/research/panel-robustness-evidence", async (route) => {
    await route.fulfill({ json: {
      schema: "panel-regime-adverse-evidence/v1",
      identity: { artifact_id: "sha256:" + "p".repeat(64) },
      panel: { proposed_symbol: "BTCEUR", symbols: ["BTCEUR", "ETHEUR", "SOLEUR", "XRPEUR"], breadth_rule: { passed: true, symbols_passing: 4, required_symbols: 4 } },
      regimes: { cells: [], analytical_cells_separate_from_adaptation_states: true },
      adaptation: { states: ["RANGE_NORMAL", "RANGE_HIGH_VOLATILITY", "TREND_UP", "TREND_DOWN", "UNCERTAIN"] },
      stress: { settings: [], combined: { positive: true, terminal_stop: false } },
      economics: { flow_adjusted_total_result: { value: 0.019 }, positive_realized_paired_cycle_evidence: { value: 0.011 }, buy_and_hold_base_appreciation: { value: 0.014 } },
    } });
  });

  await page.goto("/studio/#/research/evidence-audit");
  await expect(page.getByRole("heading", { name: "Walk-forward evidence" })).toBeVisible();
  await expect(page.getByRole("button", { name: "Run Ticket 17 robustness" })).toBeDisabled();
  await page.getByRole("button", { name: "Run Ticket 16 evidence" }).click();
  await expect(page.getByText("8 chronological folds")).toBeVisible();
  await page.getByRole("button", { name: "Run Ticket 17 robustness" }).click();
  await expect(page.getByText("Nine analytical regime cells")).toBeVisible();
  await expect(page.getByText("Five trading adaptation states")).toBeVisible();
});
