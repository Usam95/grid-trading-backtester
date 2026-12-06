import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import { DataWorkspace } from "./DataWorkspace";
import type { ArchiveSyncJob, DatasetAnalysisResponse, GridLabDatasetSelectionResponse, ResearchDataPort, ResearchDataSelectionBindResponse, ResearchDataWorkspace, ResearchProject } from "../research/port";

const project: ResearchProject = {
  id: "project-data",
  name: "Data flow",
  revision: 3,
  lifecycle_state: "draft",
  resume_step: "data",
  created_at: "2026-01-01T00:00:00Z",
  updated_at: "2026-01-01T00:00:00Z",
  references: {},
};

const range = { identity: "range-2026", start: "2026-01-01T00:00:00Z", end: "2026-01-31T00:00:00Z" };

function workspace(): ResearchDataWorkspace {
  const dataset = (symbol: string, readiness: "ready" | "partial", state: "available_locally" | "partially_downloaded") => ({
    symbol,
    quote_asset: "EUR",
    interval: "1m",
    archive_id: "archive-eur",
    dataset_id: `dataset-${symbol}`,
    readiness,
    analysis_ranges: [range],
    verified_ranges: readiness === "ready" ? [range] : [],
    coverage: { first_date: "2026-01-01", last_date: "2026-01-31", intervals: ["1m"], known_gap_dates: readiness === "partial" ? ["2026-01-14"] : [], evidence_urls: [] },
    local_coverage: readiness === "partial" ? { first_date: "2026-01-01", last_date: "2026-01-14", intervals: ["1m"], known_gap_dates: ["2026-01-14"], evidence_urls: [] } : { first_date: "2026-01-01", last_date: "2026-01-31", intervals: ["1m"], known_gap_dates: [], evidence_urls: [] },
    blocking_reasons: readiness === "partial" ? ["Missing January partitions"] : [],
    quality_findings: readiness === "partial" ? ["Gap detected in official history"] : [],
    pending_partition_months: readiness === "partial" ? ["2026-01"] : [],
    estimated_download_bytes: 2_000_000,
    estimated_additional_storage_bytes: 3_000_000,
    stored_bytes: 1_000_000,
    partition_count: 1,
    partition_identities: ["partition-2026-01"],
    partition_checksums: [`sha256:${symbol.toLowerCase()}-2026-01`],
    total_rows: 44_640,
    validation: { status: readiness === "ready" ? "verified" : "partial", rows: 44_640, gaps: readiness === "partial" ? 1 : 0, duplicates: 0, invalid_records: 0, out_of_order: 0, blocked_partitions: 0, total_partitions: 1, verified_partitions: readiness === "ready" ? 1 : 0 },
    freshness: "2026-02-01T00:00:00Z",
    state,
  });
  return {
    project,
    archive_id: "archive-eur",
    archive_status: "ready",
    blocking_reasons: [],
    retrieved_at: "2026-02-01T00:00:00Z",
    symbols: [
      { symbol: "BTCEUR", quote_asset: "EUR", interval: "1m", state: "partially_downloaded", analysis_readiness: "ready", strict_replay_readiness: "blocked", pending_partition_months: ["2026-01"] },
      { symbol: "ETHEUR", quote_asset: "EUR", interval: "1m", state: "available_locally", analysis_readiness: "ready", strict_replay_readiness: "ready", pending_partition_months: [] },
    ],
    datasets: [dataset("BTCEUR", "partial", "partially_downloaded"), dataset("ETHEUR", "ready", "available_locally")],
    acquisitions: [],
    selection: null,
  } as unknown as ResearchDataWorkspace;
}

