import { expect, test } from "@playwright/test";

/**
 * Positive decision flow against the real Studio route and SQLite store.
 * The isolated test app declares its Ticket 16/Ticket 17 upstream evidence as
 * synthetic. No production API response or candidate policy is mocked.
 */
test("records a candidate decision durably and retains the complete alternatives", async ({
  page,
  request,
}) => {
  expect((await request.post("/__ticket60/reset-isolated-state")).status()).toBe(200);
  const seedResponse = await request.post("/__ticket60/seed-selection-project");
  expect(seedResponse.status()).toBe(201);
  const seed = await seedResponse.json() as { project_id: string; synthetic: boolean; evidence_label: string };
  expect(seed.synthetic).toBe(true);
  expect(seed.evidence_label).toContain("SYNTHETIC TEST FIXTURE");

  const projectPath = `/api/studio/research/projects/${seed.project_id}`;
  const candidatesPath = `${projectPath}/candidates`;
  const initialResponse = await request.get(candidatesPath);
  expect(initialResponse.ok()).toBeTruthy();
  const initial = await initialResponse.json() as {
    project_revision: number;
    candidates: Array<{
      candidate: { job_id: string; candidate_ordinal: number; result_id: string };
      eligibility: string;
      reasons: string[];
      dsr: {
        dsr_probability: number | null;
        threshold: number | null;
        nonduplicated_trial_count: number;
        family_trial_count: number;
        exposure_snapshot_identity: string | null;
      };
    }>;
    selection: unknown;
  };
  expect(initial.selection).toBeNull();
  expect(initial.candidates).toHaveLength(3);
  expect(
    initial.candidates.slice(0, 2).every((candidate) => candidate.eligibility === "eligible"),
    JSON.stringify(initial.candidates),
  ).toBe(true);
  const rejectedAlternative = initial.candidates[2];
  expect(rejectedAlternative.eligibility).toBe("rejected");
  expect(rejectedAlternative.reasons).toContain("Synthetic static feasibility rejected candidate 3 before execution.");
  expect(rejectedAlternative.candidate.result_id).toBe("");

  await page.goto(`/research-v2/#/projects/${seed.project_id}/candidates`);
  await expect(page.getByRole("heading", { name: "Review the search family" })).toBeVisible();
  const chosen = initial.candidates[0].candidate;
  const radioName = `Select candidate ${chosen.candidate_ordinal + 1}, BTCEUR`;
  await page.getByRole("radio", { name: radioName }).check();
  const dsr = initial.candidates[0].dsr;
  expect(dsr.dsr_probability).not.toBeNull();
  expect(dsr.threshold).not.toBeNull();
  expect(dsr.exposure_snapshot_identity).toBeTruthy();
  const dsrRegion = page.getByRole("region", { name: "Multiple-testing evidence" }).first();
  await expect(dsrRegion.getByText(String(dsr.dsr_probability), { exact: true })).toBeVisible();
  await expect(dsrRegion.getByText(String(dsr.threshold), { exact: true })).toBeVisible();
  await expect(dsrRegion.getByText(String(dsr.nonduplicated_trial_count), { exact: true }).first()).toBeVisible();
  await expect(dsrRegion.getByText(String(dsr.family_trial_count), { exact: true }).first()).toBeVisible();
  await expect(dsrRegion.getByText(dsr.exposure_snapshot_identity, { exact: true })).toBeVisible();
  const rationale = "Synthetic browser-check rationale: recorded from the visible candidate review.";
  await page.getByLabel("Decision rationale").fill(rationale);

  const decisionResponse = page.waitForResponse((response) =>
    response.request().method() === "POST"
    && response.url().endsWith(`/api/studio/research/projects/${seed.project_id}/candidates/decision`),
  );
  await page.getByRole("button", { name: "Record candidate decision" }).click();
  expect((await decisionResponse).status()).toBe(200);

  await expect(page.getByRole("heading", { name: "Recorded candidate decision" })).toBeVisible();
  await expect(page.getByText(rationale, { exact: true })).toBeVisible();
  await expect(page.getByRole("heading", { name: "Alternatives retained" })).toBeVisible();
  const retainedAlternatives = page.getByRole("heading", { name: "Alternatives retained" })
    .locator("xpath=following-sibling::ul[1]");
  await expect(retainedAlternatives.getByText(/candidate 2 · synthetic-ticket60-result:1/)).toBeVisible();

  const persistedProject = await (await request.get(projectPath)).json() as {
    revision: number;
    lifecycle_state: string;
    references: { candidate: string | null };
  };
  const persistedResponse = await request.get(candidatesPath);
  expect(persistedResponse.ok()).toBeTruthy();
  const persisted = await persistedResponse.json() as {
    project_revision: number;
    candidates: Array<{ candidate: { result_id: string } }>;
    selection: {
      id: string;
      candidate: { job_id: string; candidate_ordinal: number; result_id: string };
      rationale: string;
      alternatives: Array<{
        candidate: { result_id: string; candidate_ordinal: number };
        eligibility: string;
        reasons: string[];
      }>;
    };
  };
  expect(persistedProject.lifecycle_state).toBe("candidate_selected");
  expect(persistedProject.revision).toBe(initial.project_revision + 1);
  expect(persistedProject.references.candidate).toBe(persisted.selection.id);
  expect(persisted.project_revision).toBe(persistedProject.revision);
  expect(persisted.selection.candidate).toEqual(chosen);
  expect(persisted.selection.rationale).toBe(rationale);
  expect(persisted.selection.alternatives).toHaveLength(initial.candidates.length);
  expect(persisted.selection.alternatives.map((alternative) => alternative.candidate.result_id).sort())
    .toEqual(initial.candidates.map((candidate) => candidate.candidate.result_id).sort());
  const storedRejected = persisted.selection.alternatives.find(
    (alternative) => alternative.candidate.candidate_ordinal === rejectedAlternative.candidate.candidate_ordinal,
  );
  expect(storedRejected?.eligibility).toBe("rejected");
  expect(storedRejected?.reasons).toContain("Synthetic static feasibility rejected candidate 3 before execution.");

  await page.reload();
  await expect(page.getByRole("heading", { name: "Recorded candidate decision" })).toBeVisible();
  await expect(page.getByText(rationale, { exact: true })).toBeVisible();
  await expect(page.getByRole("heading", { name: "Alternatives retained" })).toBeVisible();
  await expect(retainedAlternatives.getByText(/candidate 2 · synthetic-ticket60-result:1/)).toBeVisible();
  await expect(retainedAlternatives.getByText(/Synthetic static feasibility rejected candidate 3 before execution\./)).toBeVisible();
});

