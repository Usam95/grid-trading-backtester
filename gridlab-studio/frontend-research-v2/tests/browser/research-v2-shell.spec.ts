import { expect, test } from "@playwright/test";

/**
 * Ticket 63 — Research Studio V2 refined guided shell, real-backend workflow.
 *
 * Runs against the real Shared Studio backend (Ticket 52 project endpoints).
 * Covers: create → open → navigate → refresh → reopen, honest per-step state,
 * the subordinate Manage project dialog (valid + invalid transition), a
 * stale-revision refusal, narrow-viewport behaviour, and a probe that both
 * `/research-v2/` and the unchanged Classic `/studio/` are served.
 */
test("creates, navigates, refreshes, and reopens a durable backend project", async ({ page, request }) => {
  const name = `Ticket63 project ${Date.now()}`;

  await page.goto("/research-v2/#/projects");
  const skipLink = page.getByRole("link", { name: "Skip to content" });
  await page.keyboard.press("Tab");
  await expect(skipLink).toBeFocused();
  await expect(skipLink).toBeInViewport();
  await page.keyboard.press("Enter");
  await expect(page.getByRole("main")).toBeFocused();
  await expect(page).toHaveURL(/#\/projects$/);
  await expect(page.getByRole("heading", { name: "Research projects" })).toBeVisible();
  await expect(page.getByRole("main")).toHaveCount(1);
  await expect(page.getByRole("heading", { level: 1 })).toHaveCount(1);

  // Research-only shell: header identity and a distinct Classic Operations link.
  const header = page.getByRole("banner");
  await expect(header.getByText("GridLab Research Studio")).toBeVisible();
  const operations = header.getByRole("link", { name: /Operations Studio/i });
  await expect(operations).toHaveAttribute("href", /\/studio\//);

  await page.getByLabel("Project name").fill(name);
  await page.getByRole("button", { name: "Create project" }).click();

  // Opened project is backend-owned: the URL carries the backend id.
  await expect(page.getByRole("heading", { name })).toBeVisible();
  await expect(page).toHaveURL(/#\/projects\/[0-9a-f-]{36}$/);
  await expect(page.getByRole("main")).toHaveCount(1);
  await expect(page.getByRole("heading", { level: 1 })).toHaveCount(1);
  const projectId = page.url().split("/").pop() ?? "";
  expect(projectId).not.toEqual("");

  // The four ordered destinations are the primary navigation, each with an
  // honest, colour-independent state derived from the backend record.
  const workflow = page.getByRole("navigation", { name: "Research workflow" });
  await expect(workflow.getByRole("link")).toHaveText([/Data/, /Research/, /Results/, /Candidates/]);
  await expect(workflow.getByText("Action required")).toBeVisible();
  await expect(workflow.getByText("Waiting for data")).toBeVisible();

  // Project administration is subordinate: it is not visible until requested.
  await expect(page.getByLabel("Rename project")).toHaveCount(0);

  // Navigate to Results; the resume step is persisted to the backend.
  await workflow.getByRole("link", { name: /Results/ }).click();
  await expect(page).toHaveURL(new RegExp(`#/projects/${projectId}/results$`));

  // Refresh: the same backend project and destination are restored.
  await page.reload();
  await expect(page.getByRole("heading", { name })).toBeVisible();
  await expect(page.getByText(projectId)).toBeVisible();
  await expect(
    page.getByRole("navigation", { name: "Research workflow" }).getByRole("link", { name: /Results/ }),
  ).toHaveAttribute("aria-current", "page");

  // Reopen from a fresh entry point (a copied list URL).
  await page.goto("/research-v2/#/projects");
  const history = page.getByRole("list", { name: "Existing projects" });
  await history.getByRole("link", { name: new RegExp(name.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")) }).click();
  await expect(page).toHaveURL(new RegExp(`#/projects/${projectId}$`));

  // A valid transition through the Manage dialog is accepted and closes it.
  const manageButton = page.getByRole("button", { name: "Manage project" });
  await manageButton.click();
  const dialog = page.getByRole("dialog");
  await expect(dialog).toBeVisible();
  await expect(dialog.getByLabel("Rename project")).toBeFocused();

  // Tab remains inside the modal in both directions, and Escape restores the opener.
  await page.keyboard.press("Shift+Tab");
  await expect(dialog.getByRole("button", { name: "Close manage project" })).toBeFocused();
  await page.keyboard.press("Shift+Tab");
  await expect(dialog.getByLabel("Lifecycle state")).toBeFocused();
  await page.keyboard.press("Tab");
  await expect(dialog.getByRole("button", { name: "Close manage project" })).toBeFocused();
  await page.keyboard.press("Escape");
  await expect(page.getByRole("dialog")).toHaveCount(0);
  await expect(manageButton).toBeFocused();

  await manageButton.click();
  await expect(dialog.getByLabel("Rename project")).toBeFocused();
  await dialog.getByLabel("Lifecycle state").focus();
  await dialog.getByLabel("Lifecycle state").selectOption("ready");
  await expect(dialog.getByLabel("Lifecycle state")).toBeFocused();
  await dialog.getByRole("button", { name: "Update state" }).click();
  await expect(page.getByRole("dialog")).toHaveCount(0);
  await expect(manageButton).toBeFocused();

  // Candidate decision/handoff states stay out of manual lifecycle controls.
  await page.getByRole("button", { name: "Manage project" }).click();
  const dialogAgain = page.getByRole("dialog");
  await expect(dialogAgain.locator('option[value="candidate_selected"]')).toHaveCount(0);
  await expect(dialogAgain.locator('option[value="handed_off"]')).toHaveCount(0);

  // The backend independently refuses a forged authority-bearing lifecycle
  // update with the exact verified-endpoint requirement.
  const projectResponse = await request.get(`/api/studio/research/projects/${projectId}`);
  expect(projectResponse.ok()).toBeTruthy();
  const project = await projectResponse.json() as { revision: number; lifecycle_state: string };
  expect(project.lifecycle_state).toBe("ready");
  const forgedTransition = await request.patch(`/api/studio/research/projects/${projectId}`, {
    data: { expected_revision: project.revision, lifecycle_state: "handed_off" },
  });
  expect(forgedTransition.status()).toBe(400);
  expect((await forgedTransition.json()).detail).toBe(
    "Candidate selection and handoff states require their verified decision endpoints.",
  );
  const unchanged = await (await request.get(`/api/studio/research/projects/${projectId}`)).json();
  expect(unchanged.revision).toBe(project.revision);
  expect(unchanged.lifecycle_state).toBe("ready");
});

test("preserves the current destination and reading order at a narrow viewport", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 780 });
  const name = `Ticket63 narrow ${Date.now()}`;

  await page.goto("/research-v2/#/projects");
  await page.getByLabel("Project name").fill(name);
  await page.getByRole("button", { name: "Create project" }).click();
  await expect(page.getByRole("heading", { name })).toBeVisible();

  const workflow = page.getByRole("navigation", { name: "Research workflow" });
  await expect(workflow).toBeVisible();
  // The active destination stays visible (nav scrolls, it does not hide it).
  await workflow.getByRole("link", { name: /Candidates/ }).click();
  await expect(workflow.getByRole("link", { name: /Candidates/ })).toHaveAttribute("aria-current", "page");
});

test("refuses a stale-revision update with an explanation and no overwrite", async ({ page, browser }) => {
  const name = `Ticket63 stale ${Date.now()}`;

  await page.goto("/research-v2/#/projects");
  await page.getByLabel("Project name").fill(name);
  await page.getByRole("button", { name: "Create project" }).click();
  await expect(page.getByRole("heading", { name })).toBeVisible();
  const projectId = page.url().split("/").pop() ?? "";
  expect(projectId).not.toEqual("");

  // A second operator view advances the backend revision behind this page.
  const other = await browser.newContext();
  const otherPage = await other.newPage();
  await otherPage.goto(`/research-v2/#/projects/${projectId}`);
  await expect(otherPage.getByRole("heading", { name })).toBeVisible();
  await otherPage.getByRole("button", { name: "Manage project" }).click();
  await otherPage.getByLabel("Rename project").fill(`${name} elsewhere`);
  await otherPage.getByRole("button", { name: "Rename" }).click();
  await expect(otherPage.getByRole("heading", { name: `${name} elsewhere` })).toBeVisible();
  await other.close();

  // This page still holds the old revision; its update fails closed.
  await page.getByRole("button", { name: "Manage project" }).click();
  await page.getByLabel("Rename project").fill(`${name} mine`);
  await page.getByRole("button", { name: "Rename" }).click();
  await expect(page.getByRole("dialog").getByRole("alert")).toContainText("stale project revision");
  // The rejected write did not win: the backend name is the other view's value.
  await expect(page.getByRole("heading", { name: `${name} elsewhere` })).toBeVisible();
});

test("serves both the Research V2 and the unchanged Classic Studio surfaces", async ({ request }) => {
  const v2 = await request.get("/research-v2/");
  expect(v2.ok()).toBeTruthy();
  expect(await v2.text()).toContain("GridLab Research Studio");

  const classic = await request.get("/studio/");
  expect(classic.ok()).toBeTruthy();
  expect(await classic.text()).toContain("Gridlab Operator Studio");
});

test("binds a backend-admitted data range explicitly and preserves it after refresh", async ({ page, request }) => {
  test.setTimeout(60_000);
  const createdResponse = await request.post("/api/studio/research/projects", {
    data: { name: `Ticket53 data ${Date.now()}` },
  });
  expect(createdResponse.ok()).toBeTruthy();
  const project = (await createdResponse.json()) as { id: string; revision: number };

  const workspaceResponse = await request.get(
    `/api/studio/research/projects/${project.id}/data-workspace`,
  );
  expect(workspaceResponse.ok()).toBeTruthy();
  const workspace = (await workspaceResponse.json()) as {
    datasets: Array<{ symbol: string; verified_ranges: Array<{ identity: string }> }>;
  };
  const admitted = workspace.datasets.find((dataset) => dataset.verified_ranges.length > 0);
  expect(admitted, "browser fixture must expose a backend-verified strict range").toBeTruthy();

  await page.goto(`/research-v2/#/projects/${project.id}/data`);
  await page.getByRole("button", { name: new RegExp(admitted!.symbol) }).click();
  await expect(page.getByRole("heading", { name: `${admitted!.symbol} coverage` })).toBeVisible();
  await page.getByLabel("Use for strict replay").check();

  const bind = page.getByRole("button", { name: "Use in Research" });
  await expect(bind).toBeEnabled();
  await bind.click();
  const review = page.getByRole("group", { name: "Review data selection" });
  await expect(review).toBeVisible();
  const [datasetIdentity, rangeIdentity] = await review.locator("code").allTextContents();
  expect(datasetIdentity).toBeTruthy();
  expect(rangeIdentity).toBeTruthy();
  const bindingPayloadRequest = page.waitForRequest((candidate) =>
    candidate.method() === "POST" &&
    candidate.url().includes(`/projects/${project.id}/data-selection`),
  );
  await review.getByRole("button", { name: "Confirm and bind" }).click();
  const bindingRequest = await bindingPayloadRequest;
  const binding = bindingRequest.postDataJSON() as { dataset_identity: string; range_identity: string };
  expect(binding.dataset_identity).toBe(datasetIdentity);
  expect(binding.range_identity).toBe(rangeIdentity);
  await expect(page.getByText(/Bound selection:/)).toBeVisible({ timeout: 30_000 });

  await page.reload();
  await expect(page.getByText(/Bound selection:/)).toBeVisible({ timeout: 30_000 });
  await expect(page.getByText(admitted!.symbol, { exact: true }).first()).toBeVisible();
});

test("keeps the Data chooser and summary usable without horizontal overflow at 390 px", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 780 });
  const name = `Ticket53 narrow data ${Date.now()}`;

  await page.goto("/research-v2/#/projects");
  await page.getByLabel("Project name").fill(name);
  await page.getByRole("button", { name: "Create project" }).click();
  await expect(page.getByRole("heading", { name: "Choose symbol" }).first()).toBeVisible();
  await expect(page.getByRole("heading", { name: "Selection summary" })).toBeVisible();

  const overflow = await page.evaluate(
    () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
  );
  expect(overflow).toBeLessThanOrEqual(1);
  const jobsDisclosure = page.locator(".header-jobs-disclosure");
  await jobsDisclosure.evaluate((element) => { (element as HTMLDetailsElement).open = false; });
  const jobsSummary = jobsDisclosure.locator("summary");
  await jobsSummary.focus();
  await page.keyboard.press("Enter");
  await expect(jobsDisclosure).toHaveAttribute("open", "");
  await expect(jobsDisclosure.getByText("No durable benchmark or parameter-search jobs are recorded for this project.")).toBeVisible();
  await page.emulateMedia({ reducedMotion: "reduce" });
  expect(await page.locator(".header-jobs__footer .button").evaluate((element) => getComputedStyle(element).transitionDuration)).toBe("0s");
});

