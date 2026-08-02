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
  ExperimentsJob,
  ExperimentsJobRequest,
  PanelRobustnessJob,
  PanelRobustnessJobRequest,
  ManifestedBacktestBody,
  ProductionArchiveBacktestBody,
  OperatorControlsPresentation,
  ResearchPort,
  ArchiveSyncJob,
  RunBacktestBody,
  SafetyPosturePresentation,
  StudioBacktestRun,
  StudioConfiguration,
  ResearchJob,
  ResearchJobRequest,
  WalkForwardEvidenceBody,
  PanelRobustnessEvidenceBody,
  EvidenceArtifact,
  CandidateSelectionBody,
  CandidateSelectionArtifact,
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

  async createExperimentsJob(request: ExperimentsJobRequest): Promise<ExperimentsJob> {
    return jsonResponse(fetch("/api/studio/experiments/jobs", {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(request),
    }));
  }

  async getExperimentsJobs(): Promise<ExperimentsJob[]> {
    return jsonResponse(fetch("/api/studio/experiments/jobs"));
  }

  async getExperimentsJob(jobId: string): Promise<ExperimentsJob> {
    return jsonResponse(fetch(`/api/studio/experiments/jobs/${encodeURIComponent(jobId)}`));
  }

  async cancelExperimentsJob(jobId: string): Promise<ExperimentsJob> {
    return jsonResponse(fetch(`/api/studio/experiments/jobs/${encodeURIComponent(jobId)}/cancel`, { method: "POST" }));
  }

  async createPanelRobustnessJob(request: PanelRobustnessJobRequest): Promise<PanelRobustnessJob> {
    return jsonResponse(fetch("/api/studio/panel-robustness/jobs", {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(request),
    }));
  }

  async getPanelRobustnessJob(jobId: string): Promise<PanelRobustnessJob> {
    return jsonResponse(fetch(`/api/studio/panel-robustness/jobs/${encodeURIComponent(jobId)}`));
  }

  async cancelPanelRobustnessJob(jobId: string): Promise<PanelRobustnessJob> {
    return jsonResponse(fetch(`/api/studio/panel-robustness/jobs/${encodeURIComponent(jobId)}/cancel`, { method: "POST" }));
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

  async startArchiveSync(symbol?: string): Promise<ArchiveSyncJob> {
    const query = symbol ? `?symbol=${encodeURIComponent(symbol)}` : "";
    return jsonResponse(fetch(`/api/studio/archives/binance/eur/synchronize/jobs${query}`, { method: "POST" }));
  }

  async getArchiveSyncJobs(): Promise<ArchiveSyncJob[]> {
    return jsonResponse(fetch("/api/studio/archives/binance/eur/synchronize/jobs"));
  }

  async getDatasetBrowser(): Promise<DatasetBrowserResponse> {
    return jsonResponse(fetch("/api/studio/datasets"));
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

  async runCandidateSelection(request: CandidateSelectionBody): Promise<CandidateSelectionArtifact> {
    return jsonResponse(fetch("/api/research/candidate-selection", {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(request),
    }));
  }
}
