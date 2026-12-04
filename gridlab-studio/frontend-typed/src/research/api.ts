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
  GridLabDatasetSelectionRequest,
  GridLabDatasetSelectionResponse,
  GridLabRunRequest,
  GridLabRunJob,
  GridLabRunConfigurationEvidence,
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
  ResearchProject,
  ResearchProjectCreateRequest,
  ResearchProjectUpdateRequest,
  WalkForwardEvidenceBody,
  PanelRobustnessEvidenceBody,
  EvidenceArtifact,
  CandidateSelectionBody,
  CandidateSelectionArtifact,
} from "./port";

async function jsonResponse<T>(
  request: Promise<Response>,
  requiredKeys?: readonly string[],
  context = "Research API",
): Promise<T> {
  const response = await request;
  if (!response.ok) {
    const body = (await response.json().catch(() => null)) as
      | { detail?: unknown }
      | null;
    throw new Error(
      formatApiErrorDetail(body?.detail)
        ?? `Research service returned ${response.status}`,
    );
  }
  const parsed: unknown = await response.json();
  if (requiredKeys) {
    assertResponseShape(parsed, requiredKeys, context);
  }
  return parsed as T;
}

function formatApiErrorDetail(detail: unknown): string | undefined {
  if (typeof detail === "string" && detail.trim()) return detail;
  if (Array.isArray(detail)) {
    const messages = detail
      .map((item) => {
        if (item === null || typeof item !== "object") return String(item);
        const record = item as Record<string, unknown>;
        const message = typeof record.msg === "string" ? record.msg : undefined;
        const location = Array.isArray(record.loc)
          ? record.loc.filter((part) => part !== "body").map(String).join(".")
          : "";
        if (!message) return undefined;
        return location ? `${location}: ${message}` : message;
      })
      .filter((message): message is string => Boolean(message));
    return messages.length > 0 ? messages.join("; ") : undefined;
  }
  if (detail !== null && typeof detail === "object") {
    const record = detail as Record<string, unknown>;
    if (typeof record.message === "string") return record.message;
    if (typeof record.msg === "string") return record.msg;
    try {
      return JSON.stringify(detail);
    } catch {
      return undefined;
    }
  }
  return undefined;
}

/**
 * FE-1: minimal runtime validation at the network boundary for high-stakes
 * payloads (job records driving polling/cancel logic, and evidence
 * artifacts driving research conclusions). This does not replace full
 * schema validation, but it turns a silent backend/frontend contract drift
 * into an immediate, diagnosable error instead of a malformed render or a
 * `undefined` read deep inside a component.
 */
function assertResponseShape(
  value: unknown,
  requiredKeys: readonly string[],
  context: string,
): asserts value is Record<string, unknown> {
  if (value === null || typeof value !== "object" || Array.isArray(value)) {
    throw new Error(`${context}: expected a JSON object in the response, got ${value === null ? "null" : typeof value}`);
  }
  const record = value as Record<string, unknown>;
  const missing = requiredKeys.filter((key) => !(key in record));
  if (missing.length > 0) {
    throw new Error(`${context}: response is missing required field(s): ${missing.join(", ")}`);
  }
}

