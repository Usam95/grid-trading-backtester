import { act, fireEvent, render, screen, within } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import { CandidatesWorkspace } from "./CandidatesWorkspace";
import type {
  CandidateHandoffManifest,
  CandidateSelectionRecord,
  ResearchCandidateDecisionView,
  ResearchCandidatesPort,
} from "../research/candidates";
import { ProjectError } from "../research/port";

const initialView: ResearchCandidateDecisionView = {
  project_id: "project-60",
  project_revision: 9,
  search_family_identity: "family-60-exact",
  qualification_track: "symbol_specific",
  qualification_policy_id: "candidate-qualification-policy/v1",
  ranking_policy: { identity: "ranking-policy-v1", description: "Backend hard gates followed by deterministic lexicographic criteria." },
  evidence_identities: { benchmark: "benchmark-60", walk_forward: "walk-forward-60", panel: "panel-60", adverse_execution: "adverse-60", invariants: "invariants-60" },
  // Deliberately use a non-ordinal order to prove that the UI preserves the
  // backend ordering instead of recomputing a client-side sort.
  candidates: [
    {
      candidate: { job_id: "search-60", candidate_ordinal: 2, result_id: "result-2" },
      symbol: "BTCEUR",
      configuration_identity: "configuration-2",
      eligibility: "eligible",
      eligibility_reasons: [],
      gates: [{ id: "holdout", label: "Holdout status", state: "passed", reason: "Available and unconsumed." }],
      evidence_identities: { execution: "execution-2", configuration: "configuration-2" },
      fixed_assumptions: [{ label: "Quote allocation", value: "250 EUR" }],
      practical_equivalence: { group: "equivalent-a", summary: "Within the backend-declared equivalence band." },
      plateau: { state: "stable", summary: "Neighbourhood evidence is available." },
      dsr: { status: "EVALUATED", eligible: true, dsr_probability: 0.98,
        threshold: 0.95, nonduplicated_trial_count: 12, family_trial_count: 3,
        exposure_snapshot_identity: "inspection-snapshot-fixture", semantics: "fixture-dsr/v2", blockers: [] },
    },
    {
      candidate: { job_id: "search-60", candidate_ordinal: 0, result_id: "result-0" },
      symbol: "BTCEUR",
      configuration_identity: "configuration-0",
      eligibility: "rejected",
      eligibility_reasons: ["Multiple-testing credibility gate failed."],
      gates: [{ id: "credibility", label: "Deflated Sharpe credibility", state: "failed", reason: "Exposure-adjusted threshold not met." }],
      evidence_identities: { execution: "execution-0" },
      fixed_assumptions: [],
      practical_equivalence: null,
      plateau: null,
    },
    {
      candidate: { job_id: "search-60", candidate_ordinal: 1, result_id: "result-1" },
      symbol: "BTCEUR",
      configuration_identity: "configuration-1",
      eligibility: "eligible",
      eligibility_reasons: [],
      gates: [],
      evidence_identities: { execution: "execution-1" },
      fixed_assumptions: [],
      practical_equivalence: null,
      plateau: null,
    },
  ],
  selection: null,
  handoff: { eligible: false, blocking_reasons: ["Authoritative holdout source metadata is unavailable."], manifest: null },
};

function selectionRecord(): CandidateSelectionRecord {
  return {
    id: "selection-60",
    candidate: { job_id: "search-60", candidate_ordinal: 2, result_id: "result-2" },
    rationale: "Stable neighborhood and complete evidence for the intended review.",
    recorded_at: "2026-09-01T10:00:00Z",
    ranking_policy_identity: "ranking-policy-v1",
    evidence_identities: initialView.evidence_identities,
    alternatives: [
      { candidate: { job_id: "search-60", candidate_ordinal: 2, result_id: "result-2" }, eligibility: "eligible", reasons: [] },
      { candidate: { job_id: "search-60", candidate_ordinal: 0, result_id: "result-0" }, eligibility: "rejected", reasons: ["Multiple-testing credibility gate failed."] },
      { candidate: { job_id: "search-60", candidate_ordinal: 1, result_id: "result-1" }, eligibility: "eligible", reasons: [] },
    ],
  };
}

