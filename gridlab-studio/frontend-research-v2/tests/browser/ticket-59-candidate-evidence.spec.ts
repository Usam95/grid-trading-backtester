import { stat } from "node:fs/promises";
import { expect, test } from "@playwright/test";

async function sqliteFootprint(): Promise<number> {
  const database = process.env.TICKET59_DATABASE;
  if (!database) return 0;
  const files = [database, `${database}-wal`, `${database}-shm`];
  const sizes = await Promise.all(files.map(async (file) => {
    try {
      return (await stat(file)).size;
    } catch (error) {
      if ((error as NodeJS.ErrnoException).code === "ENOENT") return 0;
      throw error;
    }
  }));
  return sizes.reduce((total, size) => total + size, 0);
}

test("reconnects an actual Search candidate to robustness, audit, and comparison evidence", async ({
  page,
  request,
}) => {
  test.setTimeout(2_700_000);
  const storageBytesBefore = await sqliteFootprint();
  const resumeProjectId = process.env.TICKET59_RESUME_PROJECT_ID;
  let projectId: string;
  let projectPath: string;
  let searchJobId: string;

  if (resumeProjectId) {
    projectId = resumeProjectId;
    projectPath = `/api/studio/research/projects/${projectId}`;
    const resumedProjectResponse = await request.get(projectPath);
    expect(resumedProjectResponse.ok()).toBeTruthy();
    const resumedProject = await resumedProjectResponse.json() as { id: string; name: string };
    expect(resumedProject.name).toMatch(/^Ticket 59 production evidence /);
    const resumedCatalogueResponse = await request.get(`${projectPath}/results/catalogue`);
    expect(resumedCatalogueResponse.ok()).toBeTruthy();
    const resumedCatalogue = await resumedCatalogueResponse.json() as {
      items: Array<{
        job_id: string;
        job_type: string;
        candidates: Array<{ result_id: string | null; links: { result: string | null } }>;
      }>;
    };
    const resumedSearch = resumedCatalogue.items.find((item) =>
      item.job_type === "parameter_search_family"
      && item.candidates.filter((candidate) => candidate.result_id && candidate.links.result).length >= 2,
    );
    expect(resumedSearch).toBeDefined();
    searchJobId = resumedSearch!.job_id;
  } else {
  const projectCreateResponse = await request.post("/api/studio/research/projects", {
    data: { name: `Ticket 59 production evidence ${Date.now()}` },
  });
  expect(projectCreateResponse.status()).toBe(201);
  const project = await projectCreateResponse.json() as { id: string; name: string; revision: number };
  expect(project.name).toMatch(/^Ticket 59 production evidence /);
  projectId = project.id;
  projectPath = `/api/studio/research/projects/${projectId}`;
  const reopenedProjectResponse = await request.get(projectPath);
  expect(reopenedProjectResponse.ok()).toBeTruthy();
  await expect(reopenedProjectResponse.json()).resolves.toMatchObject({
    id: projectId,
    name: project.name,
  });

  // The available archive closes in February 2026. Its 10 reserved months
  // begin in April 2025, so use the preceding verified development month.
  const developmentSearchStart = "2025-03-01T00:00:00.000Z";
  const developmentSearchEnd = "2025-04-01T00:00:00.000Z";
  const resolvedSelectionResponse = await request.post("/api/studio/gridlab/datasets/selection", {
    data: {
      symbol: "BTCEUR",
      start: developmentSearchStart,
      end: developmentSearchEnd,
      strict_replay: true,
    },
  });
  expect(resolvedSelectionResponse.ok()).toBeTruthy();
  const resolvedSelection = await resolvedSelectionResponse.json() as {
    dataset_identity: string;
    range_identity: string;
    strict_replay_readiness: string;
  };
  expect(resolvedSelection.strict_replay_readiness).toBe("ready");
  const dataBindingResponse = await request.post(`${projectPath}/data-selection`, {
    data: {
      expected_revision: project.revision,
      symbol: "BTCEUR",
      start: developmentSearchStart,
      end: developmentSearchEnd,
      role: "strict_replay",
      dataset_identity: resolvedSelection.dataset_identity,
      range_identity: resolvedSelection.range_identity,
    },
  });
  expect(dataBindingResponse.status()).toBe(201);
  const dataBinding = await dataBindingResponse.json() as {
    project: { revision: number };
    selection: { dataset_identity: string; range_identity: string };
  };

  const developmentConfiguration = {
    "grid.direction": "long",
    "bootstrap.base_fraction": 0.25,
  };
  // Keep the opening allocation fixed and vary approved rung sizing.
  const searchDomains = [{ path: "sizing.value", values: [10, 70] }];
  const configurationPreviewResponse = await request.post(`${projectPath}/configuration/preview`, {
    data: { values: developmentConfiguration },
  });
  expect(configurationPreviewResponse.ok()).toBeTruthy();
  expect((await configurationPreviewResponse.json()).valid).toBe(true);
  const configurationSaveResponse = await request.post(`${projectPath}/configuration`, {
    data: {
      expected_revision: dataBinding.project.revision,
      values: developmentConfiguration,
    },
  });
  expect(configurationSaveResponse.status()).toBe(201);
  const configurationSave = await configurationSaveResponse.json() as {
    project: { revision: number };
    configuration: { configuration_id: string };
  };
  expect(configurationSave.configuration.configuration_id).toBeTruthy();

  const benchmarkResponse = await request.post(`${projectPath}/benchmarks`, {
    data: {
      expected_revision: configurationSave.project.revision,
      benchmarks: [{ kind: "buy_and_hold", parameters: {} }],
    },
  });
  expect(benchmarkResponse.status()).toBe(202);
  const benchmarkBinding = await benchmarkResponse.json() as {
    project: { revision: number };
    jobs: Array<{ id: string }>;
  };
  expect(benchmarkBinding.jobs.length).toBeGreaterThan(0);
  for (const benchmarkJob of benchmarkBinding.jobs) {
    await expect.poll(async () => {
      const response = await request.get(
        `/api/studio/research/benchmarks/jobs/${benchmarkJob.id}`,
        { params: { project_id: projectId } },
      );
      expect(response.ok()).toBeTruthy();
      return (await response.json() as { status: string }).status;
    }, { timeout: 120_000, intervals: [1_000, 2_000, 4_000] }).toBe("COMPLETED");
  }
  await page.goto(`/research-v2/#/projects/${projectId}/results`);
  await expect(page.getByRole("main")).toBeVisible();
  await expect(page).toHaveURL(new RegExp(`projects/${projectId}/results`));

  const initialCatalogueResponse = await request.get(`${projectPath}/results/catalogue`);
  expect(initialCatalogueResponse.ok()).toBeTruthy();
  const initialCatalogue = await initialCatalogueResponse.json() as {
    project_revision: number;
  };
  const searchPlanResponse = await request.post(`${projectPath}/search/preview`, {
    data: {
      expected_revision: initialCatalogue.project_revision,
      execution_mode: "parameter_search",
      domains: searchDomains,
      trial_budget: 2,
      seed: 4104,
    },
  });
  expect(searchPlanResponse.ok()).toBeTruthy();
  const searchPlan = await searchPlanResponse.json() as {
    valid: boolean;
    family_identity: string;
    errors: string[];
  };
  expect(searchPlan.valid, searchPlan.errors.join("; ")).toBe(true);

  const searchSubmissionResponse = await request.post(`${projectPath}/search/jobs`, {
    data: {
      expected_revision: initialCatalogue.project_revision,
      execution_mode: "parameter_search",
      domains: searchDomains,
      trial_budget: 2,
      seed: 4104,
      reviewed_plan_identity: searchPlan.family_identity,
    },
  });
  expect(searchSubmissionResponse.status()).toBe(202);
  const searchJob = await searchSubmissionResponse.json() as { id: string };
  searchJobId = searchJob.id;
  expect(searchJobId).toBeTruthy();
  await expect.poll(async () => {
    const response = await request.get(`${projectPath}/search/jobs/${searchJobId}`);
    expect(response.ok()).toBeTruthy();
    const body = await response.json() as { status: string };
    return body.status;
  }, { timeout: 180_000, intervals: [1_000, 2_000, 4_000] }).toBe("COMPLETED");
  const terminalResponse = await request.get(`${projectPath}/search/jobs/${searchJobId}`);
  const terminal = await terminalResponse.json() as {
    completed_trials: number;
    executed_trials: number;
  };
  expect(terminal.completed_trials).toBeGreaterThanOrEqual(2);
  expect(terminal.executed_trials).toBeGreaterThanOrEqual(2);
  }

  const catalogueResponse = await request.get(`${projectPath}/results/catalogue`);
  expect(catalogueResponse.ok()).toBeTruthy();
  const catalogue = await catalogueResponse.json() as {
    items: Array<{
      job_id: string;
      job_type: string;
      candidates: Array<{
        ordinal: number;
        result_id: string | null;
        links: { result: string | null };
      }>;
    }>;
  };
  const search = catalogue.items.find((item) =>
    item.job_id === searchJobId
    && item.job_type === "parameter_search_family",
  );
  const candidates = (search?.candidates ?? []).filter(
    (candidate) => candidate.result_id && candidate.links.result,
  );
  expect(candidates.length).toBeGreaterThanOrEqual(2);
  console.log(`Ticket 59 E2E identities: ${JSON.stringify({
    project_id: projectId,
    search_job_id: searchJobId,
    result_ids: candidates.map((candidate) => candidate.result_id),
  })}`);

  const selected = candidates[0];
  const comparisonPeer = candidates.find(
    (candidate) => candidate.ordinal !== selected.ordinal,
  );
  expect(comparisonPeer).toBeDefined();
  const resultId = selected.result_id!;
  const evidencePath = `${projectPath}/results/search-jobs/${searchJobId}/trials/${selected.ordinal}/evidence`;
  const robustnessJobPath = `${projectPath}/results/search-jobs/${searchJobId}/trials/${selected.ordinal}/robustness-job`;
  const evidenceResponse = await request.get(evidencePath, {
    params: { result_id: resultId },
  });
  expect(evidenceResponse.ok()).toBeTruthy();
  let evidence = await evidenceResponse.json() as {
    project_id: string;
    job_id: string;
    candidate_ordinal: number;
    result_id: string;
    binding_status: string;
    binding_reason: string;
    binding?: {
      candidate_configuration_identity: string;
      dataset_identity: string;
      calendar_identity: string;
    };
    calendar_readiness?: {
      status: string;
      calendar_identity: string;
      calendar_start?: string | null;
      calendar_end_exclusive?: string | null;
      development_start?: string | null;
      development_end_exclusive?: string | null;
      locked_holdout_start?: string | null;
      locked_holdout_end_exclusive?: string | null;
      development_months: number;
      locked_holdout_months: number;
      search_range_start: string;
      search_range_end_exclusive: string;
      eligible_symbols?: string[];
      search_range_in_development: boolean;
      locked_holdout_status: string;
      holdout_values_exposed: boolean;
    } | null;
    robustness: {
      status: string;
      freshness: string;
      job_id?: string | null;
      cache_hit?: boolean;
      computed?: boolean | null;
      provenance_kind?: string | null;
      gate_outcome?: string | null;
      identities?: Record<string, string | null>;
      failure_reasons?: string[];
      walk_forward?: Record<string, unknown> | null;
      regime_cells?: Array<{ cell?: string }>;
      adaptation_states?: Array<{ state?: string }>;
      panel_symbols?: Array<{
        symbol?: string;
        flow_adjusted_return?: number | null;
        expanding_return?: number | null;
        max_drawdown?: number | null;
        completed_cycles?: number | null;
      }>;
      stress?: {
        combined?: {
          flow_adjusted_total_result?: number | null;
          drawdown?: number | null;
        };
        settings?: Array<{
          result?: number | null;
          drawdown?: number | null;
          completed_cycles?: number | null;
        }>;
      };
      audit_records?: Array<{
        key: string;
        label: string;
        artifact_identity?: string | null;
        artifact_path: string;
        upstream_identities?: Record<string, string | null>;
        evidence_kind?: string | null;
        provenance: Record<string, unknown>;
        dimensions: Record<string, unknown>;
        freshness: string;
        computation_status: string;
        gates: unknown[];
        failure_reasons: string[];
      }>;
      diagnostic_whole_development_replay?: Record<string, unknown>;
    };
  };
  let selectedProducerDurationMs = 0;
  let selectedArtifactBytes = 0;
  let selectedMaterializationDurationMs = 0;
  expect(evidence).toMatchObject({
    project_id: projectId,
    job_id: searchJobId,
    candidate_ordinal: selected.ordinal,
    result_id: resultId,
  });
  expect(evidence.binding_status).toBe("bound");
  if (resumeProjectId) {
    expect(evidence.robustness.status).toBe("completed");
    expect(evidence.robustness.computed).toBe(true);
    expect(evidence.robustness.job_id).toBeTruthy();
  } else {
    expect(evidence.robustness.status).toBe("not_submitted");
    expect(evidence.robustness.cache_hit).toBe(false);
  }
  expect(evidence.calendar_readiness).toMatchObject({
    status: "ready",
    calendar_start: expect.any(String),
    calendar_end_exclusive: expect.any(String),
    development_start: expect.any(String),
    development_end_exclusive: expect.any(String),
    locked_holdout_start: expect.any(String),
    locked_holdout_end_exclusive: expect.any(String),
    development_months: 34,
    locked_holdout_months: 10,
    eligible_symbols: ["BTCEUR", "ETHEUR", "SOLEUR", "XRPEUR", "ADAEUR"],
    search_range_in_development: true,
    locked_holdout_status: "NOT_EVALUATED",
    holdout_values_exposed: false,
  });
  const calendar = evidence.calendar_readiness!;
  const calendarStart = new Date(calendar.calendar_start!);
  const calendarEnd = new Date(calendar.calendar_end_exclusive!);
  const developmentStart = new Date(calendar.development_start!);
  const developmentEnd = new Date(calendar.development_end_exclusive!);
  const holdoutStart = new Date(calendar.locked_holdout_start!);
  const holdoutEnd = new Date(calendar.locked_holdout_end_exclusive!);
  const monthIndex = (value: Date) =>
    value.getUTCFullYear() * 12 + value.getUTCMonth();
  for (const boundary of [
    calendarStart,
    calendarEnd,
    developmentStart,
    developmentEnd,
    holdoutStart,
    holdoutEnd,
  ]) {
    expect(Number.isNaN(boundary.getTime())).toBe(false);
    expect(boundary.getUTCDate()).toBe(1);
    expect(boundary.getUTCHours()).toBe(0);
    expect(boundary.getUTCMinutes()).toBe(0);
    expect(boundary.getUTCSeconds()).toBe(0);
    expect(boundary.getUTCMilliseconds()).toBe(0);
  }
  expect(developmentStart.getTime()).toBe(calendarStart.getTime());
  expect(holdoutStart.getTime()).toBe(developmentEnd.getTime());
  expect(holdoutEnd.getTime()).toBe(calendarEnd.getTime());
  expect(monthIndex(developmentEnd) - monthIndex(developmentStart)).toBe(34);
  expect(monthIndex(holdoutEnd) - monthIndex(holdoutStart)).toBe(10);
  const searchStart = Date.parse(calendar.search_range_start);
  const searchEnd = Date.parse(calendar.search_range_end_exclusive);
  expect(searchStart).toBeGreaterThanOrEqual(developmentStart.getTime());
  expect(searchEnd).toBeLessThanOrEqual(developmentEnd.getTime());
  expect(calendar.search_range_in_development).toBe(true);
  expect(evidence.binding?.calendar_identity).toBe(evidence.calendar_readiness?.calendar_identity);

  const resultUrl = `/research-v2/${selected.links.result}&section=robustness`;
  await page.goto(resultUrl);
  const selectedUrl = page.url();
  await expect(page.getByRole("heading", { name: "Selected result" })).toBeVisible();
  await expect(page.getByText(resultId, { exact: true }).first()).toBeVisible();
  await expect(page.getByRole("heading", { name: "Robustness", exact: true })).toBeVisible();
  await expect(page.getByRole("heading", { name: "Candidate calendar readiness" })).toBeVisible();
  await expect(page.getByText(evidence.calendar_readiness!.calendar_identity, { exact: true }).first()).toBeVisible();
  expect(page.url()).toContain(`projects/${projectId}/results/search/${searchJobId}`);

  if (evidence.binding_status === "bound") {
    expect(evidence.binding).toBeDefined();
    expect(evidence.binding?.dataset_identity).toBeTruthy();
    if (!resumeProjectId) expect(evidence.robustness.cache_hit).toBe(false);
    const selectedProducerStarted = performance.now();
    if (evidence.robustness.status !== "completed") {
      const responsePromise = page.waitForResponse((response) =>
        response.url().includes("/robustness-job")
        && response.request().method() === "POST",
      );
      await page.getByRole("button", { name: "Submit robustness job" }).click();
      const submissionResponse = await responsePromise;
      expect(submissionResponse.status()).toBe(202);
      const submitted = await submissionResponse.json() as typeof evidence;
      expect(submitted.result_id).toBe(resultId);
      expect(submitted.project_id).toBe(projectId);
      expect(submitted.candidate_ordinal).toBe(selected.ordinal);
      expect(submitted.robustness.job_id).toBeTruthy();
      await expect(page.getByRole("progressbar", { name: "Robustness job progress" })).toBeVisible();
      await page.reload();
      await expect(page.getByText(resultId, { exact: true }).first()).toBeVisible();
      const reattached = await request.get(evidencePath, {
        params: { result_id: resultId },
      });
      expect(reattached.ok()).toBeTruthy();
      const resumed = await reattached.json() as typeof evidence;
      expect(resumed.robustness.job_id).toBe(submitted.robustness.job_id);
      expect(["queued", "running", "resumable", "completed"]).toContain(
        resumed.robustness.status,
      );
      await expect.poll(async () => {
        const current = await request.get(evidencePath, {
          params: { result_id: resultId },
        });
        expect(current.ok()).toBeTruthy();
        const body = await current.json() as typeof evidence;
        return body.robustness.status;
      }, { timeout: 1_200_000, intervals: [1_000, 2_000, 4_000] }).toBe("completed");
    }
    if (resumeProjectId && evidence.robustness.job_id) {
      const selectedJobResponse = await request.get(
        `/api/studio/panel-robustness/jobs/${evidence.robustness.job_id}`,
      );
      expect(selectedJobResponse.ok()).toBeTruthy();
      selectedProducerDurationMs = (await selectedJobResponse.json() as { elapsed_seconds: number }).elapsed_seconds * 1000;
    } else {
      selectedProducerDurationMs = performance.now() - selectedProducerStarted;
    }

    const selectedMaterializationStarted = performance.now();
    const completedResponse = await request.get(evidencePath, {
      params: { result_id: resultId },
    });
    const selectedArtifactBody = await completedResponse.body();
    selectedMaterializationDurationMs = performance.now() - selectedMaterializationStarted;
    selectedArtifactBytes = selectedArtifactBody.byteLength;
    expect(completedResponse.ok()).toBeTruthy();
    expect(selectedArtifactBytes).toBeGreaterThan(0);
    const completed = JSON.parse(new TextDecoder().decode(selectedArtifactBody)) as typeof evidence;
    expect(completed.robustness.computed).toBe(true);
    expect(completed.robustness.provenance_kind).toBe("COMPUTED");
    expect(completed.robustness.freshness).toBe("current");
    const walkForward = completed.robustness.walk_forward ?? {};
    const walkForwardSummary = walkForward.summary as Record<string, unknown>;
    const holdout = walkForwardSummary.holdout as Record<string, unknown>;
    const dataWindowContract = walkForward.data_window_contract as Record<string, unknown>;
    const lockedHoldout = dataWindowContract.locked_holdout as Record<string, unknown>;
    expect(holdout.status).toBe("NOT_EVALUATED");
    expect(holdout.dataset_identity ?? null).toBeNull();
    expect(lockedHoldout.status).toBe("NOT_EVALUATED");
    expect(lockedHoldout.values_exposed).toBe(false);
    expect(lockedHoldout.dataset_identity ?? null).toBeNull();
    expect(completed.robustness.identities?.candidate_configuration).toBe(
      completed.binding?.candidate_configuration_identity,
    );
    expect(completed.robustness.identities?.calendar).toBe(
      completed.calendar_readiness?.calendar_identity,
    );
    expect(completed.robustness.gate_outcome).toMatch(/^(PASSED|FAILED|NOT_EVALUATED)$/);
    evidence = completed;
    await page.reload();
    await expect(page.getByRole("heading", { name: "Selected result" })).toBeVisible();
    await expect(page.getByRole("list", { name: "Robustness gate matrix" })).toBeVisible();
    expect(await page.getByRole("list", { name: "Robustness gate matrix" }).getByRole("listitem").count()).toBeGreaterThan(0);
    const auditKeys = new Set((evidence.robustness.audit_records ?? []).map((record) => record.key));
    const requiredAuditKeys = [
      ...(evidence.robustness.panel_symbols ?? []).map((item) => `panel_symbol_${item.symbol}`),
      ...(evidence.robustness.regime_cells ?? []).map((item) =>
        `regime_cell_${String((item as { cell?: string }).cell ?? "").replaceAll(":", "_")}`,
      ),
      ...(evidence.robustness.adaptation_states ?? []).map((item) =>
        `adaptation_state_${String((item as { state?: string }).state ?? "")}`,
      ),
      ...["rolling_primary", "expanding_sensitivity"].map((path) =>
        `walk_forward_BTCEUR_${path}`,
      ),
    ];
    expect(requiredAuditKeys.length).toBeGreaterThan(0);
    for (const key of requiredAuditKeys) expect(auditKeys.has(key), key).toBe(true);
    const renderedAuditHrefs = await page.locator('a[href*="section=evidence_and_audit&audit="]')
      .evaluateAll((anchors) => anchors.map((anchor) => (anchor as HTMLAnchorElement).getAttribute("href") ?? ""));
    for (const key of requiredAuditKeys) {
      expect(renderedAuditHrefs.some((href) => {
        const query = href.split("?").at(-1) ?? "";
        return new URLSearchParams(query).get("audit") === key;
      }), key)
        .toBe(true);
    }

    const sectionNavigation = page.getByRole("navigation", { name: "Result sections" });
    await sectionNavigation.getByRole("link", { name: "Performance", exact: true }).click();
    await expect(page.locator("#result-section-performance"))
      .toContainText("Integrity-checked partition loaded");
    const regimePartitionStarted = performance.now();
    const regimePartitionResponse = page.waitForResponse((response) =>
      response.request().method() === "GET"
      && new URL(response.url()).pathname.includes("/sections/regimes_and_adaptation"),
    );
    await sectionNavigation.getByRole("link", { name: "Regimes & adaptation", exact: true }).click();
    const loadedRegimePartitionResponse = await regimePartitionResponse;
    expect(loadedRegimePartitionResponse.ok()).toBeTruthy();
    const regimePartitionBytes = Number(loadedRegimePartitionResponse.headers()["content-length"] ?? 0);
    console.log(`Ticket 59 regime partition: ${JSON.stringify({
      response_duration_ms: Math.round(performance.now() - regimePartitionStarted),
      response_bytes: regimePartitionBytes || null,
    })}`);
    await expect(page.locator("#result-section-regimes_and_adaptation"))
      .toContainText("Integrity-checked partition loaded", { timeout: 60_000 });
    await expect(page.getByRole("heading", { name: "Analytical regimes and adaptation states" })).toBeVisible();
    const firstRegimeCell = evidence.robustness.regime_cells?.[0]?.cell;
    expect(firstRegimeCell).toBeTruthy();
    const firstRegimeKey = `regime_cell_${firstRegimeCell!.replaceAll(":", "_")}`;
    const firstRegimeRecord = evidence.robustness.audit_records?.find((record) => record.key === firstRegimeKey);
    expect(firstRegimeRecord?.artifact_identity).toBeTruthy();
    expect(firstRegimeRecord?.upstream_identities).toBeTruthy();
    expect(firstRegimeRecord?.evidence_kind).toBeTruthy();
    expect(firstRegimeRecord?.dimensions).toBeTruthy();
    expect(firstRegimeRecord?.freshness).toMatch(/^(current|stale|unknown)$/);
    expect(firstRegimeRecord?.computation_status).toBeTruthy();
    expect(firstRegimeRecord?.gates.length).toBeGreaterThan(0);
    await page.getByRole("link", { name: `Review ${firstRegimeCell} evidence` }).click();
    expect(page.url()).toContain(`audit=${firstRegimeKey}`);
    const selectedAuditRecord = page.locator(`#evidence-artifact-record-${firstRegimeKey}`);
    await expect(selectedAuditRecord.getByRole("heading", { name: firstRegimeRecord!.label })).toBeVisible();
    await expect(selectedAuditRecord).toBeFocused();
    await expect(selectedAuditRecord.getByText(firstRegimeRecord!.artifact_identity!, { exact: true })).toBeVisible();
    await expect(selectedAuditRecord.getByText(firstRegimeRecord!.artifact_path, { exact: true })).toBeVisible();
    await expect(selectedAuditRecord.getByText(/upstream_identities/)).toBeVisible();
    await sectionNavigation.getByRole("link", { name: "Robustness", exact: true }).click();
    await expect(page.getByRole("heading", { name: "Robustness", exact: true })).toBeVisible();
  } else {
    expect(evidence.binding_status).toBe("unavailable");
    expect(evidence.binding_reason).toBeTruthy();
    const submissionResponse = await request.post(robustnessJobPath, {
      params: { result_id: resultId },
    });
    expect(submissionResponse.status()).toBe(409);
    const refusal = await submissionResponse.json() as { detail: string };
    expect(refusal.detail).toBe(evidence.binding_reason);
    await expect(page.getByText(evidence.binding_reason, { exact: false })).toBeVisible();
    await expect(page.getByRole("button", { name: "Submit robustness job" })).toHaveCount(0);
    await page.reload();
    await expect(page).toHaveURL(selectedUrl);
    await expect(page.getByText(resultId, { exact: true }).first()).toBeVisible();
  }

  const peer = comparisonPeer!;
  const peerResultId = peer.result_id!;
  const peerEvidencePath = `${projectPath}/results/search-jobs/${searchJobId}/trials/${peer.ordinal}/evidence`;
  const peerRobustnessJobPath = `${projectPath}/results/search-jobs/${searchJobId}/trials/${peer.ordinal}/robustness-job`;
  const peerInitialResponse = await request.get(peerEvidencePath, {
    params: { result_id: peerResultId },
  });
  expect(peerInitialResponse.ok()).toBeTruthy();
  const peerInitial = await peerInitialResponse.json() as typeof evidence;
  expect(peerInitial.binding_status).toBe("bound");
  const peerAlreadyCompleted = peerInitial.robustness.status === "completed";
  if (resumeProjectId && peerAlreadyCompleted) {
    expect(peerInitial.robustness.status).toBe("completed");
    expect(peerInitial.robustness.computed).toBe(true);
  } else {
    expect(peerInitial.robustness.status).toBe("not_submitted");
    expect(peerInitial.robustness.cache_hit).toBe(false);
  }
  const peerProducerStarted = performance.now();
  const peerSubmissionResponse = await request.post(peerRobustnessJobPath, {
    params: { result_id: peerResultId },
  });
  expect(peerSubmissionResponse.status()).toBe(202);
  const peerSubmitted = await peerSubmissionResponse.json() as typeof evidence;
  expect(peerSubmitted.robustness.job_id).toBeTruthy();
  if (resumeProjectId && peerAlreadyCompleted) expect(peerSubmitted.robustness.cache_hit).toBe(true);
  await expect.poll(async () => {
    const current = await request.get(peerEvidencePath, {
      params: { result_id: peerResultId },
    });
    expect(current.ok()).toBeTruthy();
    return (await current.json() as typeof evidence).robustness.status;
  }, { timeout: 1_200_000, intervals: [1_000, 2_000, 4_000] }).toBe("completed");
  let peerProducerDurationMs = performance.now() - peerProducerStarted;
  if (resumeProjectId && peerSubmitted.robustness.job_id) {
    const peerJobResponse = await request.get(
      `/api/studio/panel-robustness/jobs/${peerSubmitted.robustness.job_id}`,
    );
    expect(peerJobResponse.ok()).toBeTruthy();
    peerProducerDurationMs = (await peerJobResponse.json() as { elapsed_seconds: number }).elapsed_seconds * 1000;
  }
  const peerMaterializationStarted = performance.now();
  const peerCompletedResponse = await request.get(peerEvidencePath, {
    params: { result_id: peerResultId },
  });
  expect(peerCompletedResponse.ok()).toBeTruthy();
  const peerArtifactBody = await peerCompletedResponse.body();
  const peerMaterializationDurationMs = performance.now() - peerMaterializationStarted;
  const peerArtifactBytes = peerArtifactBody.byteLength;
  const peerCompleted = JSON.parse(new TextDecoder().decode(peerArtifactBody)) as typeof evidence;
  expect(peerCompleted.robustness.computed).toBe(true);
  expect(peerCompleted.robustness.freshness).toBe("current");
  const peerWalkForward = peerCompleted.robustness.walk_forward ?? {};
  const peerWalkForwardSummary = peerWalkForward.summary as Record<string, unknown>;
  const peerHoldout = peerWalkForwardSummary.holdout as Record<string, unknown>;
  const peerDataWindowContract = peerWalkForward.data_window_contract as Record<string, unknown>;
  const peerLockedHoldout = peerDataWindowContract.locked_holdout as Record<string, unknown>;
  expect(peerHoldout.status).toBe("NOT_EVALUATED");
  expect(peerHoldout.dataset_identity ?? null).toBeNull();
  expect(peerLockedHoldout.status).toBe("NOT_EVALUATED");
  expect(peerLockedHoldout.values_exposed).toBe(false);
  expect(peerLockedHoldout.dataset_identity ?? null).toBeNull();
  expect(peerCompleted.binding?.candidate_configuration_identity).not.toBe(
    evidence.binding?.candidate_configuration_identity,
  );
  const selectedMetrics = evidence.robustness.panel_symbols?.find(
    (item) => item.symbol === "BTCEUR",
  );
  const peerMetrics = peerCompleted.robustness.panel_symbols?.find(
    (item) => item.symbol === "BTCEUR",
  );
  expect(selectedMetrics).toBeDefined();
  expect(peerMetrics).toBeDefined();
  const selectedStress = evidence.robustness.stress;
  const peerStress = peerCompleted.robustness.stress;
  const selectedStressSettings = selectedStress?.settings ?? [];
  const peerStressSettings = peerStress?.settings ?? [];
  expect(selectedStressSettings.length).toBeGreaterThan(0);
  expect(peerStressSettings.length).toBe(selectedStressSettings.length);
  // Fold-local selection can choose the same strategy for both candidates.
  // The frozen replay isolates the submitted configuration on common data.
  const selectedFrozen = evidence.robustness.diagnostic_whole_development_replay;
  const peerFrozen = peerCompleted.robustness.diagnostic_whole_development_replay;
  expect(selectedFrozen).toMatchObject({
    status: "COMPUTED",
    scope: "complete_development_range_in_sample",
    eligible_for_candidate_gates: false,
    holdout_exposed: false,
  });
  expect(peerFrozen).toMatchObject({
    status: "COMPUTED",
    scope: "complete_development_range_in_sample",
    eligible_for_candidate_gates: false,
    holdout_exposed: false,
    source_dataset_identity: selectedFrozen?.source_dataset_identity,
    start: selectedFrozen?.start,
    end_exclusive: selectedFrozen?.end_exclusive,
  });
  const materiallyDifferent = [
    [selectedFrozen?.flow_adjusted_return, peerFrozen?.flow_adjusted_return],
    [selectedFrozen?.realized_pnl, peerFrozen?.realized_pnl],
    [selectedFrozen?.completed_cycles, peerFrozen?.completed_cycles],
    [selectedFrozen?.max_drawdown, peerFrozen?.max_drawdown],
    [selectedMetrics?.flow_adjusted_return, peerMetrics?.flow_adjusted_return],
    [selectedMetrics?.expanding_return, peerMetrics?.expanding_return],
    [selectedMetrics?.max_drawdown, peerMetrics?.max_drawdown],
    [selectedMetrics?.completed_cycles, peerMetrics?.completed_cycles],
    [selectedStress?.combined?.flow_adjusted_total_result, peerStress?.combined?.flow_adjusted_total_result],
    [selectedStress?.combined?.drawdown, peerStress?.combined?.drawdown],
    ...selectedStressSettings.flatMap((setting, index) => {
      const peerSetting = peerStressSettings[index];
      return [
        [setting.result, peerSetting?.result],
        [setting.drawdown, peerSetting?.drawdown],
        [setting.completed_cycles, peerSetting?.completed_cycles],
      ];
    }),
  ].some(([first, second]) =>
    typeof first === "number"
    && typeof second === "number"
    && Math.abs(first - second) > 1e-6,
  );
  expect(materiallyDifferent).toBe(true);

  const exactReuseResponse = await request.post(robustnessJobPath, {
    params: { result_id: resultId },
  });
  expect(exactReuseResponse.status()).toBe(202);
  const exactReuse = await exactReuseResponse.json() as typeof evidence;
  expect(exactReuse.robustness.cache_hit).toBe(true);
  expect(exactReuse.robustness.identities?.artifact).toBe(
    evidence.robustness.identities?.artifact,
  );

  await page.getByRole("link", { name: "Review rolling-primary summary evidence" }).click();
  expect(page.url()).toContain(`projects/${projectId}/results/search/${searchJobId}`);
  expect(page.url()).toContain(`result=${encodeURIComponent(resultId)}`);
  expect(page.url()).toContain("section=evidence_and_audit");
  expect(page.url()).toContain("audit=walk_forward_BTCEUR_rolling_primary");
  await expect(page.getByRole("heading", { name: "Evidence & audit" })).toBeVisible();
  await expect(page.getByRole("heading", { name: "Rolling-primary walk-forward · BTCEUR" })).toBeVisible();
  const walkForwardAudit = evidence.robustness.audit_records?.find(
    (record) => record.key === "walk_forward_BTCEUR_rolling_primary",
  );
  expect(walkForwardAudit).toBeDefined();
  expect(walkForwardAudit?.artifact_identity).toBeTruthy();
  expect(walkForwardAudit?.artifact_path).toContain("panel.symbol_results[BTCEUR]");
  expect(walkForwardAudit?.computation_status).toBe("computed");
  expect(walkForwardAudit?.gates.length).toBeGreaterThan(0);
  const selectedWalkForwardRecord = page.locator(
    "#evidence-artifact-record-walk_forward_BTCEUR_rolling_primary",
  );
  await expect(selectedWalkForwardRecord.getByText(walkForwardAudit!.artifact_identity!, { exact: true })).toBeVisible();
  await expect(page.getByRole("heading", { name: "Robustness binding and identities" })).toBeVisible();
  await expect(page.getByText(evidence.binding_status, { exact: true })).toBeVisible();
  await page.getByRole("navigation", { name: "Result sections" })
    .getByRole("link", { name: "Compare" }).click();
  await expect(page.getByRole("heading", { name: "Compare", exact: true })).toBeVisible();

  const compareRequest = {
    candidates: [
      {
        job_id: searchJobId,
        candidate_ordinal: selected.ordinal,
        result_id: resultId,
      },
      {
        job_id: searchJobId,
        candidate_ordinal: peer.ordinal,
        result_id: peer.result_id!,
      },
    ],
  };
  const comparisonResponse = await request.post(`${projectPath}/results/compare`, {
    data: compareRequest,
  });
  expect(comparisonResponse.ok()).toBeTruthy();
  const comparison = await comparisonResponse.json() as {
    reason: string;
    groups: Array<{ candidates: unknown[] }>;
    exclusions: Array<{ candidate: { result_id: string }; reasons: string[] }>;
  };

  const peerLabel = `${searchJobId} candidate ${peer.ordinal + 1} (${peer.result_id})`;
  await page.getByLabel(peerLabel, { exact: true }).check();
  await page.getByRole("button", { name: "Compare selected candidates" }).click();
  const comparisonResult = page.locator(".result-candidate-comparison__result");
  await expect(comparisonResult.getByRole("status")).toHaveText(comparison.reason);
  if (comparison.groups.length > 0) {
    await expect(comparisonResult.getByRole("heading", { name: "Compatible result group 1" })).toBeVisible();
    await expect(comparisonResult.getByRole("table", { name: "Compatible candidates in group 1" })).toBeVisible();
  }
  if (comparison.exclusions.length > 0) {
    await expect(comparisonResult.getByRole("heading", { name: "Excluded results" })).toBeVisible();
    for (const exclusion of comparison.exclusions) {
      for (const reason of exclusion.reasons) {
        await expect(comparisonResult.getByText(reason, { exact: true }).first()).toBeVisible();
      }
    }
  }
  const storageBytesAfter = await sqliteFootprint();
  console.log(`Ticket 59 production measurements: ${JSON.stringify({
    selected_producer_duration_ms: Math.round(selectedProducerDurationMs),
    peer_producer_duration_ms: Math.round(peerProducerDurationMs),
    selected_artifact_response_bytes: selectedArtifactBytes,
    peer_artifact_response_bytes: peerArtifactBytes,
    selected_artifact_materialization_ms: Math.round(selectedMaterializationDurationMs),
    peer_artifact_materialization_ms: Math.round(peerMaterializationDurationMs),
    sqlite_bytes_before: storageBytesBefore,
    sqlite_bytes_after: storageBytesAfter,
    sqlite_growth_bytes: storageBytesAfter - storageBytesBefore,
    candidate_gate_outcomes: [evidence.robustness.gate_outcome, peerCompleted.robustness.gate_outcome],
    materially_different_configuration_identities: [
      evidence.binding?.candidate_configuration_identity,
      peerCompleted.binding?.candidate_configuration_identity,
    ],
  })}`);
});
