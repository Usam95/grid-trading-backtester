import type { components } from "../api/schema";

export type RunBacktestBody = components["schemas"]["RunBacktestBody"];
export type StudioBacktestRun = components["schemas"]["StudioBacktestRun"];
export type StudioBacktestResult = components["schemas"]["StudioBacktestResult"];
export type ResearchJob = components["schemas"]["ResearchJob"];
export type ResearchJobRequest = components["schemas"]["ResearchJobRequest"];
export type ResearchProject = components["schemas"]["ResearchProject"];
export type ResearchProjectCreateRequest =
  components["schemas"]["ResearchProjectCreateRequest"];
export type ResearchProjectUpdateRequest =
  components["schemas"]["ResearchProjectUpdateRequest"];
export type ResearchProjectReferences =
  components["schemas"]["ResearchProjectReferences"];
export type ExperimentsJob = components["schemas"]["ExperimentsJob"];
export type ExperimentsJobRequest = components["schemas"]["ExperimentsJobRequest"];
export type PanelRobustnessJobRequest = {
  base: RunBacktestBody["spec"];
  dataset_id: string;
  start: string;
  end: string;
  analysis_interval?: "1d";
};
export type PanelRobustnessJob = {
  id: string;
  status: "QUEUED" | "RUNNING" | "RESUMABLE" | "COMPLETED" | "CANCELLED" | "FAILED";
  created_at: string;
  updated_at: string;
  started_at?: string | null;
  completed_at?: string | null;
  elapsed_seconds: number;
  progress: number;
  phase: string;
  checkpoint?: string | null;
  worker_history: Array<Record<string, unknown>>;
  error?: string | null;
  request: PanelRobustnessJobRequest;
  identity: {
    code: string;
    configuration: string;
    contract: string;
    request: string;
    proposed_dataset: string;
    cache_key: string;
  };
  cache_hit: boolean;
  cached_from_job_id?: string | null;
  result?: EvidenceArtifact | null;
};
export type WalkForwardEvidenceBody = components["schemas"]["WalkForwardEvidenceBody"];
export type PanelRobustnessEvidenceBody = components["schemas"]["PanelRobustnessEvidenceBody"];
export type CandidateSelectionBody = components["schemas"]["CandidateSelectionBody"];
export type EvidenceArtifact = Record<string, unknown>;
export type CandidateSelectionArtifact = Record<string, unknown>;
export type StudioConfiguration = components["schemas"]["StudioConfiguration"];
export type GridLabDatasetSelectionRequest = components["schemas"]["GridLabDatasetSelectionRequest"];
export type GridLabDatasetSelectionResponse = components["schemas"]["GridLabDatasetSelectionResponse"];
export type GridLabArchiveSyncGuidance = components["schemas"]["GridLabArchiveSyncGuidance"];
export type GridLabRunRequest = components["schemas"]["GridLabRunRequest"];
export type GridLabRunJob = components["schemas"]["GridLabRunJob"];
export type GridLabRunConfigurationEvidence = components["schemas"]["GridLabRunConfigurationEvidence"];
export type GridLabRunEvidence = components["schemas"]["GridLabRunEvidence"];
export type GridLabBlockedPostureInterval =
  components["schemas"]["GridLabBlockedPostureInterval"];
export type GridLabTransitionPostureEvidence =
  components["schemas"]["GridLabTransitionPostureEvidence"];
export type GridLabEpochEvidence = components["schemas"]["GridLabEpochEvidence"];
export type GridLabIndicatorSnapshotEvidence = components["schemas"]["GridLabIndicatorSnapshotEvidence"];
export type GridLabIndicatorSnapshotSeries = components["schemas"]["GridLabIndicatorSnapshotSeries"];
export type GridLabIndicatorSnapshotChunk = components["schemas"]["GridLabIndicatorSnapshotChunk"];
export type GridLabRegimeEvent = components["schemas"]["GridLabRegimeEvent"];
export type GridLabRegimeEvidence = components["schemas"]["GridLabRegimeEvidence"];
export type GridSpec = components["schemas"]["GridSpec"];
export type RegimeSpec = components["schemas"]["RegimeSpec"];
export type RegimeIndicatorSpec = components["schemas"]["RegimeIndicatorSpec"];
export type RegimeGateSpec = components["schemas"]["RegimeGateSpec"];
export type RegimeActionPolicySpec = components["schemas"]["RegimeActionPolicySpec"];
export type RegimeConfigurationPresentation = components["schemas"]["RegimeConfigurationPresentation"];
export type BinanceDatasetRequest = components["schemas"]["BinanceDatasetRequest"];
export type BinanceDatasetPreview = components["schemas"]["BinanceDatasetPreview"];
export type DatasetManifest = components["schemas"]["DatasetManifest"];
export type ManifestedBacktestBody = components["schemas"]["ManifestedBacktestBody"];
export type ProductionArchiveBacktestBody =
  components["schemas"]["ProductionArchiveBacktestBody"];
