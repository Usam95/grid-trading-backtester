import { expect, test } from "@playwright/test";

test("reconnects an actual Search candidate to robustness, audit, and comparison evidence", async ({
  page,
  request,
}) => {
  test.setTimeout(300_000);
  const projectsResponse = await request.get("/api/studio/research/projects");
  expect(projectsResponse.ok()).toBeTruthy();
  const projects = await projectsResponse.json() as Array<{ id: string; name: string }>;
  expect(projects).toHaveLength(1);
  expect(projects[0].name).toMatch(/^Ticket 104 smoke /);
  const projectId = projects[0].id;
  const projectPath = `/api/studio/research/projects/${projectId}`;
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
      domains: [{ path: "grid.levels", values: [8, 10] }],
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
      domains: [{ path: "grid.levels", values: [8, 10] }],
      trial_budget: 2,
      seed: 4104,
      reviewed_plan_identity: searchPlan.family_identity,
    },
  });
  expect(searchSubmissionResponse.status()).toBe(202);
  const searchJob = await searchSubmissionResponse.json() as { id: string };
  const searchJobId = searchJob.id;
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
  const evidence = await evidenceResponse.json() as {
    project_id: string;
    job_id: string;
    candidate_ordinal: number;
    result_id: string;
    binding_status: string;
    binding_reason: string;
    binding?: {
      candidate_configuration_identity: string;
      dataset_identity: string;
    };
    robustness: {
      status: string;
      freshness: string;
      job_id?: string | null;
      gate_outcome?: string | null;
      identities?: Record<string, string | null>;
      failure_reasons?: string[];
    };
  };
  expect(evidence).toMatchObject({
    project_id: projectId,
    job_id: searchJobId,
    candidate_ordinal: selected.ordinal,
    result_id: resultId,
  });

  const resultUrl = `/research-v2/${selected.links.result}&section=robustness`;
  await page.goto(resultUrl);
  const selectedUrl = page.url();
  await expect(page.getByRole("heading", { name: "Selected result" })).toBeVisible();
  await expect(page.getByText(resultId, { exact: true }).first()).toBeVisible();
  await expect(page.getByRole("heading", { name: "Robustness", exact: true })).toBeVisible();
  expect(page.url()).toContain(`projects/${projectId}/results/search/${searchJobId}`);

  if (evidence.binding_status === "bound") {
    expect(evidence.binding).toBeDefined();
    expect(evidence.binding?.dataset_identity).toBeTruthy();
    if (evidence.robustness.status !== "completed") {
      const responsePromise = page.waitForResponse((response) =>
        response.url().includes("/robustness-job")
        && response.request().method() === "POST",
      );
      await page.getByRole("button", { name: /durable Ticket 17 evidence/i }).click();
      const submissionResponse = await responsePromise;
      expect(submissionResponse.status()).toBe(202);
      const submitted = await submissionResponse.json() as typeof evidence;
      expect(submitted.result_id).toBe(resultId);
      expect(submitted.project_id).toBe(projectId);
      expect(submitted.candidate_ordinal).toBe(selected.ordinal);
      expect(submitted.robustness.job_id).toBeTruthy();
      await expect(page.getByRole("progressbar", { name: "Ticket 17 job progress" })).toBeVisible();
      await page.reload();
      await expect(page.getByText(resultId, { exact: true }).first()).toBeVisible();
      await expect.poll(async () => {
        const current = await request.get(evidencePath, {
          params: { result_id: resultId },
        });
        expect(current.ok()).toBeTruthy();
        const body = await current.json() as typeof evidence;
        return body.robustness.status;
      }, { timeout: 240_000, intervals: [1_000, 2_000, 4_000] }).toBe("completed");
    }

    const completedResponse = await request.get(evidencePath, {
      params: { result_id: resultId },
    });
    const completed = await completedResponse.json() as typeof evidence;
    expect(completed.robustness.freshness).toBe("current");
    expect(completed.robustness.identities?.candidate_configuration).toBe(
      completed.binding?.candidate_configuration_identity,
    );
    expect(completed.robustness.gate_outcome).toMatch(/^(PASSED|FAILED|NOT_EVALUATED)$/);
    await page.reload();
    await expect(page.getByRole("heading", { name: "Selected result" })).toBeVisible();
    await expect(page.getByRole("list", { name: "Robustness gate matrix" })).toBeVisible();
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
    await expect(page.getByRole("button", { name: /durable Ticket 17 evidence/i })).toHaveCount(0);
    await page.reload();
    await expect(page).toHaveURL(selectedUrl);
    await expect(page.getByText(resultId, { exact: true }).first()).toBeVisible();
  }

  await page.getByRole("navigation", { name: "Result sections" })
    .getByRole("link", { name: "Evidence & audit" }).click();
  await expect(page.getByRole("heading", { name: "Evidence & audit" })).toBeVisible();
  await expect(page.getByRole("heading", { name: "Ticket 17 binding and identities" })).toBeVisible();
  await expect(page.getByText(evidence.binding_status, { exact: true })).toBeVisible();
  await page.getByRole("navigation", { name: "Result sections" })
    .getByRole("link", { name: "Compare" }).click();
  await expect(page.getByRole("heading", { name: "Compare", exact: true })).toBeVisible();

  const peer = comparisonPeer!;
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
        await expect(comparisonResult.getByText(reason, { exact: true })).toBeVisible();
      }
    }
  }
});