test("reviews and saves one guided regime-aware configuration", async ({ page, request }) => {
  test.setTimeout(60_000);
  const createdResponse = await request.post("/api/studio/research/projects", {
    data: { name: `Ticket54 guided ${Date.now()}` },
  });
  expect(createdResponse.ok()).toBeTruthy();
  const project = (await createdResponse.json()) as { id: string };

  const workspaceResponse = await request.get(
    `/api/studio/research/projects/${project.id}/data-workspace`,
  );
  const workspace = (await workspaceResponse.json()) as {
    datasets: Array<{ symbol: string; verified_ranges: Array<{ identity: string }> }>;
  };
  const admitted = workspace.datasets.find((dataset) => dataset.verified_ranges.length > 0);
  expect(admitted, "browser fixture must expose a verified strict range").toBeTruthy();

  await page.goto(`/research-v2/#/projects/${project.id}/data`);
  await page.getByRole("button", { name: new RegExp(admitted!.symbol) }).click();
  await page.getByLabel("Use for strict replay").check();
  await page.getByRole("button", { name: "Use in Research" }).click();
  await page.getByRole("button", { name: "Confirm and bind" }).click();
  const workflow = page.getByRole("navigation", { name: "Research workflow" });
  await expect(workflow.getByText("Ready to configure")).toBeVisible({ timeout: 30_000 });
  await workflow.getByRole("link", { name: /Research/ }).click();

  await expect(page.getByRole("heading", { name: "Strategy settings" })).toBeVisible();
  await expect(page.getByRole("button", { name: "Guided" })).toHaveAttribute("aria-pressed", "true");
  await expect(page.getByRole("group", { name: /Allowed actions for Trend Down actions/i })).toBeVisible();
  await expect(page.getByLabel("Range lookback")).toBeVisible();
  await expect(page.getByLabel("Range ATR multiplier")).toHaveCount(0);
  await expect(page.getByRole("status").filter({ hasText: /inactive controls hidden/ })).toBeVisible();
  await page.getByRole("button", { name: "Parameter explorer" }).click();
  await page.getByLabel("Search eligibility").selectOption({ label: "Manual only" });
  await expect(page.getByLabel("Buy fee asset")).toBeVisible();
  await expect(page.getByLabel("Range lookback")).toHaveCount(0);
  await page.getByRole("button", { name: "Clear filters" }).click();
  await page.getByRole("combobox", { name: "Category" }).selectOption({ label: "Regime classifier" });
  await page.getByLabel("Find a parameter").fill("momentum");
  await expect(page.getByLabel("RSI period", { exact: true })).toBeVisible();
  await page.setViewportSize({ width: 390, height: 844 });
  expect(await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)).toBeLessThanOrEqual(1);
  await page.getByRole("button", { name: "Guided" }).click();
  await page.getByLabel("Range policy").selectOption("atr");
  await expect(page.getByLabel("Range lookback")).toHaveCount(0);
  await expect(page.getByLabel("Range ATR multiplier")).toBeVisible();
  await page.getByLabel("Range policy").selectOption("rolling");
  await page.getByRole("button", { name: "Review effective configuration" }).click();
  await expect(page.getByText("Configuration valid")).toBeVisible();
  await expect(page.getByText("1m", { exact: true })).toBeVisible();
  await page.getByRole("button", { name: "Save strategy and continue" }).click();
  await expect(page.getByRole("heading", { name: "Choose comparison evidence" })).toBeVisible();
  await expect(page.getByRole("button", { name: /^Benchmarks/ })).toBeFocused();

  await page.reload();
  await expect(page.getByRole("heading", { name: "Choose comparison evidence" })).toBeVisible();
  await page.getByRole("button", { name: /^Strategy/ }).click();
  await expect(page.getByRole("button", { name: "Continue to Benchmarks" })).toBeEnabled();
  await page.setViewportSize({ width: 390, height: 780 });
  await page.getByRole("button", { name: "Advanced" }).click();
  await expect(page.getByRole("heading", { name: "Venue rules" })).toBeVisible();
  await expect(page.getByLabel("Range ATR multiplier")).toBeDisabled();
  await expect(page.getByText(/Only used when Range policy is ATR\./)).toBeVisible();
  const overflow = await page.evaluate(
    () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
  );
  expect(overflow).toBeLessThanOrEqual(1);
});