test("prepares an immutable development-only handoff for an unseen synthetic TESTEUR source", async ({
  page,
  request,
}) => {
  expect((await request.post("/__ticket60/reset-isolated-state")).status()).toBe(200);
  const seedResponse = await request.post("/__ticket60/seed-selection-project?symbol=TESTEUR");
  expect(seedResponse.status()).toBe(201);
  const seed = await seedResponse.json() as { project_id: string; synthetic: boolean; evidence_label: string };
  expect(seed.synthetic).toBe(true);
  expect(seed.evidence_label).toContain("SYNTHETIC TEST FIXTURE");

  const projectPath = `/api/studio/research/projects/${seed.project_id}`;
  const candidatesPath = `${projectPath}/candidates`;
  const initialResponse = await request.get(candidatesPath);
  expect(initialResponse.ok()).toBeTruthy();
  const initial = await initialResponse.json() as {
    project_revision: number;
    candidates: Array<{
      candidate: { job_id: string; candidate_ordinal: number; result_id: string };
      symbol: string;
      eligibility: string;
      reasons: string[];
    }>;
  };
  expect(initial.candidates).toHaveLength(3);
  expect(
    initial.candidates.slice(0, 2).every((candidate) => candidate.eligibility === "eligible"),
    JSON.stringify(initial.candidates),
  ).toBe(true);
  expect(initial.candidates[2].eligibility).toBe("rejected");
  expect(initial.candidates[2].reasons).toContain("Synthetic static feasibility rejected candidate 3 before execution.");
  expect(initial.candidates.every((candidate) => candidate.symbol === "TESTEUR")).toBe(true);

  await page.goto(`/research-v2/#/projects/${seed.project_id}/candidates`);
  await expect(page.getByRole("heading", { name: "Review the search family" })).toBeVisible();
  const chosen = initial.candidates[0].candidate;
  await page.getByRole("radio", { name: "Select candidate 1, TESTEUR" }).check();
  const rationale = "Synthetic TESTEUR browser lifecycle check; not economic evidence.";
  await page.getByLabel("Decision rationale").fill(rationale);
  const decisionResponse = page.waitForResponse((response) =>
    response.request().method() === "POST"
    && response.url().endsWith(`/api/studio/research/projects/${seed.project_id}/candidates/decision`),
  );
  await page.getByRole("button", { name: "Record candidate decision" }).click();
  expect((await decisionResponse).status()).toBe(200);

  const selectedResponse = await request.get(candidatesPath);
  expect(selectedResponse.ok()).toBeTruthy();
  const selectedView = await selectedResponse.json() as {
    project_revision: number;
    selection: {
      id: string;
      candidate: typeof chosen;
      alternatives: Array<{
        candidate: { candidate_ordinal: number };
        eligibility: string;
        reasons: string[];
      }>;
    };
    handoff: { eligible: boolean; blocking_reasons: string[]; manifest: unknown };
  };
  expect(selectedView.selection.candidate).toEqual(chosen);
  expect(selectedView.handoff.eligible, selectedView.handoff.blocking_reasons.join("; ")).toBe(true);
  expect(selectedView.handoff.blocking_reasons).toEqual([]);
  expect(selectedView.handoff.manifest).toBeNull();
  const rejectedAlternative = selectedView.selection.alternatives.find(
    (alternative) => alternative.candidate.candidate_ordinal === initial.candidates[2].candidate.candidate_ordinal,
  );
  expect(rejectedAlternative?.eligibility).toBe("rejected");
  expect(rejectedAlternative?.reasons).toContain("Synthetic static feasibility rejected candidate 3 before execution.");

  await expect(page.getByRole("button", { name: "Prepare handoff manifest" })).toBeEnabled();
  const handoffResponse = page.waitForResponse((response) =>
    response.request().method() === "POST"
    && response.url().endsWith(`/api/studio/research/projects/${seed.project_id}/candidates/handoff`),
  );
  await page.getByRole("button", { name: "Prepare handoff manifest" }).click();
  const firstManifest = await (await handoffResponse).json() as {
    id: string; content_identity: string; selection_id: string; immutable: boolean;
  };
  expect(firstManifest.immutable).toBe(true);
  expect(firstManifest.selection_id).toBe(selectedView.selection.id);

  const persistedProject = await (await request.get(projectPath)).json() as {
    revision: number; lifecycle_state: string; references: { candidate: string | null };
  };
  expect(persistedProject.lifecycle_state).toBe("handed_off");
  expect(persistedProject.revision).toBe(selectedView.project_revision + 1);
  expect(persistedProject.references.candidate).toBe(firstManifest.selection_id);

  const refreshedResponse = await request.get(candidatesPath);
  expect(refreshedResponse.ok()).toBeTruthy();
  const refreshed = await refreshedResponse.json() as {
    handoff: {
      eligible: boolean;
      manifest: { id: string; content_identity: string; selection_id: string; immutable: boolean } | null;
    };
  };
  expect(refreshed.handoff.eligible).toBe(true);
  expect(refreshed.handoff.manifest).toEqual(firstManifest);

  const storedResponse = await request.get(`/__ticket60/handoffs/${seed.project_id}/${firstManifest.id}`);
  expect(storedResponse.ok()).toBeTruthy();
  const stored = await storedResponse.json() as {
    payload: {
      preparation_only: boolean;
      manifest: { content_identity: string; runtime_authority: boolean; payload: { authority: { status: string } } };
    };
  };
  expect(stored.payload.preparation_only).toBe(true);
  expect(stored.payload.manifest.content_identity).toBe(firstManifest.content_identity);
  expect(stored.payload.manifest.payload.authority.status).toBe("DEVELOPMENT_ONLY");
  expect(stored.payload.manifest.runtime_authority).toBe(false);

  await page.reload();
  await expect(page.getByText(firstManifest.id, { exact: true })).toBeVisible();
  await expect(page.getByText(firstManifest.content_identity, { exact: true })).toBeVisible();
  await expect(page.getByText("Immutable · prepared for later qualification review", { exact: true })).toBeVisible();
});