function fakePort() {
  const current = workspace();
  const port: ResearchDataPort = {
    loadDataWorkspace: vi.fn(async () => current),
    startOrReuseAcquisition: vi.fn(async () => ({ id: "job-1", status: "QUEUED", scope: "symbol", symbol: "BTCEUR", progress: 0, phase: "QUEUED", completed_partitions: 0, failed_partitions: 0, total_partitions: 1, created_at: "2026-01-01T00:00:00Z", updated_at: "2026-01-01T00:00:00Z" } as unknown as ArchiveSyncJob)),
    cancelAcquisition: vi.fn(async () => ({ id: "job-1", status: "CANCELLING", scope: "symbol", symbol: "BTCEUR", progress: 50, phase: "CANCELLING", completed_partitions: 0, failed_partitions: 0, total_partitions: 1, created_at: "2026-01-01T00:00:00Z", updated_at: "2026-01-01T00:00:00Z" } as unknown as ArchiveSyncJob)),
    analyzeRange: vi.fn(async () => ({ status: "ready", artifact_id: null, report_id: null, analysis: null, coverage: { start: range.start, end: range.end }, dataset: current.datasets[1], downsampled: false, failure_reasons: [], freshness: "2026-02-01T00:00:00Z", profile: "descriptive.v1", quality: null, range, returned_points: 20, source_interval: "1m", source_rows: 20 } as unknown as DatasetAnalysisResponse)),
    resolveDataSelection: vi.fn(async () => ({ dataset_identity: "resolved-dataset-ETHEUR", range_identity: "resolved-range-2026" } as unknown as GridLabDatasetSelectionResponse)),
    bindDataSelection: vi.fn(async () => ({ project: { ...project, revision: 4, references: { data: "selection-1" } }, selection: { selection_id: "selection-1", project_id: project.id, project_revision: 4, symbol: "ETHEUR", quote_asset: "EUR", interval: "1m", role: "strict_replay", archive_id: "archive-eur", dataset_id: "dataset-ETHEUR", dataset_identity: "dataset-ETHEUR", range_identity: range.identity, requested_start: range.start, requested_end: range.end, partition_identities: ["partition-2026-01"], analysis_readiness: "ready", strict_replay_readiness: "ready", blocking_reasons: [], findings: [], created_at: "2026-02-01T00:00:00Z" }, staled_dependencies: [] } as unknown as ResearchDataSelectionBindResponse)),
  };
  return { port, current };
}