test("focuses a deep-linked audit record when fixture evidence loads", async ({ page, request }) => {
  // Global setup seeds this completed Search fixture; this test submits no Search work.
  const projectId = "ticket-57-browser-results";
  const jobId = "ticket-57-browser-search";
  const catalogueResponse = await request.get(
    `/api/studio/research/projects/${projectId}/results/catalogue`,
  );
  expect(catalogueResponse.ok()).toBeTruthy();
  const catalogue = await catalogueResponse.json() as {
    items: Array<{
      job_id: string;
      candidates: Array<{ ordinal: number; result_id: string | null }>;
    }>;
  };
  const resultId = catalogue.items
    .find((item) => item.job_id === jobId)
    ?.candidates.find((candidate) => candidate.result_id)?.result_id;
  expect(resultId).toBeTruthy();

  const auditRecordKey = "ticket150_delayed_fixture_record";
  const evidencePath =
    `/api/studio/research/projects/${projectId}/results/search-jobs/${jobId}/trials/0/evidence`;
  await page.route((url) => url.pathname === evidencePath, async (route) => {
    await new Promise((resolve) => setTimeout(resolve, 150));
    await route.fulfill({
      json: {
        project_id: projectId,
        job_id: jobId,
        candidate_ordinal: 0,
        result_id: resultId,
        binding_status: "unavailable",
        binding_reason: "Test fixture only.",
        robustness: {
          qualification_track: "symbol_specific",
          cache_hit: false,
          audit_records: [{
            key: auditRecordKey,
            label: "Ticket 150 upstream audit record",
            artifact_identity: "fixture-artifact:ticket-150",
            artifact_path: "robustness.audit_records[0]",
            upstream_identities: { source: "ticket-57-fixture" },
            evidence_kind: "fixture",
            provenance: { computed: false, source: "test fixture" },
            dimensions: {},
            summary: {},
            freshness: "fixture",
            computation_status: "fixture",
            gates: [],
            failure_reasons: [],
          }],
        },
      },
    });
  });

  await page.goto(
    `/research-v2/#/projects/${projectId}/results/search/${jobId}/trials/0` +
      `?result=${encodeURIComponent(resultId!)}&section=evidence_and_audit` +
      `&audit=${encodeURIComponent(auditRecordKey)}`,
  );

  const record = page.locator(`#evidence-artifact-record-${auditRecordKey}`);
  await expect(record).toBeFocused();
  const recordDetails = record.locator("summary");
  await expect(recordDetails).toBeVisible();
  await page.keyboard.press("Tab");
  await expect(recordDetails).toBeFocused();
});