export type BinanceEurResearchCatalog = components["schemas"]["BinanceEurResearchCatalog"];
export type FrozenProductionPanel = components["schemas"]["FrozenProductionPanel"];
export type ArchiveSyncJob = {
  id: string;
  status: "QUEUED" | "RUNNING" | "COMPLETED" | "FAILED";
  scope: "all" | "symbol";
  symbol?: string | null;
  created_at: string;
  updated_at: string;
  total_partitions: number;
  completed_partitions: number;
  failed_partitions: number;
  progress: number;
  phase: string;
  error?: string | null;
};
export type DatasetBrowserResponse = components["schemas"]["DatasetBrowserResponse"];
export type DatasetAnalysisRequest = components["schemas"]["DatasetAnalysisRequest"];
export type DatasetAnalysisResponse = components["schemas"]["DatasetAnalysisResponse"];
export type CanonicalAdaptiveRequest = components["schemas"]["CanonicalAdaptiveRequest"];
export type CanonicalAdaptivePresentation =
  components["schemas"]["CanonicalAdaptivePresentation"];
export type SafetyPosturePresentation =
  components["schemas"]["SafetyPosturePresentation"];
export type OperatorControlsPresentation =
  components["schemas"]["OperatorControlsPresentation"];

export interface ResearchPort {
  getConfiguration(): Promise<StudioConfiguration>;
  getEurCatalog(refresh?: boolean): Promise<BinanceEurResearchCatalog>;
  getProductionArchive(refresh?: boolean): Promise<FrozenProductionPanel>;
  synchronizeProductionArchive(): Promise<FrozenProductionPanel>;
  startArchiveSync?(symbol?: string): Promise<ArchiveSyncJob>;
  getArchiveSyncJobs?(): Promise<ArchiveSyncJob[]>;
  getDatasetBrowser(): Promise<DatasetBrowserResponse>;
  analyzeDataset(datasetId: string, request: DatasetAnalysisRequest): Promise<DatasetAnalysisResponse>;
  selectGridLabDataset?(request: GridLabDatasetSelectionRequest): Promise<GridLabDatasetSelectionResponse>;
  characterizeCanonicalAdaptive(
    request: CanonicalAdaptiveRequest,
  ): Promise<CanonicalAdaptivePresentation>;
  getSafetyPosture(): Promise<SafetyPosturePresentation>;
  getOperatorControls(): Promise<OperatorControlsPresentation>;
  executeBacktest(request: RunBacktestBody): Promise<StudioBacktestRun>;
  getBacktest(runId: string): Promise<StudioBacktestRun>;
  previewProductionDataset(request: BinanceDatasetRequest): Promise<BinanceDatasetPreview>;
  importProductionDataset(previewId: string): Promise<DatasetManifest>;
  executeManifestedBacktest(request: ManifestedBacktestBody): Promise<StudioBacktestRun>;
  executeProductionArchiveBacktest(
    request: ProductionArchiveBacktestBody,
  ): Promise<StudioBacktestRun>;
  createGridLabRunJob?(request: GridLabRunRequest): Promise<GridLabRunJob>;
  previewGridLabRunConfiguration?(request: GridLabRunRequest): Promise<GridLabRunConfigurationEvidence>;
  getGridLabRunJobs?(): Promise<GridLabRunJob[]>;
  getGridLabRunJob?(jobId: string): Promise<GridLabRunJob>;
  cancelGridLabRunJob?(jobId: string): Promise<GridLabRunJob>;
  createExperimentsJob?(request: ExperimentsJobRequest): Promise<ExperimentsJob>;
  getExperimentsJobs?(): Promise<ExperimentsJob[]>;
  getExperimentsJob?(jobId: string): Promise<ExperimentsJob>;
  cancelExperimentsJob?(jobId: string): Promise<ExperimentsJob>;
  createPanelRobustnessJob?(request: PanelRobustnessJobRequest): Promise<PanelRobustnessJob>;
  getPanelRobustnessJob?(jobId: string): Promise<PanelRobustnessJob>;
  cancelPanelRobustnessJob?(jobId: string): Promise<PanelRobustnessJob>;
  createResearchJob?(request: ResearchJobRequest): Promise<ResearchJob>;
  getResearchJobs?(): Promise<ResearchJob[]>;
  getResearchJob?(jobId: string): Promise<ResearchJob>;
  cancelResearchJob?(jobId: string): Promise<ResearchJob>;
  createResearchProject?(request: ResearchProjectCreateRequest): Promise<ResearchProject>;
  listResearchProjects?(): Promise<ResearchProject[]>;
  getResearchProject?(projectId: string): Promise<ResearchProject>;
  updateResearchProject?(projectId: string, request: ResearchProjectUpdateRequest): Promise<ResearchProject>;
  runWalkForwardEvidence(request: WalkForwardEvidenceBody): Promise<EvidenceArtifact>;
  runPanelRobustnessEvidence(request: PanelRobustnessEvidenceBody): Promise<EvidenceArtifact>;
  runCandidateSelection?(request: CandidateSelectionBody): Promise<CandidateSelectionArtifact>;
}