describe("Research Data destination", () => {
  it("renders backend range labels in UTC like the datetime controls", async () => {
    const localToLocaleString = vi.spyOn(Date.prototype, "toLocaleString").mockImplementation(function (_locales, options) {
      return options?.timeZone === "UTC" ? "UTC 2026-01-01 00:00" : "LOCAL 2026-01-01 01:00";
    });
    try {
      const { port } = fakePort();
      render(<DataWorkspace port={port} project={project} onProjectChange={vi.fn()} />);

      expect(await screen.findByDisplayValue("2026-01-01T00:00")).toBeTruthy();
      expect(screen.getAllByText("UTC 2026-01-01 00:00").length).toBeGreaterThan(0);
      expect(screen.queryByText("LOCAL 2026-01-01 01:00")).toBeNull();
    } finally {
      localToLocaleString.mockRestore();
    }
  });

  it("filters backend symbols and never binds while browsing", async () => {
    const { port } = fakePort();
    render(<DataWorkspace port={port} project={project} onProjectChange={vi.fn()} />);
    expect(await screen.findByRole("button", { name: /BTCEUR/ })).toBeTruthy();
    fireEvent.change(screen.getByLabelText("Filter symbols"), { target: { value: "eth" } });
    expect(screen.queryByRole("button", { name: /BTCEUR/ })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: /ETHEUR/ }));
    expect(port.bindDataSelection).not.toHaveBeenCalled();
  });

  it("shows a descriptive blocker and progressive provenance without fabricating strict readiness", async () => {
    const { port } = fakePort();
    render(<DataWorkspace port={port} project={project} onProjectChange={vi.fn()} />);
    await screen.findByText(/No local history for BTCEUR|BTCEUR coverage/);
    expect(screen.getAllByText(/contains gaps and can be analyzed/i).length).toBeGreaterThan(0);
    expect(screen.getByText("Review data quality and provenance")).toBeTruthy();
    fireEvent.click(screen.getByText("Review data quality and provenance"));
    expect(screen.getByText("Missing January partitions")).toBeTruthy();
  });

  it("requires the explicit strict replay action and reports the backend bind result", async () => {
    const { port } = fakePort();
    const onProjectChange = vi.fn();
    render(<DataWorkspace port={port} project={project} onProjectChange={onProjectChange} />);
    fireEvent.click(await screen.findByRole("button", { name: /ETHEUR/ }));
    fireEvent.click(screen.getByLabelText("Use for strict replay"));
    expect(screen.getByRole("status", { name: "Data selection status" }).textContent).toBe("");
    const action = await screen.findByRole("button", { name: "Use in Research" });
    await waitFor(() => expect((action as HTMLButtonElement).disabled).toBe(false));
    fireEvent.click(action);
    expect(await screen.findByRole("heading", { name: "Review data selection" })).toBeTruthy();
    expect(screen.getByText("resolved-dataset-ETHEUR")).toBeTruthy();
    expect(screen.getByText("resolved-range-2026")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Confirm and bind" }));
    await waitFor(() => expect(port.bindDataSelection).toHaveBeenCalledTimes(1));
    expect(port.resolveDataSelection).toHaveBeenCalledTimes(1);
    expect(port.resolveDataSelection).toHaveBeenCalledWith({ symbol: "ETHEUR", strict_replay: true, start: `${range.start.slice(0, -1)}.000Z`, end: `${range.end.slice(0, -1)}.000Z` });
    expect(port.bindDataSelection).toHaveBeenCalledWith(project.id, expect.objectContaining({ dataset_identity: "resolved-dataset-ETHEUR", range_identity: "resolved-range-2026" }));
    expect(onProjectChange).toHaveBeenCalledWith(expect.objectContaining({ revision: 4 }));
    expect(screen.getByText(/Bound selection: selection-1/)).toBeTruthy();
    expect(screen.getByRole("status", { name: "Data selection status" }).textContent).toBe("No references were detached. Existing immutable records remain available.");
  });

  it("confirms references before binding and reports only backend-detached immutable records", async () => {
    const { port } = fakePort();
    vi.mocked(port.bindDataSelection).mockImplementation(async () => ({
      project: { ...project, revision: 4, references: { data: "selection-1" } },
      selection: {} as ResearchDataSelectionBindResponse["selection"],
      staled_dependencies: ["search"],
    }));
    const projectWithReferences = { ...project, references: { data: "data-old", configuration: "config-1", benchmark: "benchmark-1", search: "search-1" } };
    render(<DataWorkspace port={port} project={projectWithReferences} onProjectChange={vi.fn()} />);
    fireEvent.click(await screen.findByRole("button", { name: /ETHEUR/ }));
    fireEvent.click(screen.getByLabelText("Use for strict replay"));
    fireEvent.click(await screen.findByRole("button", { name: "Use in Research" }));

    expect(await screen.findByText("Binding this data will detach these references: Strategy configuration, Benchmark selection, and Search. Their immutable records remain available.")).toBeTruthy();
    expect((screen.getByRole("button", { name: "Use in Research" }) as HTMLButtonElement).disabled).toBe(true);
    expect((screen.getByLabelText("Start") as HTMLInputElement).disabled).toBe(true);
    expect((screen.getByLabelText("End") as HTMLInputElement).disabled).toBe(true);
    expect((screen.getByRole("button", { name: /BTCEUR/ }) as HTMLButtonElement).disabled).toBe(true);
    fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
    expect(port.bindDataSelection).not.toHaveBeenCalled();
    expect(screen.queryByRole("heading", { name: "Confirm data change" })).toBeNull();

    fireEvent.click(screen.getByRole("button", { name: "Use in Research" }));
    expect(await screen.findByRole("heading", { name: "Review data selection" })).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Confirm and bind" }));
    expect((await screen.findByText("Detached references: Search. Their immutable records remain available.")).getAttribute("role")).toBe("status");
    expect(screen.queryByText(/Detached references: Strategy configuration/)).toBeNull();
  });

  it("keeps review actions locked while binding is in flight", async () => {
    const { port } = fakePort();
    let finishBind!: (response: ResearchDataSelectionBindResponse) => void;
    vi.mocked(port.bindDataSelection).mockReturnValue(new Promise((resolve) => { finishBind = resolve; }));
    render(<DataWorkspace port={port} project={project} onProjectChange={vi.fn()} />);
    fireEvent.click(await screen.findByRole("button", { name: /ETHEUR/ }));
    fireEvent.click(screen.getByLabelText("Use for strict replay"));
    fireEvent.click(await screen.findByRole("button", { name: "Use in Research" }));
    expect(await screen.findByRole("heading", { name: "Review data selection" })).toBeTruthy();

    fireEvent.click(screen.getByRole("button", { name: "Confirm and bind" }));

    expect((screen.getByRole("button", { name: "Attaching…" }) as HTMLButtonElement).disabled).toBe(true);
    expect((screen.getByRole("button", { name: "Confirm and bind" }) as HTMLButtonElement).disabled).toBe(true);
    expect((screen.getByRole("button", { name: "Cancel" }) as HTMLButtonElement).disabled).toBe(true);

    finishBind({
      project: { ...project, revision: 4, references: { data: "selection-1" } },
      selection: {} as ResearchDataSelectionBindResponse["selection"],
      staled_dependencies: [],
    });
    expect(await screen.findByText("No references were detached. Existing immutable records remain available.")).toBeTruthy();
  });

  it("refreshes the workspace after a stale identity bind response", async () => {
    const { port } = fakePort();
    vi.mocked(port.bindDataSelection).mockRejectedValue(new Error("dataset identity mismatch; the selected range was not silently re-resolved (HTTP 400)"));
    render(<DataWorkspace port={port} project={project} onProjectChange={vi.fn()} />);
    fireEvent.click(await screen.findByRole("button", { name: /ETHEUR/ }));
    fireEvent.click(screen.getByLabelText("Use for strict replay"));
    fireEvent.click(await screen.findByRole("button", { name: "Use in Research" }));
    fireEvent.click(await screen.findByRole("button", { name: "Confirm and bind" }));

    expect((await screen.findByRole("alert")).textContent).toContain("identity mismatch");
    await waitFor(() => expect(port.loadDataWorkspace).toHaveBeenCalledTimes(3));
    expect(port.bindDataSelection).toHaveBeenCalledTimes(1);
  });

  it("rejects confirmation if the reviewed dataset changes", async () => {
    const { port, current } = fakePort();
    render(<DataWorkspace port={port} project={project} onProjectChange={vi.fn()} />);
    fireEvent.click(await screen.findByRole("button", { name: /ETHEUR/ }));
    fireEvent.click(screen.getByLabelText("Use for strict replay"));
    fireEvent.click(await screen.findByRole("button", { name: "Use in Research" }));
    expect(await screen.findByRole("heading", { name: "Review data selection" })).toBeTruthy();

    current.datasets[1].dataset_id = "dataset-ETHEUR-updated";
    fireEvent.click(screen.getByRole("button", { name: "Confirm and bind" }));

    expect((await screen.findByRole("alert")).textContent).toContain("The reviewed selection changed");
    expect(port.bindDataSelection).not.toHaveBeenCalled();
  });

  it("rejects confirmation and refreshes if the project changes during review", async () => {
    const { port } = fakePort();
    const { rerender } = render(<DataWorkspace port={port} project={project} onProjectChange={vi.fn()} />);
    fireEvent.click(await screen.findByRole("button", { name: /ETHEUR/ }));
    fireEvent.click(screen.getByLabelText("Use for strict replay"));
    fireEvent.click(await screen.findByRole("button", { name: "Use in Research" }));
    expect(await screen.findByRole("heading", { name: "Review data selection" })).toBeTruthy();

    rerender(<DataWorkspace port={port} project={{ ...project, id: "project-updated", revision: 4 }} onProjectChange={vi.fn()} />);
    fireEvent.click(screen.getByRole("button", { name: "Confirm and bind" }));

    expect((await screen.findByRole("alert")).textContent).toContain("The project changed while you reviewed this selection");
    expect(port.bindDataSelection).not.toHaveBeenCalled();
    await waitFor(() => expect(port.loadDataWorkspace).toHaveBeenLastCalledWith("project-updated", undefined));
  });

  it("reveals a backend estimate before acquisition", async () => {
    const { port } = fakePort();
    render(<DataWorkspace port={port} project={project} onProjectChange={vi.fn()} />);
    fireEvent.click(await screen.findByRole("button", { name: "Repair missing data" }));
    expect(screen.getByRole("heading", { name: "Review download estimate" })).toBeTruthy();
    expect(screen.getByText(/Estimated download/)).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Start download" }));
    await waitFor(() => expect(port.startOrReuseAcquisition).toHaveBeenCalledWith("BTCEUR"));
    expect(port.cancelAcquisition).not.toHaveBeenCalled();
  });

  it("cancels an active acquisition only after the explicit action", async () => {
    const { port, current } = fakePort();
    current.acquisitions = [{ id: "job-1", status: "RUNNING", scope: "symbol", symbol: "BTCEUR", progress: 50, phase: "DOWNLOADING", completed_partitions: 1, failed_partitions: 0, total_partitions: 2, created_at: "2026-01-01T00:00:00Z", updated_at: "2026-01-01T00:00:00Z" } as unknown as ArchiveSyncJob];
    render(<DataWorkspace port={port} project={project} onProjectChange={vi.fn()} />);
    const cancel = await screen.findByRole("button", { name: "Cancel download" });
    expect(port.cancelAcquisition).not.toHaveBeenCalled();
    fireEvent.click(cancel);
    await waitFor(() => expect(port.cancelAcquisition).toHaveBeenCalledWith("job-1"));
  });
});
