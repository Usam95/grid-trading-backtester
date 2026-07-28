import type {
  BinanceEurResearchCatalog,
  BinanceDatasetPreview,
  BinanceDatasetRequest,
  CanonicalAdaptivePresentation,
  CanonicalAdaptiveRequest,
  DatasetManifest,
  FrozenProductionPanel,
  DatasetBrowserResponse,
  DatasetAnalysisRequest,
  DatasetAnalysisResponse,
  ManifestedBacktestBody,
  ProductionArchiveBacktestBody,
  OperatorControlsPresentation,
  ResearchPort,
  RunBacktestBody,
  SafetyPosturePresentation,
  StudioBacktestRun,
  StudioConfiguration,
  ResearchJob,
  ResearchJobRequest,
  WalkForwardEvidenceBody,
  PanelRobustnessEvidenceBody,
  EvidenceArtifact,
} from "./port";

async function jsonResponse<T>(request: Promise<Response>): Promise<T> {
  const response = await request;
  if (!response.ok) {
    const body = (await response.json().catch(() => null)) as
      | { detail?: string }
      | null;
    throw new Error(body?.detail ?? `Research service returned ${response.status}`);
  }
  return (await response.json()) as T;
}

export class FastApiResearchClient implements ResearchPort {
  async getConfiguration(): Promise<StudioConfiguration> {
    return jsonResponse(fetch("/api/studio/configuration"));
  }

  async getEurCatalog(refresh = false): Promise<BinanceEurResearchCatalog> {
    return jsonResponse(
      fetch(`/api/studio/catalogs/binance/eur?refresh=${refresh ? "true" : "false"}`),
    );
  }

  async getProductionArchive(refresh = false): Promise<FrozenProductionPanel> {
    return jsonResponse<FrozenProductionPanel>(
      fetch(`/api/studio/archives/binance/eur?refresh=${refresh ? "true" : "false"}`),
    );
  }

  async synchronizeProductionArchive(): Promise<FrozenProductionPanel> {
    return jsonResponse<FrozenProductionPanel>(fetch("/api/studio/archives/binance/eur/synchronize", {
      method: "POST",
    }));
  }

  async characterizeCanonicalAdaptive(
    request: CanonicalAdaptiveRequest,
  ): Promise<CanonicalAdaptivePresentation> {
    return jsonResponse(
      fetch("/api/studio/canonical-adaptive", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(request),
      }),
    );
  }

  async getSafetyPosture(): Promise<SafetyPosturePresentation> {
    return jsonResponse(fetch("/api/studio/safety-posture"));
  }

  async getOperatorControls(): Promise<OperatorControlsPresentation> {
    return jsonResponse(fetch("/api/studio/operator-controls"));
  }

  async executeBacktest(request: RunBacktestBody): Promise<StudioBacktestRun> {
    return jsonResponse(
      fetch("/api/studio/backtests", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(request),
      }),
    );
  }

  async getBacktest(runId: string): Promise<StudioBacktestRun> {
    return jsonResponse(fetch(`/api/studio/backtests/${encodeURIComponent(runId)}`));
  }

  async previewProductionDataset(
    request: BinanceDatasetRequest,
  ): Promise<BinanceDatasetPreview> {
    return jsonResponse(fetch("/api/studio/datasets/binance/preview", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(request),
    }));
  }

  async importProductionDataset(previewId: string): Promise<DatasetManifest> {
    return jsonResponse(fetch("/api/studio/datasets/binance/import", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ preview_id: previewId }),
    }));
  }

  async executeManifestedBacktest(
    request: ManifestedBacktestBody,
  ): Promise<StudioBacktestRun> {
    return jsonResponse(fetch("/api/studio/backtests/manifested", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(request),
    }));
  }

  async executeProductionArchiveBacktest(
    request: ProductionArchiveBacktestBody,
  ): Promise<StudioBacktestRun> {
    return jsonResponse(fetch("/api/studio/backtests/production-archive", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(request),
    }));
  }

  async createResearchJob(request: ResearchJobRequest): Promise<ResearchJob> {
    return jsonResponse(fetch("/api/studio/research/jobs", {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(request),
    }));
  }

  async getResearchJobs(): Promise<ResearchJob[]> {
    return jsonResponse(fetch("/api/studio/research/jobs"));
  }

  async getResearchJob(jobId: string): Promise<ResearchJob> {
    return jsonResponse(fetch(`/api/studio/research/jobs/${encodeURIComponent(jobId)}`));
  }

  async cancelResearchJob(jobId: string): Promise<ResearchJob> {
    return jsonResponse(fetch(`/api/studio/research/jobs/${encodeURIComponent(jobId)}/cancel`, { method: "POST" }));
  }

  async getDatasetBrowser(): Promise<DatasetBrowserResponse> {
    try {
      return await jsonResponse(fetch("/api/studio/datasets"));
    } catch (reason) {
      // Keep the Data page usable while a previously started Studio process is
      // being replaced. Older processes expose the frozen archive endpoint but
      // not the newer browser projection.
      if (!(reason instanceof Error) || !reason.message.includes("404")) throw reason;
      const archive = await this.getProductionArchive();
      const datasets: DatasetBrowserResponse["datasets"] = archive.datasets
        .filter((dataset) => dataset.verified_ranges.length > 0)
        .map((dataset) => ({
          archive_id: archive.archive_id,
          blocking_reasons: archive.blocking_reasons,
          coverage: dataset.coverage,
          dataset_id: dataset.dataset_id,
          freshness: archive.retrieved_at,
          interval: archive.interval,
          partition_count: dataset.partitions.length,
          quality_findings: dataset.partitions.flatMap((partition) => [
            ...partition.gap_findings,
            ...partition.correction_findings,
          ]),
          quote_asset: dataset.quote_asset,
          readiness: archive.status === "ready" ? "ready" : "blocked",
          symbol: dataset.symbol,
          total_rows: dataset.total_rows,
          verified_ranges: dataset.verified_ranges.map((range) => ({
            end: range.end,
            identity: `legacy:${dataset.dataset_id}:${range.start}:${range.end}`,
            start: range.start,
          })),
        }));
      return {
        archive_id: archive.archive_id,
        blocking_reasons: archive.blocking_reasons,
        datasets,
        retrieved_at: archive.retrieved_at,
        status: archive.status,
        symbols: datasets.map((dataset) => dataset.symbol),
      };
    }
  }

  async analyzeDataset(datasetId: string, request: DatasetAnalysisRequest): Promise<DatasetAnalysisResponse> {
    return jsonResponse(fetch(`/api/studio/datasets/${encodeURIComponent(datasetId)}/analysis`, {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(request),
    }));
  }

  async runWalkForwardEvidence(request: WalkForwardEvidenceBody): Promise<EvidenceArtifact> {
    return jsonResponse(fetch("/api/research/walk-forward-evidence", {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(request),
    }));
  }

  async runPanelRobustnessEvidence(request: PanelRobustnessEvidenceBody): Promise<EvidenceArtifact> {
    return jsonResponse(fetch("/api/research/panel-robustness-evidence", {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(request),
    }));
  }
}
