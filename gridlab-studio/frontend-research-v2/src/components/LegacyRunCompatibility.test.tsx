import { cleanup, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { LegacyRunCompatibility } from "./LegacyRunCompatibility";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("LegacyRunCompatibility", () => {
  it("loads the exact Experiments record and shows bounded persisted fields", async () => {
    const fetchMock = vi.fn().mockResolvedValue({
      ok: true,
      json: async () => ({
        id: "legacy id/1", status: "COMPLETED", created_at: "2026-01-01", updated_at: "2026-01-02",
        phase: "DONE", progress: 100, identity: { dataset: "data-id", configuration: "config-id" },
        result: { id: "run-id", primary_result: { verdict: "REVIEW", net_return: 0.1, final_equity: 11, completed_trades: 2, max_drawdown: 0.03 } },
      }),
    });
    vi.stubGlobal("fetch", fetchMock);
    render(<LegacyRunCompatibility family="experiments" jobId="legacy id/1" />);

    expect(await screen.findByText("run-id")).toBeTruthy();
    expect(fetchMock).toHaveBeenCalledWith("/api/studio/legacy/experiments-job?job_id=legacy+id%2F1");
    expect(screen.getByText(/not attached to a V2 project or candidate/i)).toBeTruthy();
    expect(screen.queryByRole("link", { name: "Open full record in Classic Studio" })).toBeNull();
  });

  it("shows a missing-record state for a 404 response", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue({ ok: false, status: 404 }));
    render(<LegacyRunCompatibility family="gridlab" jobId="missing" />);
    expect(await screen.findByRole("alert")).toBeTruthy();
    expect(screen.getByText("This legacy record was not found.")).toBeTruthy();
  });

  it("loads GridLab by exact ID", async () => {
    const fetchMock = vi.fn().mockResolvedValue({ ok: true, json: async () => ({
      id: "run-7", status: "COMPLETED", created_at: "2026-01-01", updated_at: "2026-01-02",
      phase: "DONE", progress: 100, identity: { dataset: "d", configuration: "c" },
      result: { schema_version: "evidence/v1", provenance: { computed: false }, engine: { bars: 4, final_equity: 10 }, epochs: [] },
    }) });
    vi.stubGlobal("fetch", fetchMock);
    render(<LegacyRunCompatibility family="gridlab" jobId="run-7" />);
    expect(await screen.findByText("evidence/v1")).toBeTruthy();
    expect(fetchMock).toHaveBeenCalledWith("/api/studio/legacy/gridlab-run?job_id=run-7");
    expect(screen.queryByRole("link", { name: "Open Classic Grid Lab" })).toBeNull();
  });

  it("loads an exact panel robustness job through the query lookup and shows its persisted identity", async () => {
    const fetchMock = vi.fn().mockResolvedValue({ ok: true, json: async () => ({
      id: "panel/id", status: "FAILED", created_at: "2026-01-01", updated_at: "2026-01-02",
      phase: "FAILED", progress: 0, error: "Synthetic stored panel failure",
      identity: { code: "panel-code", configuration: "panel-config", proposed_dataset: "panel-data", contract: "contract-id", request: "request-id", cache_key: "cache-id" },
      result: null,
    }) });
    vi.stubGlobal("fetch", fetchMock);
    render(<LegacyRunCompatibility family="panel" jobId="panel/id" />);
    expect(await screen.findByText("panel/id")).toBeTruthy();
    expect(screen.getByText("panel-data")).toBeTruthy();
    expect(screen.getByRole("note").textContent).toContain("Synthetic stored panel failure");
    expect(fetchMock).toHaveBeenCalledWith("/api/studio/legacy/panel-robustness-job?job_id=panel%2Fid");
  });

  it("loads an exact adaptive research job and renders only stored result fields", async () => {
    const fetchMock = vi.fn().mockResolvedValue({ ok: true, json: async () => ({
      id: "adaptive/id", status: "COMPLETED", created_at: "2026-01-01", updated_at: "2026-01-02",
      phase: "COMPLETED", progress: 100,
      identity: { code: "adaptive-code", configuration: "adaptive-config", dataset: "adaptive-data", venue_rules: "venue", fees: "fees", execution_model: "execution", schema: "schema", seed: "seed", job: "job-identity" },
      result: { net_return: 0.1, final_equity: 11, max_drawdown: 0.03, fees_paid: 1, completed_cycles: 2, gates: [], visualization: { price: [], overlays: [] }, inventory_basis: "stored basis", capital_note: "stored boundary" },
    }) });
    vi.stubGlobal("fetch", fetchMock);
    render(<LegacyRunCompatibility family="adaptive" jobId="adaptive/id" />);
    expect(await screen.findByText("adaptive/id")).toBeTruthy();
    expect(screen.getByText("adaptive-data")).toBeTruthy();
    expect(screen.getByText("Completed cycles", { exact: true }).parentElement?.textContent).toContain("2");
    expect(fetchMock).toHaveBeenCalledWith("/api/studio/legacy/research-job?job_id=adaptive%2Fid");
  });

  it("rejects a response whose persisted ID differs from the requested ID", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue({ ok: true, json: async () => ({ id: "other" }) }));
    render(<LegacyRunCompatibility family="gridlab" jobId="requested" />);
    await waitFor(() => expect(screen.getByRole("alert")).toBeTruthy());
    expect(screen.getByText("The backend returned a different record ID.")).toBeTruthy();
  });

  it("keeps rendering when an older persisted record lacks identity metadata", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue({ ok: true, json: async () => ({
      id: "old-job", status: "FAILED", created_at: "2020-01-01", updated_at: "2020-01-02",
      phase: "FAILED", progress: 0, error: "historical failure", result: null,
    }) }));
    render(<LegacyRunCompatibility family="gridlab" jobId="old-job" />);
    expect(await screen.findByText("old-job")).toBeTruthy();
    expect(screen.getAllByText("Unavailable in this persisted record")).toHaveLength(2);
    expect(screen.getByRole("note").textContent).toContain("historical failure");
  });

  it("keeps a partial historical result readable when nested evidence fields are absent", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue({ ok: true, json: async () => ({
      id: "old-gridlab-job", status: "COMPLETED", created_at: "2020-01-01", updated_at: "2020-01-02",
      phase: "DONE", progress: 100, result: { schema_version: "evidence/v0" },
    }) }));
    render(<LegacyRunCompatibility family="gridlab" jobId="old-gridlab-job" />);

    expect(await screen.findByText("old-gridlab-job")).toBeTruthy();
    expect(screen.getByText("evidence/v0")).toBeTruthy();
    expect(screen.getAllByText("Unavailable in this persisted record")).toHaveLength(6);
  });
});