test("selects backend benchmark choices without changing the primary strategy", async ({ page }) => {
  let project = {
    id: "project-ticket55-browser", name: "Ticket55 mocked", revision: 4,
    lifecycle_state: "draft", resume_step: "research",
    created_at: "2026-01-01T00:00:00Z", updated_at: "2026-01-01T00:00:00Z",
    references: { data: "data-1", configuration: "config-1" },
  };
  const catalogue = {
    project,
    definitions: [
      { kind: "buy_and_hold", label: "Buy and hold", purpose: "Contextual baseline", limitations: ["Does not trade the grid."], available: true },
      { kind: "fixed_grid", label: "Fixed grid", purpose: "Fixed comparison", limitations: ["Not regime-aware."], available: true },
      { kind: "legacy_price_drift", label: "Legacy price-drift grid", purpose: "Historical comparator", limitations: ["Not eligible for promotion."], available: true },
    ],
    artifacts: [],
    historical_artifacts: [],
    selection: null,
  };
  const configurationCatalogue = {
    schema_version: "ticket90-fixture/v1",
    strategy_family: "regime_aware",
    fields: [],
    groups: [],
    exclusions: [],
  };
  const configuration = {
    configuration_id: "config-1",
    project_id: project.id,
    project_revision: project.revision,
    schema_version: "ticket90-fixture/v1",
    strategy_family: "regime_aware",
    requested: {},
    effective: {},
    review: {
      valid: true,
      requested: {},
      effective: {},
      derived: {},
      dataset_interval: "1m",
      warmup_bars: 0,
      warmup_duration_seconds: 0,
      estimated_eligible_replay_start: null,
      active_fields: [],
      ignored_fields: [],
      configuration_identity: "configuration-ticket90",
      errors: [],
    },
    staled_dependencies: {},
    created_at: "2026-01-01T00:00:00Z",
  };
  const requests: unknown[] = [];
  const benchmarkJobUrls: string[] = [];
  let durableHeaderJobs: Record<string, unknown>[] = [];
  const unexpectedApiRequests: string[] = [];
  await page.route("**/api/**", async (route) => {
    const request = route.request();
    const url = new URL(request.url());
    const method = request.method();
    const path = url.pathname;
    const json = (body: unknown, status = 200) => route.fulfill({
      status,
      contentType: "application/json",
      body: JSON.stringify(body),
    });

    if (method === "GET" && path === "/api/health") {
      return json({ status: "ok" });
    }
    if (method === "GET" && path === `/api/studio/research/projects/${project.id}`) {
      return json(project);
    }
    if (method === "GET" && path === `/api/studio/research/projects/${project.id}/configuration/catalogue`) {
      return json(configurationCatalogue);
    }
    if (method === "GET" && path === `/api/studio/research/projects/${project.id}/configuration`) {
      return json(configuration);
    }
    if (method === "GET" && path === `/api/studio/research/projects/${project.id}/data-workspace`) {
      return json({ project, symbols: [], datasets: [], acquisitions: [], selection: null });
    }
    if (method === "GET" && path === `/api/studio/research/projects/${project.id}/results/catalogue`) {
      return json({
        project_id: project.id,
        project_revision: project.revision,
        generated_at: "2026-09-19T00:00:00Z",
        items: [],
        supported_job_families: [],
        unsupported_job_families: [],
        lifecycle_values: [],
        sort_fields: [],
      });
    }
    if (method === "GET" && path === `/api/studio/research/projects/${project.id}/candidates`) {
      return json({
        project_id: project.id,
        project_revision: project.revision,
        search_family_identity: "family-ticket55-browser",
        qualification_track: "symbol_specific",
        qualification_policy_id: "candidate-qualification-policy/v1",
        ranking_policy: { identity: "ranking-ticket55-browser", description: "Fixture policy." },
        evidence_identities: {},
        candidates: [],
        selection: null,
        handoff: { eligible: false, blocking_reasons: ["No selected candidate."], manifest: null },
      });
    }
    if (method === "GET" && path === `/api/studio/research/projects/${project.id}/durable-jobs/summary`) {
      return json({
        schema_version: "research-durable-job-summary/v1",
        project_id: project.id,
        generated_at: "2026-09-19T00:00:00Z",
        jobs: durableHeaderJobs,
        total: durableHeaderJobs.length,
        truncated: false,
      });
    }
    if (method === "GET" && path === `/api/studio/research/projects/${project.id}/benchmarks/catalogue`) {
      return json(catalogue);
    }
    if (method === "GET" && path === `/api/studio/research/projects/${project.id}/benchmarks/compare`) {
      return json({ comparable: false, mismatches: { allocation: ["allocation-a", "allocation-b"] } });
    }
    if (
      method === "GET" &&
      path === "/api/studio/research/benchmarks/jobs" &&
      [...url.searchParams.keys()].length === 1 &&
      url.searchParams.get("project_id") === project.id
    ) {
      benchmarkJobUrls.push(url.toString());
      return json([]);
    }
    if (method === "GET" && path === `/api/studio/research/projects/${project.id}/search/jobs`) {
      return json([]);
    }
    if (method === "POST" && path === `/api/studio/research/projects/${project.id}/search/preview`) {
      return json({
        valid: true,
        project_id: project.id,
        project_revision: project.revision,
        execution_mode: "parameter_search",
        engine_identity: "engine-ticket55",
        build_identity: "build-ticket55",
        dataset_identity: "dataset-ticket55",
        range_identity: "range-ticket55",
        configuration_identity: "config-ticket55",
        family_identity: "family-ticket55",
        raw_combination_count: 1,
        evaluated_trial_budget: 1,
        generated_trial_count: 1,
        deterministic_policy: "deterministic_staged_search/v1",
        effective: {},
        validation_plan: {},
        rejected_trials: 0,
        holdout_exposed: false,
        estimated_work: "small",
      });
    }
    if (method === "POST" && path === `/api/studio/research/projects/${project.id}/search/jobs`) {
      const searchJob = {
        id: "search-ticket55-browser",
        status: "RUNNING",
        activity_state: "ACTIVE",
        project_id: project.id,
        progress: 8,
        phase: "REPLAYING",
        elapsed_seconds: 1,
        attempted_trials: 0,
        planned_trials: 1,
        completed_trials: 0,
        failed_trials: 0,
        invalid_trials: 0,
        duplicate_trials: 0,
        rejected_trials: 0,
        executed_trials: 0,
        reused_trials: 0,
        work_completed: 0,
        work_total: 10,
        work_unit: "one_minute_bars",
        request: { execution_mode: "parameter_search" },
        preview: { generated_trial_count: 1, execution_mode: "parameter_search" },
      };
      durableHeaderJobs = [
        ...durableHeaderJobs,
        {
          schema_version: "research-durable-job-summary/v1",
          id: searchJob.id,
          project_id: project.id,
          family: "search",
          state: "RUNNING",
          lifecycle_status: "RUNNING",
          created_at: "2026-09-19T00:00:02Z",
          updated_at: "2026-09-19T00:00:03Z",
          elapsed_seconds: 1,
          progress: 8,
          phase: "REPLAYING",
          checkpoint: "search-inputs-bound",
          reason: "Backend is replaying the admitted search family.",
        },
      ];
      return json(searchJob, 202);
    }
    if (method === "POST" && path === `/api/studio/research/projects/${project.id}/benchmarks`) {
      const body = request.postDataJSON();
      requests.push(body);
      durableHeaderJobs = [{
        schema_version: "research-durable-job-summary/v1",
        id: "benchmark-ticket55-browser",
        project_id: project.id,
        family: "benchmark",
        state: "RUNNING",
        lifecycle_status: "RUNNING",
        created_at: "2026-09-19T00:00:00Z",
        updated_at: "2026-09-19T00:00:01Z",
        elapsed_seconds: 1,
        progress: 12,
        phase: "REPLAYING",
        checkpoint: "benchmark-inputs-bound",
        reason: "Backend is replaying the admitted benchmark inputs.",
        benchmark_kind: "buy_and_hold",
      }];
      project = { ...project, revision: 5, references: { ...project.references, benchmark: "selection-1" } };
      return json({
        project,
        selection: { selection_id: "selection-1", project_id: project.id, project_revision: 5, artifact_ids: ["artifact-1"], created_at: "2026-01-01T00:00:00Z" },
        artifacts: [], jobs: [],
      }, 202);
    }

    const unexpected = `${method} ${path}${url.search}`;
    unexpectedApiRequests.push(unexpected);
    await route.abort();
    throw new Error(
      `Ticket 90 browser fixture unexpectedly received ${unexpected}; ` +
      "add an exact mock instead of reaching the real backend.",
    );
  });

  await page.goto(`/research-v2/#/projects/${project.id}/research`);
  await page.getByRole("button", { name: /^Benchmarks/ }).click();
  await expect(page.getByRole("heading", { name: "Choose comparison evidence" })).toBeVisible();
  await expect(page.getByText(/never replace or edit your regime-aware configuration/i)).toBeVisible();
  await page.getByLabel("Buy and hold").check();
  await page.getByRole("button", { name: "Save benchmark choices" }).click();
  await expect(page.getByText(/Benchmark choices saved/)).toBeVisible();
  expect(requests).toEqual([{ expected_revision: 4, benchmarks: [{ kind: "buy_and_hold", parameters: {} }] }]);
  expect(benchmarkJobUrls).toHaveLength(1);
  expect(new URL(benchmarkJobUrls[0]).searchParams.get("project_id")).toBe(project.id);
  await expect(page.getByText("No durable research jobs")).toBeVisible();
  await page.getByText("No durable research jobs").click();
  await page.getByRole("button", { name: "Refresh durable jobs" }).click();
  await expect(page.getByText("Durable jobs · 1 active")).toBeVisible();
  await expect(page.getByText("Running")).toBeVisible();
  await expect(page.getByRole("link", { name: /Reattach in Research benchmark-ticket55-browser/ })).toHaveAttribute(
    "href",
    `#/projects/${project.id}/research?stage=benchmarks&job=benchmark-ticket55-browser`,
  );
  await page.goto(`/research-v2/#/projects/${project.id}/research?stage=benchmarks&job=benchmark-ticket55-browser`);
  await expect(page.getByText("Durable jobs · 1 active")).toBeVisible();
  await page.reload();
  await expect(page.getByText("Durable jobs · 1 active")).toBeVisible();
  expect(unexpectedApiRequests, "all API requests in this mocked workflow must be fixture-handled").toEqual([]);
  await expect(page.getByText("Strategy bound")).toBeVisible();
  await expect(page.getByText("revision 5", { exact: true })).toBeVisible();
  const searchStage = page.getByRole("button", { name: /^Search\b/ });
  await expect(searchStage).toBeEnabled();
  await searchStage.click();
  await expect(page.getByRole("heading", { name: "Choose how to run this configuration" })).toBeVisible();
  await page.getByRole("radio", { name: /Run parameter search/ }).click();
  await page.getByRole("button", { name: "Review execution plan" }).click();
  await expect(page.getByText("Plan ready")).toBeVisible();
  await page.getByRole("button", { name: "Start research run" }).click();
  await expect(page.getByText("Parameter search", { exact: true })).toBeVisible();
  await page.getByText("Durable jobs · 1 active").click();
  await page.getByRole("button", { name: "Refresh durable jobs" }).click();
  await expect(page.getByText("Durable jobs · 2 active")).toBeVisible();
  await expect(page.getByRole("link", { name: /Reattach in Research search-ticket55-browser/ })).toHaveAttribute(
    "href",
    `#/projects/${project.id}/research?stage=search&job=search-ticket55-browser`,
  );
  for (const destination of ["data", "results", "candidates"]) {
    await page.evaluate(({ destination, projectId }) => {
      window.location.hash = `#/projects/${projectId}/${destination}`;
    }, { destination, projectId: project.id });
    await expect(page).toHaveURL(new RegExp(`#/projects/${project.id}/${destination}$`));
    await expect(page.getByText("Durable jobs · 2 active")).toBeVisible();
    if (destination === "candidates") {
      await expect(page.getByText("No candidate decisions are available for this search family yet.")).toBeVisible();
    }
  }
  await page.evaluate((projectId) => {
    window.location.hash = `#/projects/${projectId}`;
  }, project.id);
  await expect(page).toHaveURL(new RegExp(`#/projects/${project.id}$`));
  await expect(page.getByText("Durable jobs · 2 active")).toBeVisible();
  await page.setViewportSize({ width: 390, height: 844 });
  const overflow = await page.evaluate(
    () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
  );
  expect(overflow).toBeLessThanOrEqual(1);
});