const JOB_RECORD_KEYS = ["id", "status"] as const;
const PROJECT_RECORD_KEYS = ["id", "revision", "lifecycle_state"] as const;
const EVIDENCE_ARTIFACT_KEYS = ["provenance"] as const;
const CANDIDATE_SELECTION_KEYS = ["status", "schema"] as const;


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

  async createGridLabRunJob(request: GridLabRunRequest): Promise<GridLabRunJob> {
    return jsonResponse(fetch("/api/studio/gridlab/runs", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(request),
    }), JOB_RECORD_KEYS, "createGridLabRunJob");
  }

  async previewGridLabRunConfiguration(request: GridLabRunRequest): Promise<GridLabRunConfigurationEvidence> {
    return jsonResponse(fetch("/api/studio/gridlab/runs/preview", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(request),
    }));
  }

  async getGridLabRunJobs(): Promise<GridLabRunJob[]> {
    return jsonResponse(fetch("/api/studio/gridlab/runs"));
  }

  async getGridLabRunJob(jobId: string): Promise<GridLabRunJob> {
    const request = jobId.includes("/")
      ? fetch(`/api/studio/legacy/gridlab-run?${new URLSearchParams({ job_id: jobId })}`)
      : fetch(`/api/studio/gridlab/runs/${encodeURIComponent(jobId)}`);
    return jsonResponse(request, JOB_RECORD_KEYS, "getGridLabRunJob");
  }

  async cancelGridLabRunJob(jobId: string): Promise<GridLabRunJob> {
    return jsonResponse(fetch(`/api/studio/gridlab/runs/${encodeURIComponent(jobId)}/cancel`, { method: "POST" }), JOB_RECORD_KEYS, "cancelGridLabRunJob");
  }

  async createExperimentsJob(request: ExperimentsJobRequest): Promise<ExperimentsJob> {
    return jsonResponse(fetch("/api/studio/experiments/jobs", {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(request),
    }), JOB_RECORD_KEYS, "createExperimentsJob");
  }

  async getExperimentsJobs(): Promise<ExperimentsJob[]> {
    return jsonResponse(fetch("/api/studio/experiments/jobs"));
  }

  async getExperimentsJob(jobId: string): Promise<ExperimentsJob> {
    const request = jobId.includes("/")
      ? fetch(`/api/studio/legacy/experiments-job?${new URLSearchParams({ job_id: jobId })}`)
      : fetch(`/api/studio/experiments/jobs/${encodeURIComponent(jobId)}`);
    return jsonResponse(request, JOB_RECORD_KEYS, "getExperimentsJob");
  }

  async cancelExperimentsJob(jobId: string): Promise<ExperimentsJob> {
    return jsonResponse(fetch(`/api/studio/experiments/jobs/${encodeURIComponent(jobId)}/cancel`, { method: "POST" }), JOB_RECORD_KEYS, "cancelExperimentsJob");
  }

  async createPanelRobustnessJob(request: PanelRobustnessJobRequest): Promise<PanelRobustnessJob> {
    return jsonResponse(fetch("/api/studio/panel-robustness/jobs", {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(request),
    }), JOB_RECORD_KEYS, "createPanelRobustnessJob");
  }

  async getPanelRobustnessJob(jobId: string): Promise<PanelRobustnessJob> {
    const request = jobId.includes("/")
      ? fetch(`/api/studio/legacy/panel-robustness-job?${new URLSearchParams({ job_id: jobId })}`)
      : fetch(`/api/studio/panel-robustness/jobs/${encodeURIComponent(jobId)}`);
    return jsonResponse(request, JOB_RECORD_KEYS, "getPanelRobustnessJob");
  }

  async cancelPanelRobustnessJob(jobId: string): Promise<PanelRobustnessJob> {
    return jsonResponse(fetch(`/api/studio/panel-robustness/jobs/${encodeURIComponent(jobId)}/cancel`, { method: "POST" }), JOB_RECORD_KEYS, "cancelPanelRobustnessJob");
  }

  async createResearchJob(request: ResearchJobRequest): Promise<ResearchJob> {
    return jsonResponse(fetch("/api/studio/research/jobs", {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(request),
    }), JOB_RECORD_KEYS, "createResearchJob");
  }

  async getResearchJobs(): Promise<ResearchJob[]> {
    return jsonResponse(fetch("/api/studio/research/jobs"));
  }

  async getResearchJob(jobId: string): Promise<ResearchJob> {
    return jsonResponse(fetch(`/api/studio/research/jobs/${encodeURIComponent(jobId)}`), JOB_RECORD_KEYS, "getResearchJob");
  }

  async cancelResearchJob(jobId: string): Promise<ResearchJob> {
    return jsonResponse(fetch(`/api/studio/research/jobs/${encodeURIComponent(jobId)}/cancel`, { method: "POST" }), JOB_RECORD_KEYS, "cancelResearchJob");
  }

  async createResearchProject(request: ResearchProjectCreateRequest): Promise<ResearchProject> {
    return jsonResponse(fetch("/api/studio/research/projects", {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(request),
    }), PROJECT_RECORD_KEYS, "createResearchProject");
  }

  async listResearchProjects(): Promise<ResearchProject[]> {
    return jsonResponse(fetch("/api/studio/research/projects"));
  }

  async getResearchProject(projectId: string): Promise<ResearchProject> {
    return jsonResponse(fetch(`/api/studio/research/projects/${encodeURIComponent(projectId)}`), PROJECT_RECORD_KEYS, "getResearchProject");
  }

  async updateResearchProject(projectId: string, request: ResearchProjectUpdateRequest): Promise<ResearchProject> {
    return jsonResponse(fetch(`/api/studio/research/projects/${encodeURIComponent(projectId)}`, {
      method: "PATCH", headers: { "Content-Type": "application/json" }, body: JSON.stringify(request),
    }), PROJECT_RECORD_KEYS, "updateResearchProject");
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

  async selectGridLabDataset(
    request: GridLabDatasetSelectionRequest,
  ): Promise<GridLabDatasetSelectionResponse> {
    return jsonResponse(fetch("/api/studio/gridlab/datasets/selection", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(request),
    }));
  }

  async runWalkForwardEvidence(request: WalkForwardEvidenceBody): Promise<EvidenceArtifact> {
    return jsonResponse(fetch("/api/research/walk-forward-evidence", {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(request),
    }), EVIDENCE_ARTIFACT_KEYS, "runWalkForwardEvidence");
  }

  async runPanelRobustnessEvidence(request: PanelRobustnessEvidenceBody): Promise<EvidenceArtifact> {
    return jsonResponse(fetch("/api/research/panel-robustness-evidence", {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(request),
    }), EVIDENCE_ARTIFACT_KEYS, "runPanelRobustnessEvidence");
  }

  async runCandidateSelection(request: CandidateSelectionBody): Promise<CandidateSelectionArtifact> {
    return jsonResponse(fetch("/api/research/candidate-selection", {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(request),
    }), CANDIDATE_SELECTION_KEYS, "runCandidateSelection");
  }
}