function mockPort(): ResearchCandidatesPort & { calls: { decision: ReturnType<typeof vi.fn>; handoff: ReturnType<typeof vi.fn> } } {
  let current = initialView;
  const recordDecision = vi.fn(async (_projectId: string, _request: Parameters<ResearchCandidatesPort["recordCandidateDecision"]>[1]) => {
    const record = selectionRecord();
    current = { ...current, project_revision: 10, selection: record };
    return record;
  });
  const prepareHandoff = vi.fn(async (_projectId: string, _request: Parameters<ResearchCandidatesPort["prepareCandidateHandoff"]>[1]) => {
    const manifest: CandidateHandoffManifest = {
      id: "handoff-60",
      content_identity: "sha256:handoff-60",
      prepared_at: "2026-09-01T10:05:00Z",
      selection_id: "selection-60",
      immutable: true,
    };
    current = { ...current, project_revision: 11, handoff: { eligible: true, blocking_reasons: [], manifest } };
    return manifest;
  });
  return {
    getCandidateDecisionView: vi.fn(async () => current),
    recordCandidateDecision: recordDecision,
    prepareCandidateHandoff: prepareHandoff,
    calls: { decision: recordDecision, handoff: prepareHandoff },
  };
}

describe("CandidatesWorkspace", () => {
  it("renders the backend multiple-testing result and inventory identity", async () => {
    render(<CandidatesWorkspace port={mockPort()} projectId="project-60" />);
    const region = within(await screen.findByRole("region", { name: "Multiple-testing evidence" }));
    expect(region.getByText("0.98")).toBeTruthy();
    expect(region.getByText("0.95")).toBeTruthy();
    expect(region.getByText("12")).toBeTruthy();
    expect(region.getByText("inspection-snapshot-fixture")).toBeTruthy();
  });
  it("preserves backend order and gate outcomes, records exact selection, and retains alternatives", async () => {
    const port = mockPort();
    render(<CandidatesWorkspace port={port} projectId="project-60" />);

    const outcomes = await screen.findByRole("list", { name: /candidate outcomes/i });
    const entries = Array.from(outcomes.children).filter((child) => child.tagName === "LI");
    expect(entries[0].textContent).toContain("candidate 3");
    expect(entries[1].textContent).toContain("candidate 1");
    expect(entries[2].textContent).toContain("candidate 2");
    expect(screen.getAllByText("Multiple-testing credibility gate failed.").length).toBeGreaterThan(0);
    expect(outcomes.textContent).toContain("Exposure-adjusted threshold not met.");
    expect(screen.getByText(/equivalent-a/)).toBeTruthy();
    expect(screen.getByText(/neighbourhood evidence is available/i)).toBeTruthy();
    expect(screen.getByText("250 EUR")).toBeTruthy();

    expect(screen.queryByRole("radio", { name: "Select candidate 1, BTCEUR" })).toBeNull();
    fireEvent.click(screen.getByRole("radio", { name: "Select candidate 3, BTCEUR" }));
    fireEvent.change(screen.getByLabelText("Decision rationale"), {
      target: { value: "Stable neighborhood and complete evidence for the intended review." },
    });
    fireEvent.click(screen.getByRole("button", { name: "Record candidate decision" }));

    await screen.findByRole("heading", { name: "Recorded candidate decision" });
    expect(port.calls.decision).toHaveBeenCalledWith("project-60", {
      expected_revision: 9,
      candidate: { job_id: "search-60", candidate_ordinal: 2, result_id: "result-2" },
      qualification_track: "symbol_specific",
      qualification_policy_id: "candidate-qualification-policy/v1",
      rationale: "Stable neighborhood and complete evidence for the intended review.",
    });
    expect(screen.getByText("selection-60")).toBeTruthy();
    expect(screen.getAllByText(/candidate 1 · result-0/).length).toBeGreaterThan(0);
    expect(screen.getAllByText("Multiple-testing credibility gate failed.").length).toBeGreaterThan(0);
    expect(screen.getByText("Authoritative holdout source metadata is unavailable.")).toBeTruthy();
    expect((screen.getByRole("button", { name: "Prepare handoff manifest" }) as HTMLButtonElement).disabled).toBe(true);
  });

  it("retains the selected candidate and rationale across a refreshed decision view", async () => {
    const port = mockPort();
    render(<CandidatesWorkspace port={port} projectId="project-60" />);

    await screen.findByRole("list", { name: /candidate outcomes/i });
    fireEvent.click(screen.getByRole("radio", { name: "Select candidate 3, BTCEUR" }));
    fireEvent.change(screen.getByLabelText("Decision rationale"), {
      target: { value: "Keep the evidence-linked candidate under review." },
    });

    fireEvent.click(screen.getByRole("button", { name: "Refresh review" }));

    await screen.findByRole("button", { name: "Record candidate decision" });
    expect((screen.getByRole("radio", { name: "Select candidate 3, BTCEUR" }) as HTMLInputElement).checked).toBe(true);
    expect((screen.getByLabelText("Decision rationale") as HTMLTextAreaElement).value).toBe(
      "Keep the evidence-linked candidate under review.",
    );
    expect(port.getCandidateDecisionView).toHaveBeenCalledTimes(2);
  });

  it("reloads a fresh revision after a stale decision and keeps the draft for deliberate retry", async () => {
    const port = mockPort();
    port.getCandidateDecisionView = vi.fn()
      .mockResolvedValueOnce(initialView)
      .mockResolvedValueOnce({ ...initialView, project_revision: 10 })
      .mockResolvedValueOnce({ ...initialView, project_revision: 11, selection: selectionRecord() });
    port.calls.decision.mockRejectedValueOnce(new ProjectError("stale", "stale project revision"));
    render(<CandidatesWorkspace port={port} projectId="project-60" />);

    await screen.findByRole("list", { name: /candidate outcomes/i });
    fireEvent.click(screen.getByRole("radio", { name: "Select candidate 3, BTCEUR" }));
    fireEvent.change(screen.getByLabelText("Decision rationale"), {
      target: { value: "Retry only after checking the refreshed evidence." },
    });
    fireEvent.click(screen.getByRole("button", { name: "Record candidate decision" }));

    expect(await screen.findByRole("alert")).toBeTruthy();
    expect(port.getCandidateDecisionView).toHaveBeenCalledTimes(2);
    expect((screen.getByRole("radio", { name: "Select candidate 3, BTCEUR" }) as HTMLInputElement).checked).toBe(true);
    expect((screen.getByLabelText("Decision rationale") as HTMLTextAreaElement).value).toBe(
      "Retry only after checking the refreshed evidence.",
    );

    fireEvent.click(screen.getByRole("button", { name: "Record candidate decision" }));

    await screen.findByRole("heading", { name: "Recorded candidate decision" });
    expect(port.calls.decision).toHaveBeenNthCalledWith(2, "project-60", {
      expected_revision: 10,
      candidate: { job_id: "search-60", candidate_ordinal: 2, result_id: "result-2" },
      qualification_track: "symbol_specific",
      qualification_policy_id: "candidate-qualification-policy/v1",
      rationale: "Retry only after checking the refreshed evidence.",
    });
  });

  it("clears an in-memory decision draft when the workspace switches projects", async () => {
    const port = mockPort();
    let resolveNextView!: (value: ResearchCandidateDecisionView) => void;
    const nextProjectView = new Promise<ResearchCandidateDecisionView>((resolve) => {
      resolveNextView = resolve;
    });
    port.getCandidateDecisionView = vi.fn((projectId: string) =>
      projectId === "project-60" ? Promise.resolve(initialView) : nextProjectView,
    );
    const { rerender } = render(<CandidatesWorkspace port={port} projectId="project-60" />);

    await screen.findByRole("list", { name: /candidate outcomes/i });
    fireEvent.click(screen.getByRole("radio", { name: "Select candidate 3, BTCEUR" }));
    fireEvent.change(screen.getByLabelText("Decision rationale"), {
      target: { value: "This draft belongs to project 60." },
    });
    rerender(<CandidatesWorkspace port={port} projectId="project-61" />);

    expect(screen.queryByRole("list", { name: /candidate outcomes/i })).toBeNull();
    expect(screen.getByText("Loading candidate review…")).toBeTruthy();
    resolveNextView({ ...initialView, project_id: "project-61" });

    await screen.findByRole("list", { name: /candidate outcomes/i });
    expect((screen.getByRole("radio", { name: "Select candidate 3, BTCEUR" }) as HTMLInputElement).checked).toBe(false);
    expect((screen.getByLabelText("Decision rationale") as HTMLTextAreaElement).value).toBe("");
  });

  it("keeps the current project visible if a previous request fails late", async () => {
    const port = mockPort();
    let rejectOld!: (reason: Error) => void;
    const oldRequest = new Promise<ResearchCandidateDecisionView>((_, reject) => { rejectOld = reject; });
    port.getCandidateDecisionView = vi.fn((id: string) => id === "project-60"
      ? oldRequest
      : Promise.resolve({ ...initialView, project_id: id }));
    const { rerender } = render(<CandidatesWorkspace port={port} projectId="project-60" />);
    rerender(<CandidatesWorkspace port={port} projectId="project-61" />);
    await screen.findByRole("list", { name: "Candidate outcomes" });
    await act(async () => rejectOld(new Error("Expired request")));
    expect(screen.getByRole("list", { name: "Candidate outcomes" })).toBeTruthy();
    expect(screen.queryByText("Expired request")).toBeNull();
  });

  it("explains how to produce candidates when the project has no Search family", async () => {
    const port = mockPort();
    port.getCandidateDecisionView = vi.fn(async () => ({ ...initialView, search_family_identity: "", candidates: [] }));
    render(<CandidatesWorkspace port={port} projectId="project-60" />);
    expect(await screen.findByRole("heading", { name: "No candidate results yet" })).toBeTruthy();
    expect(screen.getByRole("link", { name: "Go to Research" }).getAttribute("href")).toBe("#/projects/project-60/research");
    expect(screen.queryByRole("button", { name: "Record candidate decision" })).toBeNull();
  });

  it("restores the recorded decision and rationale after remount when returned by the backend", async () => {
    const port = mockPort();
    const firstRender = render(<CandidatesWorkspace port={port} projectId="project-60" />);

    await screen.findByRole("list", { name: /candidate outcomes/i });
    fireEvent.click(screen.getByRole("radio", { name: "Select candidate 3, BTCEUR" }));
    fireEvent.change(screen.getByLabelText("Decision rationale"), {
      target: { value: "Stable neighborhood and complete evidence for the intended review." },
    });
    fireEvent.click(screen.getByRole("button", { name: "Record candidate decision" }));
    await screen.findByRole("heading", { name: "Recorded candidate decision" });

    firstRender.unmount();
    render(<CandidatesWorkspace port={port} projectId="project-60" />);

    expect(await screen.findByRole("heading", { name: "Recorded candidate decision" })).toBeTruthy();
    expect(screen.getByText("Stable neighborhood and complete evidence for the intended review.")).toBeTruthy();
    expect(screen.getByText("selection-60")).toBeTruthy();
    expect(port.getCandidateDecisionView).toHaveBeenCalledWith(
      "project-60",
      "symbol_specific",
    );
  });

  it("prepares an eligible immutable manifest without implying qualification or runtime authority", async () => {
    const port = mockPort();
    const view = { ...initialView, ...{ selection: selectionRecord() }, handoff: { eligible: true, blocking_reasons: [], manifest: null } };
    port.getCandidateDecisionView = vi.fn(async () => view);
    const updated = { ...view, project_revision: 10 };
    port.getCandidateDecisionView = vi.fn()
      .mockResolvedValueOnce(view)
      .mockResolvedValueOnce({ ...updated, handoff: {
        eligible: true,
        blocking_reasons: [],
        manifest: {
          id: "handoff-60",
          content_identity: "sha256:handoff-60",
          prepared_at: "2026-09-01T10:05:00Z",
          selection_id: "selection-60",
          immutable: true,
        },
      } });

    render(<CandidatesWorkspace port={port} projectId="project-60" />);
    fireEvent.click(await screen.findByRole("button", { name: "Prepare handoff manifest" }));

    await screen.findByText("sha256:handoff-60");
    expect(port.calls.handoff).toHaveBeenCalledWith("project-60", {
      expected_revision: 9,
      selection_id: "selection-60",
    });
    expect(screen.getByText(/does not admit a package, start qualification, or grant trading authority/i)).toBeTruthy();
    expect(screen.getByText(/immutable · prepared for later qualification review/i)).toBeTruthy();
  });
});
