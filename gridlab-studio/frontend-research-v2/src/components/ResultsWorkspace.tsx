import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import type {
  ResearchCandidateEvidence,
  ResearchCandidateComparison,
  ResearchCandidateComparisonRequest,
  ResearchProject,
  ResearchResultCatalogueItem,
  ResearchResultProvenance,
  ResearchResultSectionResponse,
  ResearchResultsCatalogue,
  ResearchResultsPort,
  ResearchSelectedResult,
  Ticket16CandidateEvidenceJob,
  QualificationTrack,
} from "../research/port";
import { ProjectError } from "../research/port";
import { searchResultEvidenceDownloadPath } from "../research/client";
import {
  backendStatusValue,
  evidencePassOutcome,
  evidenceValue as textValue,
} from "../research/evidenceDisplay";
import { isTicket16CandidateEvidenceJobActive } from "../research/jobLifecycle";
import { AuditRecordLink, EvidenceAuditRecords as ProjectedEvidenceAuditRecords } from "./CandidateEvidenceAudit";
import {
  AttributionEvidence,
  CandidateCalendarReadinessEvidence,
  PanelBreadthEvidence,
  RegimeAdaptationEvidence,
  RobustnessAuditEvidence,
  WalkForwardEvidence,
  WalkForwardMethodologyEvidence,
} from "./CandidateEvidenceSections";
import {
  DEFAULT_RESULTS_QUERY,
  filterAndSortResults,
  type ResultsQuery,
} from "../research/results";
import {
  projectHref,
  searchResultHref,
  type ResultSectionKey,
  type ResultSelectionRoute,
} from "../routing";
import { explainReason, exactBarsMatchRange } from "../research/gridTradeModel";
import { GridTradeEvidence, type GridTradeExpansion } from "./GridTradeExplorer";

type LoadState = "loading" | "ready" | "error";
type CatalogueLoadMode = "initial" | "manual" | "poll";
type CatalogueLoadOutcome = "loaded" | "failed" | "stale";

type CatalogueFlight = {
  projectId: string;
  generation: number;
  promise: Promise<CatalogueLoadOutcome>;
};

const RESULTS_POLL_INTERVAL_MS = 4_000;
const RESULTS_POLL_MAX_DELAY_MS = 30_000;

function hasActiveResultsJobs(
  catalogue: ResearchResultsCatalogue | undefined,
  projectId: string,
): boolean {
  return catalogue?.project_id === projectId
    && (catalogue.items ?? []).some((item) => item.lifecycle === "running");
}

function isDocumentHidden(): boolean {
  return document.visibilityState === "hidden";
}

const JOB_LABELS: Record<ResearchResultCatalogueItem["job_type"], string> = {
  selected_configuration_run: "Selected configuration run",
  parameter_search_family: "Parameter search family",
  benchmark: "Benchmark",
};

const LIFECYCLE_LABELS: Record<ResearchResultCatalogueItem["lifecycle"], string> = {
  running: "Running",
  completed: "Completed",
  failed: "Failed",
  cancelled: "Cancelled",
  interrupted: "Interrupted",
  partial: "Partial",
  stale: "Stale",
};

function dateTime(value: string | null | undefined): string {
  if (!value) return "Unavailable";
  const parsed = new Date(value);
  return Number.isNaN(parsed.getTime())
    ? value
    : new Intl.DateTimeFormat(undefined, { dateStyle: "medium", timeStyle: "short" }).format(parsed);
}

function recordValue(value: unknown): Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value)
    ? value as Record<string, unknown>
    : {};
}

function errorMessage(reason: unknown, fallback: string): string {
  return reason instanceof Error && reason.message ? reason.message : fallback;
}

function selectionMetricLabel(identity: string | null | undefined): string {
  if (identity === "median_quarterly_return/v1") {
    return "Median quarterly return (development)";
  }
  return identity ?? "Not recorded for this Search family";
}

export function ResultsWorkspace({
  port,
  project,
  selection,
  section,
  auditRecordKey,
  onResultsAvailable,
}: {
  port: ResearchResultsPort;
  project: ResearchProject;
  selection?: ResultSelectionRoute;
  section?: ResultSectionKey;
  auditRecordKey?: string;
  onResultsAvailable?: (projectId: string) => void;
}) {
  const [catalogue, setCatalogue] = useState<ResearchResultsCatalogue>();
  const [selected, setSelected] = useState<ResearchSelectedResult>();
  const [state, setState] = useState<LoadState>("loading");
  const [error, setError] = useState<string>();
  const [query, setQuery] = useState<ResultsQuery>(DEFAULT_RESULTS_QUERY);
  const [loadedSection, setLoadedSection] = useState<ResearchResultSectionResponse>();
  const [sectionLoading, setSectionLoading] = useState(false);
  const [sectionError, setSectionError] = useState<string>();
  const [evidence, setEvidence] = useState<ResearchCandidateEvidence>();
  const [evidenceError, setEvidenceError] = useState<string>();
  const [evidenceErrorIdentity, setEvidenceErrorIdentity] = useState<string>();
  const [evidenceRefreshing, setEvidenceRefreshing] = useState(false);
  const [evidenceBusy, setEvidenceBusy] = useState(false);
  const [evidenceReload, setEvidenceReload] = useState(0);
  const [qualificationTrack, setQualificationTrack] = useState<QualificationTrack>("symbol_specific");
  const [ticket16Job, setTicket16Job] = useState<Ticket16CandidateEvidenceJob>();
  const [ticket16Error, setTicket16Error] = useState<string>();
  const [ticket16Busy, setTicket16Busy] = useState(false);
  const [ticket16Loading, setTicket16Loading] = useState(false);
  const [ticket16BlockActions, setTicket16BlockActions] = useState(false);
  const [ticket16Reload, setTicket16Reload] = useState(0);
  const ticket16RequestGeneration = useRef(0);
  const ticket16LoadGeneration = useRef(0);
  const evidenceRequestGeneration = useRef(0);
  const requestGeneration = useRef(0);
  const projectIdRef = useRef(project.id);
  const catalogueRef = useRef<ResearchResultsCatalogue | undefined>(undefined);
  const catalogueFlightRef = useRef<CatalogueFlight | undefined>(undefined);
  const queuedCatalogueLoadRef = useRef(false);
  const loadCatalogueRef = useRef<
    ((mode?: CatalogueLoadMode) => Promise<CatalogueLoadOutcome>) | undefined
  >(undefined);
  const [catalogueRefreshError, setCatalogueRefreshError] = useState<string>();
  const sectionCache = useRef(new Map<string, ResearchResultSectionResponse>());
  // The selected result is compact metadata. Heavy partitions are requested
  // only for the active section and remain cached by immutable result identity.
  // Every key is scoped by Research project so repeated job/result identifiers
  // in another project can never reuse this browser memory.
  const selectionKey = selection
    ? selection.kind === "search_candidate"
      ? `search:${project.id}:${selection.jobId}:${selection.ordinal}:${selection.resultId}`
      : `benchmark:${project.id}:${selection.jobId}:${selection.artifactId}`
    : undefined;

  useEffect(() => {
    projectIdRef.current = project.id;
    requestGeneration.current += 1;
  }, [project.id]);

  useEffect(() => {
    catalogueRef.current = catalogue;
  }, [catalogue]);

  useEffect(() => {
    sectionCache.current.clear();
  }, [project.id]);

  const loadCatalogue = useCallback((mode: CatalogueLoadMode = "initial") => {
    const requestedProjectId = projectIdRef.current;
    const hasCurrentCatalogue = catalogueRef.current?.project_id === requestedProjectId;
    const existing = catalogueFlightRef.current;
    if (existing) {
      if (
        existing.projectId === requestedProjectId
        && existing.generation === requestGeneration.current
      ) {
        if (mode === "manual") setCatalogueRefreshError(undefined);
        return existing.promise;
      }
      queuedCatalogueLoadRef.current = true;
      if (!hasCurrentCatalogue) {
        setState("loading");
        setError(undefined);
      }
      return existing.promise;
    }

    const generation = ++requestGeneration.current;
    if (mode !== "poll") setCatalogueRefreshError(undefined);
    if (!hasCurrentCatalogue) {
      setState("loading");
      setError(undefined);
    }

    const request = async (): Promise<CatalogueLoadOutcome> => {
      try {
        const value = await port.loadResultsCatalogue(requestedProjectId);
        if (
          generation !== requestGeneration.current
          || projectIdRef.current !== requestedProjectId
        ) return "stale";
        if (value.project_id !== requestedProjectId) {
          throw new Error("The Results catalogue belongs to a different project.");
        }
        catalogueRef.current = value;
        setCatalogue(value);
        setSelected(undefined);
        setCatalogueRefreshError(undefined);
        if (value.items?.length) onResultsAvailable?.(requestedProjectId);
        setState("ready");
        return "loaded";
      } catch (reason) {
        if (
          generation !== requestGeneration.current
          || projectIdRef.current !== requestedProjectId
        ) return "stale";
        const message = errorMessage(reason, "Unable to load this project's Results catalogue.");
        if (hasCurrentCatalogue) {
          setCatalogueRefreshError(
            mode === "poll"
              ? `${message} Showing the last loaded Results; automatic refresh will retry after a delay.`
              : `${message} Showing the last loaded Results catalogue.`,
          );
          setState("ready");
        } else {
          setError(message);
          setState("error");
        }
        return "failed";
      }
    };

    let trackedPromise: Promise<CatalogueLoadOutcome>;
    trackedPromise = request().finally(() => {
      if (catalogueFlightRef.current?.promise === trackedPromise) {
        catalogueFlightRef.current = undefined;
      }
      if (queuedCatalogueLoadRef.current) {
        queuedCatalogueLoadRef.current = false;
        void Promise.resolve().then(() => loadCatalogueRef.current?.("initial"));
      }
    });
    catalogueFlightRef.current = { projectId: requestedProjectId, generation, promise: trackedPromise };
    return trackedPromise;
  }, [onResultsAvailable, port]);

  useEffect(() => {
    loadCatalogueRef.current = loadCatalogue;
  }, [loadCatalogue]);

  const catalogueHasActiveJobs = hasActiveResultsJobs(catalogue, project.id);

  useEffect(() => {
    if (selection || !catalogueHasActiveJobs) return;

    let stopped = false;
    let timer: number | undefined;
    let pollInFlight = false;
    let delay = RESULTS_POLL_INTERVAL_MS;

    const clearTimer = () => {
      if (timer !== undefined) {
        window.clearTimeout(timer);
        timer = undefined;
      }
    };
    const schedule = (wait: number) => {
      clearTimer();
      if (stopped || isDocumentHidden()) return;
      timer = window.setTimeout(() => {
        timer = undefined;
        void poll();
      }, wait);
    };
    const poll = async () => {
      if (stopped || isDocumentHidden() || pollInFlight) return;
      pollInFlight = true;
      let outcome: CatalogueLoadOutcome = "failed";
      try {
        outcome = await loadCatalogue("poll");
      } finally {
        pollInFlight = false;
        if (stopped || isDocumentHidden()) return;
        delay = outcome === "failed"
          ? Math.min(delay * 2, RESULTS_POLL_MAX_DELAY_MS)
          : RESULTS_POLL_INTERVAL_MS;
        schedule(delay);
      }
    };
    const handleVisibilityChange = () => {
      if (isDocumentHidden()) clearTimer();
      else if (!pollInFlight) schedule(0);
    };

    document.addEventListener("visibilitychange", handleVisibilityChange);
    schedule(delay);
    return () => {
      stopped = true;
      clearTimer();
      document.removeEventListener("visibilitychange", handleVisibilityChange);
    };
  }, [catalogueHasActiveJobs, loadCatalogue, project.id, selectionKey]);

  const loadExactResult = useCallback(async () => {
    if (!selection) return;
    const generation = ++requestGeneration.current;
    setState("loading");
    setError(undefined);
    setCatalogue(undefined);
    catalogueRef.current = undefined;
    try {
      const value = selection.kind === "search_candidate"
        ? await port.getSelectedSearchResult(
            project.id,
            selection.jobId,
            selection.ordinal,
            selection.resultId,
          )
        : await port.getBenchmarkResult(
            project.id,
            selection.jobId,
            selection.artifactId,
          );
      if (
        value.project_id !== project.id ||
        value.job_id !== selection.jobId ||
        (selection.kind === "search_candidate" && value.result_id !== selection.resultId)
      ) {
        throw new Error("The backend returned a different immutable result than the one requested.");
      }
      if (generation !== requestGeneration.current) return;
      setSelected(value);
      onResultsAvailable?.(project.id);
      setState("ready");
    } catch (reason) {
      if (generation !== requestGeneration.current) return;
      setSelected(undefined);
      setError(errorMessage(reason, "The exact result is unavailable."));
      setState("error");
    }
  }, [
    port,
    project.id,
    selectionKey,
    selection?.kind,
    selection?.jobId,
    selection?.kind === "search_candidate" ? selection.ordinal : undefined,
    selection?.kind === "search_candidate" ? selection.resultId : undefined,
    selection?.kind === "benchmark" ? selection.artifactId : undefined,
    onResultsAvailable,
  ]);

  useEffect(() => {
    if (selection) void loadExactResult();
    else void loadCatalogue("initial");
  }, [project.id, selectionKey, loadExactResult, loadCatalogue]);

  const activeSection = section ?? "overview";
  const [expansion, setExpansion] = useState<GridTradeExpansion>({ status: "idle" });
  const expansionGeneration = useRef(0);
  useEffect(() => {
    expansionGeneration.current += 1;
    setExpansion({ status: "idle" });
  }, [selectionKey, activeSection, project.id]);

  const onExpandRange = useCallback(
    async (range: { start: number; end: number }) => {
      if (!selection || selection.kind !== "search_candidate") return;
      const gridLoaded = loadedSection?.section === "grid_and_trades" ? loadedSection : undefined;
      if (!gridLoaded || gridLoaded.payload.status !== "computed") return;
      const generation = ++expansionGeneration.current;
      const expected = {
        project: project.id,
        job: selection.jobId,
        ordinal: selection.ordinal,
        resultId: selection.resultId,
        artifact: gridLoaded.artifact_id,
        dataset: gridLoaded.payload.identity.dataset_identity,
        range: gridLoaded.payload.identity.range_identity,
        execution: gridLoaded.payload.identity.execution_identity,
        trace: gridLoaded.payload.identity.source_trace_identity,
        manifest: gridLoaded.payload.exact_source?.status === "computed"
          ? gridLoaded.payload.exact_source.manifest_identity
          : null,
      };
      setExpansion({ status: "loading", start: range.start, end: range.end });
      try {
        const response = await port.getSearchResultBars(
          project.id,
          selection.jobId,
          selection.ordinal,
          selection.resultId,
          range.start,
          range.end,
        );
        if (generation !== expansionGeneration.current) return;
        const identityMatches =
          response.section === "grid_and_trades" &&
          response.project_id === expected.project &&
          response.job_id === expected.job &&
          response.candidate_ordinal === expected.ordinal &&
          response.result_id === expected.resultId &&
          (response.status === "unavailable" || (
            response.artifact_id === expected.artifact &&
            response.dataset_identity === expected.dataset &&
            response.range_identity === expected.range &&
            response.execution_identity === expected.execution &&
            response.source_trace_identity === expected.trace &&
            (response.manifest_identity ?? null) === (expected.manifest ?? null)
          ));
        if (!identityMatches) {
          throw new Error("The backend returned exact bars for a different immutable result. They were not displayed.");
        }
        if (response.status === "unavailable") {
          setExpansion({ status: "unavailable", message: explainReason(response.reason_code, response.detail) });
          return;
        }
        const bars = response.bars;
        const end = response.end_bar_index;
        if (!exactBarsMatchRange(bars, range.start, end)) {
          throw new Error("The backend returned an incomplete exact bar range. It was not displayed.");
        }
        setExpansion({ status: "ready", start: range.start, end, bars });
      } catch (reason) {
        if (generation !== expansionGeneration.current) return;
        setExpansion({
          status: "error",
          start: range.start,
          end: range.end,
          message: errorMessage(reason, "The exact source bars are unavailable."),
        });
      }
    },
    [loadedSection, port, project.id, selection],
  );

  const onCollapseExpansion = useCallback(() => {
    expansionGeneration.current += 1;
    setExpansion({ status: "idle" });
  }, []);
  useEffect(() => {
    if (
      !selected ||
      !selection ||
      selection.kind !== "search_candidate" ||
      activeSection === "overview" ||
      activeSection === "compare"
    ) {
      setLoadedSection(undefined);
      setSectionLoading(false);
      setSectionError(undefined);
      return;
    }
    const state = selected.section_states.find((item) => item.key === activeSection);
    if (!state || state.status === "unavailable") {
      setLoadedSection(undefined);
      setSectionLoading(false);
      setSectionError(undefined);
      return;
    }
    const cacheKey = `${selectionKey}:${activeSection}`;
    const cached = sectionCache.current.get(cacheKey);
    if (cached) {
      setLoadedSection(cached);
      setSectionLoading(false);
      setSectionError(undefined);
      return;
    }
    let cancelled = false;
    setLoadedSection(undefined);
    setSectionLoading(true);
    setSectionError(undefined);
    const expected = {
      project: project.id,
      job: selection.jobId,
      ordinal: selection.ordinal,
      resultId: selection.resultId,
      section: activeSection,
    };
    void port.getSearchResultSection(
      project.id,
      selection.jobId,
      selection.ordinal,
      selection.resultId,
      activeSection,
    ).then((value) => {
      if (cancelled) return;
      const identityMatches =
        value.project_id === expected.project &&
        value.job_id === expected.job &&
        value.candidate_ordinal === expected.ordinal &&
        value.result_id === expected.resultId &&
        value.section === expected.section;
      if (!identityMatches) {
        setSectionError("The backend returned a section for a different immutable result. It was not displayed.");
        setSectionLoading(false);
        return;
      }
      sectionCache.current.set(cacheKey, value);
      setLoadedSection(value);
      setSectionLoading(false);
    }).catch((reason: unknown) => {
      if (cancelled) return;
      setSectionError(errorMessage(reason, "The requested result section is unavailable."));
      setSectionLoading(false);
    });
    return () => { cancelled = true; };
  }, [activeSection, port, project.id, selected, selection, selectionKey]);

  const searchSelection = selection?.kind === "search_candidate" ? selection : undefined;
  const evidenceIdentityKey = searchSelection
    ? JSON.stringify([project.id, searchSelection.jobId, searchSelection.ordinal, searchSelection.resultId, qualificationTrack])
    : undefined;
  const displayedEvidenceError = evidenceErrorIdentity === evidenceIdentityKey ? evidenceError : undefined;
  const ticket16JobMatchesSelection = useCallback((value: Ticket16CandidateEvidenceJob | undefined) => Boolean(
    value && searchSelection &&
    value.request.project_id === project.id &&
    value.request.search_job_id === searchSelection.jobId &&
    value.request.candidate_ordinal === searchSelection.ordinal &&
    value.request.result_id === searchSelection.resultId &&
    value.identity.project_id === project.id &&
    value.identity.search_job_id === searchSelection.jobId &&
    value.identity.candidate_ordinal === searchSelection.ordinal &&
    value.identity.result_id === searchSelection.resultId,
  ), [project.id, searchSelection?.jobId, searchSelection?.ordinal, searchSelection?.resultId]);
  const evidenceMatchesSelection = useCallback((value: ResearchCandidateEvidence | undefined) => Boolean(
    value && searchSelection &&
    value.project_id === project.id &&
    value.job_id === searchSelection.jobId &&
    value.candidate_ordinal === searchSelection.ordinal &&
    value.result_id === searchSelection.resultId &&
    value.robustness.qualification_track === qualificationTrack,
  ), [project.id, qualificationTrack, searchSelection?.jobId, searchSelection?.ordinal, searchSelection?.resultId]);
  const displayedTicket16Job = ticket16JobMatchesSelection(ticket16Job) ? ticket16Job : undefined;
  const EVIDENCE_SECTIONS = ["regimes_and_adaptation", "robustness", "evidence_and_audit", "compare"];
  const needsEvidence = Boolean(searchSelection && selected && EVIDENCE_SECTIONS.includes(activeSection));
  const displayedEvidence = evidenceMatchesSelection(evidence) ? evidence : undefined;
  useEffect(() => {
    const generation = ++evidenceRequestGeneration.current;
    if (!needsEvidence || !searchSelection) {
      setEvidence(undefined);
      setEvidenceError(undefined);
      setEvidenceErrorIdentity(undefined);
      setEvidenceRefreshing(false);
      setEvidenceBusy(false);
      return;
    }
    let cancelled = false;
    setEvidenceError(undefined);
    setEvidenceErrorIdentity(evidenceIdentityKey);
    setEvidenceRefreshing(true);
    setEvidenceBusy(false);
    void port.getCandidateEvidence(
      project.id,
      searchSelection.jobId,
      searchSelection.ordinal,
      searchSelection.resultId,
      qualificationTrack,
    ).then((value) => {
      if (cancelled || generation !== evidenceRequestGeneration.current) return;
      if (!evidenceMatchesSelection(value)) {
        setEvidenceErrorIdentity(evidenceIdentityKey);
        setEvidenceError("Evidence response identity does not match the selected Search result.");
        setEvidenceRefreshing(false);
        return;
      }
      setEvidence(value);
      setEvidenceRefreshing(false);
    }).catch((reason: unknown) => {
      if (!cancelled && generation === evidenceRequestGeneration.current) {
        setEvidenceErrorIdentity(evidenceIdentityKey);
        setEvidenceError(errorMessage(reason, "Robustness evidence for this candidate is unavailable."));
        setEvidenceRefreshing(false);
      }
    });
    return () => {
      cancelled = true;
      if (generation === evidenceRequestGeneration.current) evidenceRequestGeneration.current += 1;
    };
  }, [needsEvidence, port, project.id, searchSelection?.jobId, searchSelection?.ordinal, searchSelection?.resultId, qualificationTrack, evidenceIdentityKey, evidenceReload, evidenceMatchesSelection]);

  useEffect(() => {
    ticket16RequestGeneration.current += 1;
    ticket16LoadGeneration.current += 1;
    setTicket16Job(undefined);
    setTicket16Error(undefined);
    setTicket16Busy(false);
    setTicket16Loading(false);
    setTicket16BlockActions(false);
  }, [evidenceIdentityKey]);

  useEffect(() => {
    if (!needsEvidence || !searchSelection) {
      setTicket16Loading(false);
      return;
    }
    if (ticket16Busy) return;
    const generation = ++ticket16LoadGeneration.current;
    let cancelled = false;
    setTicket16Error(undefined);
    setTicket16Loading(true);
    setTicket16BlockActions(true);
    void port.getTicket16CandidateEvidenceJob(
      project.id,
      searchSelection.jobId,
      searchSelection.ordinal,
      searchSelection.resultId,
    ).then((value) => {
      if (cancelled || generation !== ticket16LoadGeneration.current) return;
      if (!ticket16JobMatchesSelection(value)) {
        throw new ProjectError("stale", "The walk-forward job belongs to a different Search result.");
      }
      setTicket16Job(value);
      setTicket16Loading(false);
      setTicket16BlockActions(false);
    }).catch((reason: unknown) => {
      if (cancelled || generation !== ticket16LoadGeneration.current) return;
      if (reason instanceof ProjectError && reason.kind === "not_found") {
        setTicket16Job(undefined);
        setTicket16Loading(false);
        setTicket16BlockActions(false);
        return;
      }
      setTicket16Loading(false);
      setTicket16BlockActions(true);
      setTicket16Error(errorMessage(reason, "The walk-forward job status is unavailable."));
    });
    return () => {
      cancelled = true;
      if (generation === ticket16LoadGeneration.current) ticket16LoadGeneration.current += 1;
    };
  }, [needsEvidence, port, project.id, searchSelection?.jobId, searchSelection?.ordinal, searchSelection?.resultId, ticket16Busy, ticket16JobMatchesSelection, ticket16Reload]);

  useEffect(() => {
    if (displayedEvidence?.robustness.status !== "queued" && displayedEvidence?.robustness.status !== "running" && displayedEvidence?.robustness.status !== "resumable") return;
    const timer = window.setTimeout(() => setEvidenceReload((value) => value + 1), 4000);
    return () => window.clearTimeout(timer);
  }, [displayedEvidence?.robustness.status]);

  useEffect(() => {
    if (ticket16Busy || ticket16Loading) return;
    if (!displayedTicket16Job || !isTicket16CandidateEvidenceJobActive(displayedTicket16Job.status)) return;
    const timer = window.setTimeout(() => setTicket16Reload((value) => value + 1), 4000);
    return () => window.clearTimeout(timer);
  }, [displayedTicket16Job?.status, displayedTicket16Job?.id, ticket16Busy, ticket16Loading, ticket16Reload]);

  const runTicket16 = useCallback(async () => {
    if (!searchSelection) return;
    ticket16LoadGeneration.current += 1;
    const generation = ++ticket16RequestGeneration.current;
    setTicket16Busy(true);
    setTicket16Error(undefined);
    try {
      const value = await port.createTicket16CandidateEvidenceJob(
        project.id,
        searchSelection.jobId,
        searchSelection.ordinal,
        searchSelection.resultId,
      );
      if (generation !== ticket16RequestGeneration.current) return;
      if (!ticket16JobMatchesSelection(value)) {
        throw new Error("The walk-forward job belongs to a different Search result.");
      }
      setTicket16Job(value);
      setTicket16BlockActions(false);
      setTicket16Reload((current) => current + 1);
    } catch (reason) {
      if (generation === ticket16RequestGeneration.current) {
        setTicket16Error(errorMessage(reason, "The walk-forward job could not be submitted."));
      }
    } finally {
      if (generation === ticket16RequestGeneration.current) setTicket16Busy(false);
    }
  }, [port, project.id, searchSelection?.jobId, searchSelection?.ordinal, searchSelection?.resultId, ticket16JobMatchesSelection]);

  const cancelTicket16 = useCallback(async () => {
    if (!searchSelection || !displayedTicket16Job) return;
    ticket16LoadGeneration.current += 1;
    const generation = ++ticket16RequestGeneration.current;
    setTicket16Busy(true);
    setTicket16Error(undefined);
    try {
      const value = await port.cancelTicket16CandidateEvidenceJob(
        project.id,
        searchSelection.jobId,
        searchSelection.ordinal,
        searchSelection.resultId,
        displayedTicket16Job.id,
      );
      if (generation !== ticket16RequestGeneration.current) return;
      if (value.id !== displayedTicket16Job.id || !ticket16JobMatchesSelection(value)) {
        throw new Error("The walk-forward cancellation response belongs to a different Search result.");
      }
      setTicket16Job(value);
      setTicket16Reload((current) => current + 1);
    } catch (reason) {
      if (generation === ticket16RequestGeneration.current) {
        setTicket16Error(errorMessage(reason, "The walk-forward job could not be cancelled."));
      }
    } finally {
      if (generation === ticket16RequestGeneration.current) setTicket16Busy(false);
    }
  }, [port, project.id, searchSelection?.jobId, searchSelection?.ordinal, searchSelection?.resultId, displayedTicket16Job, ticket16JobMatchesSelection]);

  const submitRobustness = useCallback(async () => {
    if (!searchSelection) return;
    const generation = ++evidenceRequestGeneration.current;
    setEvidenceRefreshing(false);
    setEvidenceBusy(true);
    setEvidenceError(undefined);
    setEvidenceErrorIdentity(evidenceIdentityKey);
    try {
      const value = await port.submitCandidateRobustnessJob(
        project.id,
        searchSelection.jobId,
        searchSelection.ordinal,
        searchSelection.resultId,
        qualificationTrack,
      );
      if (generation !== evidenceRequestGeneration.current) return;
      if (!evidenceMatchesSelection(value)) {
        throw new Error("Evidence response identity does not match the selected Search result.");
      }
      setEvidence(value);
    } catch (reason) {
      if (generation === evidenceRequestGeneration.current) {
        setEvidenceErrorIdentity(evidenceIdentityKey);
        setEvidenceError(errorMessage(reason, "The robustness job could not be submitted."));
      }
    } finally {
      if (generation === evidenceRequestGeneration.current) setEvidenceBusy(false);
    }
  }, [port, project.id, searchSelection?.jobId, searchSelection?.ordinal, searchSelection?.resultId, qualificationTrack, evidenceIdentityKey, evidenceMatchesSelection]);

  const currentCatalogue = catalogue?.project_id === project.id ? catalogue : undefined;
  const currentSelected = selected?.project_id === project.id ? selected : undefined;
  const projectDataLoading = state === "loading"
    || (state === "ready" && (selection ? !currentSelected : !currentCatalogue));

  if (projectDataLoading) {
    return (
      <section className="results-screen card" aria-busy="true" aria-labelledby="results-heading">
        <h2 id="results-heading">Results</h2>
        <p role="status" className="muted">
          {selection ? "Loading exact result…" : "Loading project results…"}
        </p>
      </section>
    );
  }

  if (state === "error") {
    return (
      <section className="results-screen card message-card" aria-labelledby="results-error-heading">
        <p className="eyebrow">Results</p>
        <h2 id="results-error-heading">{selection ? "Result unavailable" : "Unable to load Results"}</h2>
        <p role="alert">{error}</p>
        <p className="muted">
          {selection
            ? "The copied identity was not replaced with a newer browser-memory result."
            : "The catalogue remains backend-owned. Retry when the same backend is available."}
        </p>
        <div className="message-card__actions">
          <a className="button button--ghost" href={projectHref(project.id, "results")}>Back to Results</a>
          <button
            type="button"
            className="button button--primary"
            onClick={() => void (selection ? loadExactResult() : loadCatalogue())}
          >
            {selection ? "Retry exact result" : "Retry Results"}
          </button>
        </div>
      </section>
    );
  }

  if (currentSelected) {
    return (
      <SelectedResultView
        port={port}
        project={project}
        result={currentSelected}
        section={section}
        auditRecordKey={auditRecordKey}
        loadedSection={loadedSection}
        sectionLoading={sectionLoading}
        sectionError={sectionError}
        expansion={expansion}
        onExpand={onExpandRange}
        onCollapse={onCollapseExpansion}
        evidence={displayedEvidence}
        evidenceError={displayedEvidenceError}
        evidenceRefreshing={evidenceRefreshing}
        evidenceBusy={evidenceBusy}
        qualificationTrack={qualificationTrack}
        onQualificationTrackChange={setQualificationTrack}
        onSubmitRobustness={submitRobustness}
        onRefreshEvidence={() => setEvidenceReload((value) => value + 1)}
        ticket16Available={Boolean(searchSelection)}
        ticket16Job={displayedTicket16Job}
        ticket16Error={ticket16Error}
        ticket16BlockActions={ticket16BlockActions}
        ticket16Busy={ticket16Busy}
        ticket16Loading={ticket16Loading}
        onRunTicket16={runTicket16}
        onCancelTicket16={cancelTicket16}
        onRefreshTicket16={() => setTicket16Reload((value) => value + 1)}
      />
    );
  }

  return (
    <ResultsCatalogueView
      project={project}
      catalogue={currentCatalogue as ResearchResultsCatalogue}
      query={query}
      onQueryChange={setQuery}
      onRefresh={async () => { await loadCatalogue("manual"); }}
      refreshError={catalogueRefreshError}
    />
  );
}

function ResultsCatalogueView({
  project,
  catalogue,
  query,
  onQueryChange,
  onRefresh,
  refreshError,
}: {
  project: ResearchProject;
  catalogue: ResearchResultsCatalogue;
  query: ResultsQuery;
  onQueryChange: (query: ResultsQuery) => void;
  onRefresh: () => Promise<void>;
  refreshError?: string;
}) {
  const catalogueItems = catalogue.items ?? [];
  const supportedJobFamilies = catalogue.supported_job_families ?? [];
  const lifecycleValues = catalogue.lifecycle_values ?? [];
  const unsupportedJobFamilies = catalogue.unsupported_job_families ?? [];
  const canReviewSearch = catalogueItems.some((item) =>
    item.job_id === project.references?.search &&
    item.search_summary?.execution_mode === "parameter_search" &&
    item.lifecycle === "completed");
  const items = useMemo(
    () => filterAndSortResults(catalogueItems, query),
    [catalogueItems, query],
  );

  if (catalogueItems.length === 0) {
    return (
      <section className="results-screen card results-empty" aria-labelledby="results-empty-heading">
        <p className="eyebrow">Results</p>
        <h2 id="results-empty-heading">No project results yet</h2>
        <p>
          Start a selected-configuration run or bounded parameter search. Durable work will appear here after submission and remain available after refresh.
        </p>
        <a className="button button--primary" href={projectHref(project.id, "research")}>Run research</a>
      </section>
    );
  }

  return (
    <section className="results-screen" aria-labelledby="results-heading">
      <header className="results-screen__head">
        <div>
          <h2 id="results-heading">Results</h2>
          <p>
            Open a run or benchmark to review its performance and evidence.
          </p>
        </div>
        <button type="button" className="button button--ghost" onClick={() => void onRefresh()}>
          Refresh Results
        </button>
      </header>
      {canReviewSearch && (
        <div className="workflow-next">
          <p>The current parameter search has finished. Check which strategies are eligible for a candidate decision.</p>
          <a className="button button--primary" href={projectHref(project.id, "candidates")}>Continue to Candidates</a>
        </div>
      )}

      {refreshError && <p className="inline-error" role="status">{refreshError}</p>}

      <div className="results-controls card" aria-label="Results filters">
        <div className="field">
          <label htmlFor="results-job-type">Job type</label>
          <select
            id="results-job-type"
            value={query.jobType}
            onChange={(event) => onQueryChange({ ...query, jobType: event.target.value as ResultsQuery["jobType"] })}
          >
            <option value="all">All job types</option>
            {supportedJobFamilies.map((value) => (
              <option key={value} value={value}>{JOB_LABELS[value]}</option>
            ))}
          </select>
        </div>
        <div className="field">
          <label htmlFor="results-lifecycle">Lifecycle</label>
          <select
            id="results-lifecycle"
            value={query.lifecycle}
            onChange={(event) => onQueryChange({ ...query, lifecycle: event.target.value as ResultsQuery["lifecycle"] })}
          >
            <option value="all">All lifecycle states</option>
            {lifecycleValues.map((value) => (
              <option key={value} value={value}>{LIFECYCLE_LABELS[value]}</option>
            ))}
          </select>
        </div>
        <div className="field">
          <label htmlFor="results-sort">Sort Results</label>
          <select
            id="results-sort"
            value={query.sort}
            onChange={(event) => onQueryChange({ ...query, sort: event.target.value as ResultsQuery["sort"] })}
          >
            <option value="updated_desc">Recently updated</option>
            <option value="created_desc">Recently created</option>
            <option value="job_type">Job type</option>
            <option value="lifecycle">Lifecycle</option>
          </select>
        </div>
        <p className="results-count" role="status">{items.length} of {catalogueItems.length} records</p>
      </div>

      {items.length === 0 ? (
        <div className="card results-empty">
          <h3>No results match these filters</h3>
          <p>Clear the filters to return to all backend records for this project.</p>
          <button
            type="button"
            className="button button--ghost"
            onClick={() => onQueryChange(DEFAULT_RESULTS_QUERY)}
          >
            Clear filters
          </button>
        </div>
      ) : (
        <div className="result-catalogue" aria-label="Project results">
          {items.map((item) => <ResultCatalogueCard key={`${item.job_type}:${item.job_id}`} item={item} />)}
        </div>
      )}

      <details className="results-support card">
        <summary>Job-family coverage</summary>
        <p>Supported: {supportedJobFamilies.map((value) => JOB_LABELS[value]).join(", ")}.</p>
        <p>Not project-associated yet: {unsupportedJobFamilies.join(", ") || "None"}.</p>
      </details>
    </section>
  );
}

function ResultCatalogueCard({ item }: { item: ResearchResultCatalogueItem }) {
  const candidates = item.candidates ?? [];
  return (
    <article className={`result-card card result-state-${item.lifecycle}`}>
      <header className="result-card__head">
        <div>
          <h3>{JOB_LABELS[item.job_type]}</h3>
          <p className="muted tnum">{dateTime(item.created_at)}</p>
        </div>
        <span className={`badge result-badge result-badge--${item.lifecycle}`}>
          {LIFECYCLE_LABELS[item.lifecycle]}
        </span>
      </header>
      <dl className="result-card__facts">
        <div><dt>Started</dt><dd>{dateTime(item.started_at)}</dd></div>
        <div><dt>Updated</dt><dd>{dateTime(item.updated_at)}</dd></div>
        <div><dt>Completed</dt><dd>{dateTime(item.completed_at)}</dd></div>
        <div><dt>Progress</dt><dd>{item.progress}% · {item.phase}</dd></div>
        <div><dt>Result type</dt><dd>{item.result_type.replaceAll("_", " ")}</dd></div>
      </dl>
      <progress value={item.progress} max={100} aria-label={`${item.job_id} progress`} />
      {item.failure_reason && <p className="result-card__reason" role="note">{item.failure_reason}</p>}
      <details>
        <summary>Immutable identities</summary>
        <dl className="result-card__facts">
          <div><dt>Job ID</dt><dd><code>{item.job_id}</code></dd></div>
          <div><dt>Source status</dt><dd>{item.source_status}</dd></div>
          {Object.entries(item.identities).map(([key, value]) => value ? (
            <div key={key}><dt>{key.replaceAll("_", " ")}</dt><dd className="tnum">{value}</dd></div>
          ) : null)}
        </dl>
      </details>
      <ProvenanceDetails provenance={item.provenance} />
      {item.search_summary && (
        <details>
          <summary>Search family inputs</summary>
          <dl className="result-card__facts">
            <div><dt>Execution mode</dt><dd>{item.search_summary.execution_mode.replaceAll("_", " ")}</dd></div>
            <div><dt>Benchmark identity</dt><dd className="tnum">{item.search_summary.benchmark_identity ?? "None sealed"}</dd></div>
            <div><dt>Candidate ordering</dt><dd>{item.search_summary.candidate_ordering.replaceAll("_", " ")}</dd></div>
            {item.search_summary.execution_mode === "parameter_search" && (
              <div><dt>Selection metric</dt><dd>{selectionMetricLabel(item.search_summary.selection_metric_identity)}</dd></div>
            )}
            <div><dt>Evidence boundary</dt><dd>{item.search_summary.holdout_exposed ? "Holdout exposed" : "Discovery/finalist evidence only; holdout sealed"}</dd></div>
            <div><dt>Evaluated trials</dt><dd>{item.search_summary.evaluated_trials} of {item.search_summary.planned_trials}</dd></div>
            <div><dt>Finalists</dt><dd>{item.search_summary.finalist_count}</dd></div>
            <div><dt>Executed trials</dt><dd>{item.search_summary.executed_trials}</dd></div>
            <div><dt>Reused trials</dt><dd>{item.search_summary.reused_trials}</dd></div>
            <div><dt>Rejected / duplicate / invalid</dt><dd>{item.search_summary.rejected_trials} / {item.search_summary.duplicate_trials} / {item.search_summary.invalid_trials}</dd></div>
            <div><dt>Failed trials</dt><dd>{item.search_summary.failed_trials}</dd></div>
          </dl>
          <pre>{JSON.stringify(item.search_summary.fixed_assumptions, null, 2)}</pre>
        </details>
      )}
      {candidates.length > 0 && (
        <ul className="result-candidates" aria-label={`${item.job_id} candidates`}>
          {candidates.map((candidate) => (
            <li key={candidate.ordinal}>
              {candidate.links.result ? (
                <a href={candidate.links.result}>
                  Open candidate {candidate.ordinal + 1}
                  <span>{candidate.stage.replaceAll("_", " ")} · {candidate.evidence_level} · {candidate.execution_state.replaceAll("_", " ")} · {candidate.eligibility_state.replaceAll("_", " ")}</span>
                  <small>{candidate.eligibility_reason}</small>
                </a>
              ) : (
                <span className="result-candidate__unavailable">
                  Candidate {candidate.ordinal + 1} · {candidate.stage.replaceAll("_", " ")} · {candidate.evidence_level} · {candidate.execution_state.replaceAll("_", " ")} · {candidate.lifecycle.replaceAll("_", " ")}
                  <small>{candidate.eligibility_reason}</small>
                </span>
              )}
            </li>
          ))}
        </ul>
      )}
      {item.job_type === "benchmark" && item.links.result && (
        <a className="button button--ghost" href={item.links.result} aria-label={`Open ${item.job_id}`}>
          Open benchmark result
        </a>
      )}
      {!item.links.result && (
        <p className="result-card__next muted">
          {item.lifecycle === "running"
            ? "Refresh to follow durable progress."
            : candidates.length > 0
            ? "Open a candidate above. This workspace preserves trial order and does not invent a ranking."
            : item.lifecycle === "partial" || item.lifecycle === "interrupted"
            ? "Review the backend state and completed trials before resuming or starting new immutable work."
            : "Review the backend failure or stale identity, then return to Research to run new immutable work."}
        </p>
      )}
    </article>
  );
}

function SelectedResultView({
  port,
  project,
  result,
  section,
  auditRecordKey,
  loadedSection,
  sectionLoading,
  sectionError,
  expansion,
  onExpand,
  onCollapse,
  evidence,
  evidenceError,
  evidenceRefreshing,
  evidenceBusy,
  qualificationTrack,
  onQualificationTrackChange,
  onSubmitRobustness,
  onRefreshEvidence,
  ticket16Available,
  ticket16Job,
  ticket16Error,
  ticket16BlockActions,
  ticket16Busy,
  ticket16Loading,
  onRunTicket16,
  onCancelTicket16,
  onRefreshTicket16,
}: {
  port: ResearchResultsPort;
  project: ResearchProject;
  result: ResearchSelectedResult;
  section?: ResultSectionKey;
  auditRecordKey?: string;
  loadedSection?: ResearchResultSectionResponse;
  sectionLoading: boolean;
  sectionError?: string;
  expansion: GridTradeExpansion;
  onExpand: (range: { start: number; end: number }) => void;
  onCollapse: () => void;
  evidence?: ResearchCandidateEvidence;
  evidenceError?: string;
  evidenceRefreshing: boolean;
  evidenceBusy: boolean;
  qualificationTrack: QualificationTrack;
  onQualificationTrackChange: (track: QualificationTrack) => void;
  onSubmitRobustness: () => void;
  onRefreshEvidence: () => void;
  ticket16Available: boolean;
  ticket16Job?: Ticket16CandidateEvidenceJob;
  ticket16Error?: string;
  ticket16BlockActions: boolean;
  ticket16Busy: boolean;
  ticket16Loading: boolean;
  onRunTicket16: () => void;
  onCancelTicket16: () => void;
  onRefreshTicket16: () => void;
}) {
  const sectionHref = (key: ResultSectionKey) => {
    const base = typeof result.candidate_ordinal === "number" && result.result_id
      ? searchResultHref(project.id, result.job_id, result.candidate_ordinal, result.result_id)
      : result.links.result ?? projectHref(project.id, "results");
    return `${base}${base.includes("?") ? "&" : "?"}section=${encodeURIComponent(key)}`;
  };
  const auditHref = (key: string) =>
    `${sectionHref("evidence_and_audit")}&audit=${encodeURIComponent(key)}`;
  const stateByKey = new Map(result.section_states.map((state) => [state.key, state]));
  const activeKey = section && stateByKey.has(section) ? section : "overview";
  const activeState = stateByKey.get(activeKey);
  const display = result.overview.display ?? {};
  return (
    <article className="result-detail" aria-labelledby="selected-result-heading">
      <header className="result-detail__head card">
        <div>
          <p className="eyebrow">{result.job_type === "benchmark" ? "Benchmark artifact" : "Immutable search result"}</p>
          <h2 id="selected-result-heading">Selected result</h2>
          <p className="tnum result-detail__id">{result.result_id}</p>
          <p className="muted">
            {result.source_status} · {LIFECYCLE_LABELS[result.lifecycle]} · Viewing {activeState?.label ?? "Overview"}
          </p>
        </div>
        <a className="button button--ghost" href={projectHref(project.id, "results")}>Back to Results</a>
      </header>

      <nav className="result-section-nav" aria-label="Result sections">
        <ol>
          {result.section_states.map((section) => (
            <li key={section.key}>
              <a
                href={sectionHref(section.key as ResultSectionKey)}
                aria-current={activeKey === section.key ? "page" : undefined}
              >
                {section.label}
              </a>
            </li>
          ))}
        </ol>
      </nav>

      <p className="result-detail__view-note" role="status">
        Overview is compact result metadata. Detail sections load their integrity-checked artifact partition on demand.
      </p>

      {activeKey === "overview" && (
        <section id="result-section-overview" className="result-section card" aria-labelledby="result-overview-heading">
          <p className="eyebrow">Backend headline evidence</p>
          <h3 id="result-overview-heading">Overview</h3>
          <dl className="metric-grid">
            <Metric label="Net result" value={display.net_return ?? "Unavailable"} primary />
            <Metric label="Maximum drawdown" value={display.max_drawdown ?? "Unavailable"} />
            <Metric label="Fees paid" value={display.fees_paid ?? "Unavailable"} />
            <Metric label="Final equity" value={display.final_equity ?? "Unavailable"} />
            {display.net_pnl && <>
              <Metric label="Net P&L" value={display.net_pnl} />
              <Metric label="Realized P&L" value={display.realized_pnl} />
              <Metric label="Closed trades" value={display.closed_trades} />
              <Metric label="Average capital utilization" value={display.average_utilization} />
              <Metric label="Fee-free buy and hold" value={display.fee_free_hold} />
              <Metric label="Excess over fee-free hold" value={display.excess_over_hold} />
            </>}
            <Metric label="Completed paired cycles" value={display.completed_paired_cycles ?? "Unavailable"} />
            <Metric label="Terminal result" value={result.overview.terminal_result.status.replaceAll("_", " ")} />
            <Metric label="Evidence level" value={result.evidence_level ?? "Not classified"} />
            <Metric label="Finalist" value={result.finalist ? "Frozen" : "Discovery / refinement"} />
          </dl>
          <div className="result-gate" role="note">
            <strong>{result.overview.hard_gate_state.outcome.replaceAll("_", " ")}</strong>
            <span>Hard-gate state</span>
            <p>{result.overview.hard_gate_state.reason}</p>
            <strong>{result.eligibility_state.replaceAll("_", " ")}</strong>
            <span>Backend admissibility</span>
            <p>{result.eligibility_reason}</p>
          </div>
          <dl className="result-accounting">
            <div><dt>Assets</dt><dd>{[result.overview.inventory.base_asset, result.overview.inventory.quote_asset].filter(Boolean).join(" / ") || "Unavailable"}</dd></div>
            <div><dt>Initial quote allocation</dt><dd>{result.overview.inventory.initial_quote_allocation ?? "Unavailable"}</dd></div>
            <div><dt>Final base holdings</dt><dd>{result.overview.inventory.final_base_holdings ?? "Unavailable"}</dd></div>
            <div><dt>Accounting context</dt><dd>{result.overview.inventory.accounting_basis}</dd></div>
          </dl>
          {result.benchmark_comparison.compatible && (
            <BenchmarkDifferences comparison={result.benchmark_comparison} />
          )}
          <Limitations values={result.overview.limitations ?? []} />
          {result.job_type !== "benchmark" && result.lifecycle === "completed" &&
            result.candidate_ordinal != null && (
              <a
                className="button button--ghost"
                href={searchResultEvidenceDownloadPath(
                  project.id, result.job_id, result.candidate_ordinal, result.result_id,
                )}
                download
              >
                Download result evidence
              </a>
            )}
        </section>
      )}

      {activeKey === "grid_and_trades" && (
        <GridTradeSectionView
          state={stateByKey.get("grid_and_trades")}
          loaded={loadedSection}
          loading={sectionLoading}
          error={sectionError}
          expansion={expansion}
          onExpand={onExpand}
          onCollapse={onCollapse}
        />
      )}

      {activeKey === "performance" && (
        <LazyResultSection state={stateByKey.get("performance")} loaded={loadedSection} loading={sectionLoading} error={sectionError} />
      )}

      {activeKey === "regimes_and_adaptation" && (
        <>
          <LazyResultSection state={stateByKey.get("regimes_and_adaptation")} loaded={loadedSection} loading={sectionLoading} error={sectionError} />
          <RegimeAdaptationEvidence evidence={evidence} error={evidenceError} auditHref={auditHref} />
        </>
      )}
      {activeKey === "robustness" && (
        <RobustnessEvidence
          evidence={evidence}
          error={evidenceError}
          refreshing={evidenceRefreshing}
          busy={evidenceBusy}
          qualificationTrack={qualificationTrack}
          onQualificationTrackChange={onQualificationTrackChange}
          onSubmit={onSubmitRobustness}
          onRefresh={onRefreshEvidence}
          auditHref={auditHref}
          researchHref={projectHref(project.id, "research")}
        />
      )}

      {activeKey === "evidence_and_audit" && (
        <section id="result-section-evidence_and_audit" className="result-section card" aria-labelledby="result-audit-heading">
          <h3 id="result-audit-heading">Evidence & audit</h3>
          <ProvenanceDetails provenance={result.provenance} />
          <dl className="identity-grid">
            {Object.entries(result.identities).map(([key, value]) => value ? (
              <div key={key}><dt>{key.replaceAll("_", " ")}</dt><dd className="tnum">{value}</dd></div>
            ) : null)}
          </dl>
          <details>
            <summary>Review immutable inputs</summary>
            <pre>{JSON.stringify({
              search_parameters: result.search_parameters,
              fixed_assumptions: result.fixed_assumptions,
              configuration_summary: result.configuration_summary,
            }, null, 2)}</pre>
          </details>
          <CandidateIdentityEvidence evidence={evidence} error={evidenceError} />
          {ticket16Available && (
            <Ticket16EvidenceJob
              job={ticket16Job}
              error={ticket16Error}
              blockActions={ticket16BlockActions}
              busy={ticket16Busy}
              loading={ticket16Loading}
              onRun={onRunTicket16}
              onCancel={onCancelTicket16}
              onRefresh={onRefreshTicket16}
            />
          )}
          <EvidenceAuditRecords evidence={evidence} selectedKey={auditRecordKey} />
        </section>
      )}

      {activeKey === "compare" && (
        <section id="result-section-compare" className="result-section card" aria-labelledby="result-compare-heading">
          <h3 id="result-compare-heading">Compare</h3>
          {result.job_type === "benchmark" ? (
            <p>{result.benchmark_comparison.reason}</p>
          ) : (
            <>
              <h4>Buy-and-hold benchmark attribution</h4>
              <p>{result.benchmark_comparison.reason}</p>
              <CompatibilityDimensions comparison={result.benchmark_comparison} />
              {result.benchmark_comparison.compatible ? (
                <BenchmarkDifferences comparison={result.benchmark_comparison} />
              ) : (
                <p className="blocker">No benchmark difference is shown. Resolve the backend-reported compatibility dimensions before comparison.</p>
              )}
              <SearchCandidateComparisonWorkspace
                port={port}
                projectId={project.id}
                selectedResult={result}
              />
            </>
          )}
        </section>
      )}
    </article>
  );
}

type CandidateComparisonReference =
  ResearchCandidateComparisonRequest["candidates"][number];

function comparisonReferenceKey(reference: CandidateComparisonReference): string {
  return `${reference.job_id}:${reference.candidate_ordinal}:${reference.result_id}`;
}

function comparisonReferenceLabel(reference: CandidateComparisonReference): string {
  return `${reference.job_id} candidate ${reference.candidate_ordinal + 1} (${reference.result_id})`;
}

function exactCandidateEvidenceHref(
  projectId: string,
  reference: CandidateComparisonReference,
): string {
  return `${searchResultHref(
    projectId,
    reference.job_id,
    reference.candidate_ordinal,
    reference.result_id,
  )}&section=evidence_and_audit`;
}

function SearchCandidateComparisonWorkspace({
  port,
  projectId,
  selectedResult,
}: {
  port: ResearchResultsPort;
  projectId: string;
  selectedResult: ResearchSelectedResult;
}) {
  const selectedReference = useMemo(
    () => typeof selectedResult.candidate_ordinal !== "number"
      ? undefined
      : {
          job_id: selectedResult.job_id,
          candidate_ordinal: selectedResult.candidate_ordinal,
          result_id: selectedResult.result_id,
        },
    [selectedResult.candidate_ordinal, selectedResult.job_id, selectedResult.result_id],
  );
  const selectedReferenceKey = selectedReference
    ? comparisonReferenceKey(selectedReference)
    : "";
  const [catalogue, setCatalogue] = useState<ResearchResultsCatalogue>();
  const [catalogueLoading, setCatalogueLoading] = useState(true);
  const [catalogueError, setCatalogueError] = useState<string>();
  const [selectedKeys, setSelectedKeys] = useState<string[]>(
    selectedReference ? [selectedReferenceKey] : [],
  );
  const [comparison, setComparison] = useState<ResearchCandidateComparison>();
  const [comparisonBusy, setComparisonBusy] = useState(false);
  const [comparisonError, setComparisonError] = useState<string>();

  useEffect(() => {
    setSelectedKeys(selectedReference ? [selectedReferenceKey] : []);
    setComparison(undefined);
    setComparisonError(undefined);
  }, [selectedReferenceKey]);

  useEffect(() => {
    let cancelled = false;
    setCatalogueLoading(true);
    setCatalogueError(undefined);
    void port.loadResultsCatalogue(projectId).then((value) => {
      if (cancelled) return;
      setCatalogue(value);
      setCatalogueLoading(false);
    }).catch((reason: unknown) => {
      if (cancelled) return;
      setCatalogueError(errorMessage(reason, "Project candidates are unavailable."));
      setCatalogueLoading(false);
    });
    return () => { cancelled = true; };
  }, [port, projectId]);

  const options = useMemo(() => {
    const references = new Map<string, CandidateComparisonReference>();
    if (selectedReference) {
      references.set(selectedReferenceKey, selectedReference);
    }
    for (const item of catalogue?.items ?? []) {
      if (item.job_type === "benchmark") continue;
      for (const candidate of item.candidates ?? []) {
        if (!candidate.result_id || typeof candidate.ordinal !== "number") continue;
        const reference = {
          job_id: item.job_id,
          candidate_ordinal: candidate.ordinal,
          result_id: candidate.result_id,
        };
        references.set(comparisonReferenceKey(reference), reference);
      }
    }
    return [...references.values()];
  }, [catalogue, selectedReference, selectedReferenceKey]);

  const compare = useCallback(async () => {
    const selectedReferences = options.filter((item) =>
      selectedKeys.includes(comparisonReferenceKey(item)),
    );
    setComparisonBusy(true);
    setComparisonError(undefined);
    try {
      setComparison(await port.compareSearchCandidates(projectId, {
        candidates: selectedReferences,
      }));
    } catch (reason) {
      setComparisonError(errorMessage(reason, "Candidate comparison failed."));
    } finally {
      setComparisonBusy(false);
    }
  }, [options, port, projectId, selectedKeys]);

  return (
    <section className="result-candidate-comparison" aria-labelledby="candidate-comparison-heading">
      <h4 id="candidate-comparison-heading">Search candidate comparison</h4>
      <p className="muted">
        Select 2–8 exact project results. The backend decides compatibility; this view does not rank candidates or recalculate metrics.
      </p>
      {catalogueLoading && <p role="status">Loading project candidates…</p>}
      {catalogueError && <p role="alert">{catalogueError}</p>}
      {!catalogueLoading && !catalogueError && (
        <fieldset className="result-candidate-comparison__choices">
          <legend>Exact Search result identities</legend>
          {options.map((reference) => {
            const key = comparisonReferenceKey(reference);
            const checked = selectedKeys.includes(key);
            return (
              <label key={key}>
                <input
                  type="checkbox"
                  checked={checked}
                  disabled={!checked && selectedKeys.length >= 8}
                  onChange={(event) => {
                    setComparison(undefined);
                    setSelectedKeys((current) => event.target.checked
                      ? [...current, key]
                      : current.filter((value) => value !== key));
                  }}
                />
                {comparisonReferenceLabel(reference)}
              </label>
            );
          })}
        </fieldset>
      )}
      <button
        type="button"
        className="button button--primary"
        disabled={catalogueLoading || comparisonBusy || selectedKeys.length < 2}
        onClick={() => void compare()}
      >
        {comparisonBusy ? "Comparing…" : "Compare selected candidates"}
      </button>
      {comparisonError && <p role="alert">{comparisonError}</p>}
      {comparison && <CandidateComparisonResult comparison={comparison} projectId={projectId} />}
    </section>
  );
}

function CandidateComparisonResult({
  comparison,
  projectId,
}: {
  comparison: ResearchCandidateComparison;
  projectId: string;
}) {
  const groups = comparison.groups ?? [];
  const exclusions = comparison.exclusions ?? [];
  return (
    <div className="result-candidate-comparison__result">
      <p role="status">{comparison.reason}</p>
      {groups.map((group, index) => (
        <section key={`${group.dimensions.dataset_identity ?? "unknown"}:${index}`}>
          <h5>Compatible result group {index + 1}</h5>
          <dl aria-label="Compatibility dimensions" className="identity-grid">
            {Object.entries(group.dimensions).map(([name, value]) => (
              <div key={name}>
                <dt>{name.replaceAll("_", " ")}</dt>
                <dd className="tnum">
                  {textValue(value)}{" "}
                  {group.candidates.map((candidate) => (
                    <a
                      key={comparisonReferenceKey(candidate.candidate)}
                      href={exactCandidateEvidenceHref(projectId, candidate.candidate)}
                    >
                      Audit candidate {candidate.candidate.candidate_ordinal + 1}{" "}
                    </a>
                  ))}
                </dd>
              </div>
            ))}
          </dl>
          <div className="result-candidate-comparison__table">
            <table aria-label={`Compatible candidates in group ${index + 1}`}>
              <thead>
                <tr>
                  <th scope="col">Exact result</th>
                  <th scope="col">Net return</th>
                  <th scope="col">Maximum drawdown</th>
                  <th scope="col">Fees paid</th>
                  <th scope="col">Paired cycles</th>
                  <th scope="col">Backend gates / eligibility</th>
                </tr>
              </thead>
              <tbody>
                {group.candidates.map((candidate) => (
                  <tr key={comparisonReferenceKey(candidate.candidate)}>
                    <th scope="row">
                      <a href={exactCandidateEvidenceHref(projectId, candidate.candidate)}>
                        {comparisonReferenceLabel(candidate.candidate)}
                      </a>
                      <small>{candidate.evidence_kind} · {candidate.identities.candidate ?? "configuration unavailable"}</small>
                    </th>
                    <td>{textValue(candidate.net_return)}<br /><a href={exactCandidateEvidenceHref(projectId, candidate.candidate)}>Audit net return</a></td>
                    <td>{textValue(candidate.max_drawdown)}<br /><a href={exactCandidateEvidenceHref(projectId, candidate.candidate)}>Audit maximum drawdown</a></td>
                    <td>{textValue(candidate.fees_paid)}<br /><a href={exactCandidateEvidenceHref(projectId, candidate.candidate)}>Audit fees paid</a></td>
                    <td>{textValue(candidate.completed_paired_cycles)}<br /><a href={exactCandidateEvidenceHref(projectId, candidate.candidate)}>Audit paired cycles</a></td>
                    <td>
                      {candidate.hard_gate_state} · {candidate.eligibility_state}
                      <small>{candidate.eligibility_reason}</small>
                      <a href={exactCandidateEvidenceHref(projectId, candidate.candidate)}>Audit exact candidate evidence</a>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </section>
      ))}
      {exclusions.length > 0 && (
        <section aria-labelledby="candidate-comparison-exclusions-heading">
          <h5 id="candidate-comparison-exclusions-heading">Excluded results</h5>
          <ul>
            {exclusions.map((exclusion) => (
              <li key={comparisonReferenceKey(exclusion.candidate)}>
                <strong>{comparisonReferenceLabel(exclusion.candidate)}</strong>
                {" "}<a href={exactCandidateEvidenceHref(projectId, exclusion.candidate)}>Audit excluded candidate</a>
                <ul>
                  {exclusion.reasons.map((reason) => <li key={reason}>{reason}</li>)}
                </ul>
                {Object.keys(exclusion.dimensions ?? {}).length > 0 && (
                  <dl aria-label="Excluded result compatibility dimensions" className="identity-grid">
                    {Object.entries(exclusion.dimensions ?? {}).map(([name, value]) => (
                      <div key={name}>
                        <dt>{name.replaceAll("_", " ")}</dt>
                        <dd className="tnum">{textValue(value)}</dd>
                      </div>
                    ))}
                  </dl>
                )}
              </li>
            ))}
          </ul>
        </section>
      )}
    </div>
  );
}

const GATE_STATUS_LABEL: Record<"PASSED" | "FAILED" | "MISSING", string> = {
  PASSED: "Passed",
  FAILED: "Failed",
  MISSING: "Missing — not evaluated",
};

const ROBUSTNESS_STATUS_LABEL: Record<string, string> = {
  unavailable: "Unavailable",
  not_submitted: "Not submitted",
  queued: "Queued",
  running: "Running",
  resumable: "Stopped before sealing (resumable)",
  completed: "Completed",
  stale: "Stale — no longer matches the current candidate inputs",
  failed: "Failed",
  cancelled: "Cancelled",
};

function stringList(value: unknown): string[] {
  return Array.isArray(value) ? value.filter((item): item is string => typeof item === "string") : [];
}

function EvidenceNotice({ error }: { error?: string }) {
  return error ? <p role="alert" className="blocker">{error}</p> : null;
}

function Ticket16EvidenceJob({
  job,
  error,
  blockActions,
  busy,
  loading,
  onRun,
  onCancel,
  onRefresh,
}: {
  job?: Ticket16CandidateEvidenceJob;
  error?: string;
  blockActions: boolean;
  busy: boolean;
  loading: boolean;
  onRun: () => void;
  onCancel: () => void;
  onRefresh: () => void;
}) {
  const active = job !== undefined && isTicket16CandidateEvidenceJobActive(job.status);
  const action = !job || job.status === "FAILED" || job.status === "CANCELLED"
    ? "Run walk-forward analysis"
    : job.status === "RESUMABLE" ? "Resume walk-forward job" : undefined;
  return (
    <section className="result-section" aria-labelledby="result-ticket16-heading" aria-busy={loading || busy}>
      <h4 id="result-ticket16-heading">Walk-forward evidence</h4>
      <p>Evidence is tied to this exact Search result and the project’s strict development data selection.</p>
      <EvidenceNotice error={error} />
      <p role="status" aria-live="polite" aria-atomic="true">
        {busy ? "Updating walk-forward job…" : loading ? "Checking for a saved walk-forward job…" : job ? `Walk-forward job status: ${job.status} · ${job.phase} · ${job.progress}%` : ""}
      </p>
      {!loading && !job && !error && <p>No walk-forward job is recorded for this Search result.</p>}
      {job && (
        <>
          <progress value={job.progress} max={100} aria-label="Walk-forward job progress" />
          {job.error && <p className="blocker">{job.error}</p>}
          {job.cancellation_requested && <p>Cancellation requested; the job will stop at its next safe checkpoint.</p>}
          <dl className="identity-grid" aria-label="Walk-forward candidate job identities">
            <div><dt>Job ID</dt><dd className="tnum">{job.id}</dd></div>
            <div><dt>Search family</dt><dd className="tnum">{job.identity.search_family_identity}</dd></div>
            <div><dt>Development dataset</dt><dd className="tnum">{job.identity.source_dataset_identity}</dd></div>
            <div><dt>Development range</dt><dd className="tnum">{job.identity.source_range_identity}</dd></div>
            {job.artifact_id && <div><dt>Evidence artifact ID</dt><dd className="tnum">{job.artifact_id}</dd></div>}
          </dl>
        </>
      )}
      {action && !loading && !blockActions && (
        <button type="button" className="button button--primary" disabled={busy} onClick={onRun}>{action}</button>
      )}
      {active && !job?.cancellation_requested && !blockActions && (
        <button type="button" className="button button--ghost" disabled={busy} onClick={onCancel}>Cancel walk-forward job</button>
      )}
      {active && !error && (
        <button type="button" className="button button--ghost" disabled={busy} onClick={onRefresh}>
          Refresh walk-forward status
        </button>
      )}
      {error && !loading && (
        <button type="button" className="button button--ghost" disabled={busy} onClick={onRefresh}>
          Retry walk-forward status
        </button>
      )}
    </section>
  );
}

function RobustnessEvidence({
  evidence,
  error,
  refreshing,
  busy,
  qualificationTrack,
  onQualificationTrackChange,
  onSubmit,
  onRefresh,
  auditHref,
  researchHref,
}: {
  evidence?: ResearchCandidateEvidence;
  error?: string;
  refreshing: boolean;
  busy: boolean;
  qualificationTrack: QualificationTrack;
  onQualificationTrackChange: (track: QualificationTrack) => void;
  onSubmit: () => void;
  onRefresh: () => void;
  auditHref: (key: string) => string;
  researchHref: string;
}) {
  const qualificationSelector = (
    <div className="field-group">
      <label htmlFor="ticket17-qualification-track">Qualification claim</label>
      <select
        id="ticket17-qualification-track"
        value={qualificationTrack}
        onChange={(event) => onQualificationTrackChange(event.target.value as QualificationTrack)}
        disabled={busy || refreshing}
        aria-describedby="ticket17-qualification-track-help"
      >
        <option value="symbol_specific">Symbol-specific qualification</option>
        <option value="cross_symbol_generalization">Cross-symbol generalization</option>
      </select>
      <p id="ticket17-qualification-track-help" className="muted">
        Symbol-specific uses this symbol's own evidence. Cross-symbol generalization also requires panel breadth and describes the selection procedure, not one unchanged configuration.
      </p>
    </div>
  );
  if (!evidence) {
    return (
      <section id="result-section-robustness" className="result-section card" aria-labelledby="result-robustness-heading" aria-busy={refreshing}>
        <h3 id="result-robustness-heading">Robustness</h3>
        {qualificationSelector}
        <p role="status" aria-live="polite" aria-atomic="true" className="muted">
          {error ? "" : "Loading robustness evidence bound to this candidate…"}
        </p>
        <EvidenceNotice error={error} />
      </section>
    );
  }
  const robustness = evidence.robustness;
  const canSubmit = evidence.binding_status === "bound"
    && (robustness.status === "not_submitted" || robustness.status === "failed" || robustness.status === "cancelled" || robustness.status === "resumable");
  const inFlight = robustness.status === "queued" || robustness.status === "running" || robustness.status === "resumable";
  const failureReasons = stringList(robustness.failure_reasons);
  const freshness = robustness.freshness ?? "unknown";
  const computationStatus = robustness.computed === true
    ? freshness === "stale" ? "Previously computed; artifact is stale" : "Computed"
    : robustness.computed === false ? "Not computed" : "Not reported";
  const artifactIdentities = Object.entries(robustness.identities ?? {})
    .filter(([, value]) => value);
  const auditRecords = robustness.audit_records ?? [];
  const evidenceScope = recordValue(robustness.evidence_scope);
  const regimeCoverage = recordValue(robustness.regime_coverage);
  const proposedCoverage = recordValue(regimeCoverage.proposed_symbol);
  const panelCoverage = recordValue(regimeCoverage.panel);
  return (
    <section id="result-section-robustness" className={`result-section card result-section--${robustness.status}`} aria-labelledby="result-robustness-heading" aria-busy={busy || refreshing}>
      <h3 id="result-robustness-heading">Robustness</h3>
      {qualificationSelector}
      <p role="status" aria-live="polite" aria-atomic="true" className="muted">
        {busy ? "Updating robustness evidence…" : refreshing ? "Refreshing robustness evidence…" : ""}
      </p>
      <p className="result-section__status">{ROBUSTNESS_STATUS_LABEL[robustness.status] ?? robustness.status}</p>
      <p>{robustness.reason}</p>
      <EvidenceNotice error={error} />
      <p className="muted">
        Binding: {evidence.binding_status === "bound" ? "bound to this exact candidate" : "unavailable"} · {evidence.binding_reason}
      </p>
      <CandidateCalendarReadinessEvidence readiness={evidence.calendar_readiness} />
      <WalkForwardMethodologyEvidence value={robustness.methodology} />
      <dl className="result-card__facts" aria-label="Robustness evidence classification">
        <div><dt>Evidence freshness</dt><dd>{freshness}</dd></div>
        <div><dt>Evidence kind</dt><dd>{textValue(robustness.provenance_kind)}</dd></div>
        <div><dt>Computed evidence</dt><dd>{computationStatus}</dd></div>
        {robustness.status !== "completed" && (
          <div><dt>Backend gate outcome</dt><dd>{robustness.gate_outcome?.replaceAll("_", " ") ?? "Not evaluated"}</dd></div>
        )}
      </dl>
      {artifactIdentities.length > 0 && (
        <dl className="identity-grid" aria-label="Robustness artifact identities">
          {artifactIdentities.map(([key, value]) => (
            <div key={key}><dt>{key.replaceAll("_", " ")}</dt><dd className="tnum">{textValue(value)}</dd></div>
          ))}
        </dl>
      )}
      {failureReasons.length > 0 && (
        <section className="result-section" aria-label="Robustness evidence failure reasons">
          <h4>Evidence failure reasons</h4>
          <ul>
            {failureReasons.map((reason) => <li key={reason}>{reason}</li>)}
          </ul>
        </section>
      )}
      {canSubmit && (
        <button type="button" className="button button--primary" disabled={busy || refreshing} onClick={onSubmit}>
          {robustness.status === "not_submitted"
            ? "Submit robustness job"
            : robustness.status === "resumable"
              ? "Resume robustness job"
              : "Retry robustness job"}
        </button>
      )}
      {inFlight && (
        <div role="status" aria-live="polite">
          <progress value={robustness.progress ?? 0} max={100} aria-label="Robustness job progress" />
          <p>{robustness.progress ?? 0}% · {robustness.phase ?? "Waiting"} · job {robustness.job_id}</p>
          <button type="button" className="button button--ghost" disabled={busy || refreshing} onClick={onRefresh}>Refresh job status</button>
        </div>
      )}
      {robustness.status === "stale" && (
        <div className="message-card__actions">
          <button type="button" className="button button--ghost" disabled={busy || refreshing} onClick={onRefresh}>
            Refresh stale robustness evidence
          </button>
          <a className="button button--primary" href={researchHref}>
            Return to Research for current candidate inputs
          </a>
        </div>
      )}
      {robustness.error && <p className="blocker">{robustness.error}</p>}
      {robustness.status === "completed" && (
        <>
          <nav aria-label="Upstream robustness artifact records">
            <ul>
              {(robustness.audit_records ?? []).map((record) => (
                <li key={record.key}>
                  <a href={auditHref(record.key)}>Audit {record.label.toLowerCase()}</a>
                </li>
              ))}
            </ul>
          </nav>
          <p className="result-gate" role="note">
            <strong>{robustness.gate_outcome?.replaceAll("_", " ") ?? "Not evaluated"}</strong>
            <span> gate outcome — non-compensating: every gate below must pass; no score or return offsets a failure.</span>
          </p>
          <dl className="result-card__facts">
            <div><dt>Evidence scope</dt><dd>{textValue(evidenceScope.classification)}</dd></div>
            <div><dt>Final promotion</dt><dd>{backendStatusValue(evidenceScope.final_promotion_status)}</dd></div>
            <div><dt>Unverified sections</dt><dd>{(robustness.unverified_sections ?? []).join(", ") || "None"}</dd></div>
            <div><dt>Populated regime cells</dt><dd>{textValue(robustness.populated_cells)} of {textValue(robustness.total_cells)}</dd></div>
            <div><dt>Proposed-symbol day coverage</dt><dd>{evidencePassOutcome(proposedCoverage.passed)}</dd></div>
            <div><dt>Panel day coverage</dt><dd>{evidencePassOutcome(panelCoverage.passed)}</dd></div>
            <div><dt>Calendar coverage complete</dt><dd>{robustness.calendar_coverage_complete ? "Yes" : "No"}</dd></div>
          </dl>
          <ul className="result-gates" aria-label="Robustness gate matrix">
            {(robustness.gates ?? []).map((gate) => (
              <li key={gate.name} data-gate-status={gate.status}>
                <strong>{gate.label}</strong>
                <span>{GATE_STATUS_LABEL[gate.status]}</span>
                <small>{gate.reason}</small>
                <AuditRecordLink records={auditRecords} recordKey={`gate_${gate.name}`} hrefForKey={auditHref}>
                  Review {gate.label.toLowerCase()} gate evidence
                </AuditRecordLink>
              </li>
            ))}
          </ul>
          <WalkForwardEvidence value={robustness.walk_forward} auditRecords={auditRecords} auditHref={auditHref} />
          <AttributionEvidence value={robustness.attribution ?? {}} auditRecords={auditRecords} auditHref={auditHref} />
          <PanelBreadthEvidence symbols={robustness.panel_symbols ?? []} auditRecords={auditRecords} auditHref={auditHref} />
          <RobustnessAuditEvidence
            concentration={robustness.concentration ?? {}}
            stress={robustness.stress ?? {}}
            invariants={robustness.invariants ?? {}}
            auditRecords={auditRecords}
            auditHref={auditHref}
          />
        </>
      )}
    </section>
  );
}

function EvidenceAuditRecords({
  evidence,
  selectedKey,
}: {
  evidence?: ResearchCandidateEvidence;
  selectedKey?: string;
}) {
  return <ProjectedEvidenceAuditRecords evidence={evidence} selectedKey={selectedKey} />;
}

function CandidateIdentityEvidence({
  evidence,
  error,
}: {
  evidence?: ResearchCandidateEvidence;
  error?: string;
}) {
  if (!evidence) return error ? <EvidenceNotice error={error} /> : null;
  const binding = evidence.binding;
  const rows: Array<[string, string | null | undefined]> = [
    ["Binding status", evidence.binding_status],
    ["Candidate configuration", binding?.candidate_configuration_identity],
    ["Engine configuration", binding?.engine_configuration_identity],
    ["Panel execution", binding?.panel_execution_identity],
    ["Dataset", binding?.dataset_identity],
    ["Range", binding?.range_identity],
    ["Producer", binding?.producer_identity],
    ["Panel cache key", evidence.panel_cache_key],
    ["Robustness job", evidence.robustness.job_id],
    ["Submitted", evidence.robustness.submitted_at],
    ["Last updated", evidence.robustness.updated_at],
    ["Reused from cache", evidence.robustness.cache_hit ? "Yes" : "No"],
    ...Object.entries(evidence.robustness.identities ?? {}).map(([key, value]) => [key.replaceAll("_", " "), value] as [string, string | null | undefined]),
  ];
  return (
    <section className="result-section" aria-labelledby="result-evidence-binding-heading">
      <h4 id="result-evidence-binding-heading">Robustness binding and identities</h4>
      <EvidenceNotice error={error} />
      <dl className="identity-grid">
        {rows.filter(([, value]) => value).map(([label, value]) => (
          <div key={label}><dt>{label}</dt><dd className="tnum">{textValue(value)}</dd></div>
        ))}
      </dl>
    </section>
  );
}

function CompatibilityDimensions({
  comparison,
}: {
  comparison: ResearchSelectedResult["benchmark_comparison"];
}) {
  const entries = Object.entries(comparison.mismatches ?? {});
  return (
    <div className="compatibility" aria-label="Compatibility dimensions">
      <p>{comparison.compatible ? "All declared compatibility dimensions match." : "Excluded from comparison by these dimensions:"}</p>
      {entries.length > 0 && (
        <ul>
          {entries.map(([dimension, reasons]) => (
            <li key={dimension}><strong>{dimension.replaceAll("_", " ")}</strong>: {reasons.join("; ")}</li>
          ))}
        </ul>
      )}
    </div>
  );
}

function ProvenanceDetails({ provenance }: { provenance: ResearchResultProvenance }) {
  const list = (values: string[]) => values.length > 0 ? values.join(", ") : "None recorded";
  return (
    <details className="result-provenance">
      <summary>Provenance and audit state</summary>
      <p>{provenance.computed ? "Computed backend evidence" : "Evidence is not fully computed"} · {provenance.source}</p>
      <dl className="result-card__facts">
        <div><dt>Required sections</dt><dd>{list(provenance.required_sections ?? [])}</dd></div>
        <div><dt>Unverified sections</dt><dd>{list(provenance.unverified_sections ?? [])}</dd></div>
        <div><dt>Schema identity</dt><dd className="tnum">{provenance.schema_identity ?? "Unavailable"}</dd></div>
      </dl>
      {(provenance.limitations ?? []).length > 0 && (
        <details className="result-limitations-disclosure">
          <summary>Recorded limitations · {(provenance.limitations ?? []).length}</summary>
          <ul className="result-limitations__list">
            {(provenance.limitations ?? []).map((value, index) => <li key={`${index}-${value}`}>{value}</li>)}
          </ul>
        </details>
      )}
    </details>
  );
}

function BenchmarkDifferences({
  comparison,
}: {
  comparison: ResearchSelectedResult["benchmark_comparison"];
}) {
  return (
    <ul className="benchmark-differences" aria-label="Compatible benchmark differences">
      {(comparison.differences ?? []).map((difference) => (
        <li key={difference.benchmark_artifact_id}>
          <strong>{difference.display_difference}</strong>
          <span>{difference.benchmark_kind.replaceAll("_", " ")} · {difference.benchmark_artifact_id}</span>
        </li>
      ))}
    </ul>
  );
}

function Metric({ label, value, primary = false }: { label: string; value: string; primary?: boolean }) {
  return (
    <div className={primary ? "metric metric--primary" : "metric"}>
      <dt>{label}</dt>
      <dd className="tnum">{value}</dd>
    </div>
  );
}

function Limitations({ values }: { values: string[] }) {
  if (values.length === 0) return null;
  return (
    <div className="result-limitations" role="note">
      <details>
        <summary>Limitations · {values.length} recorded</summary>
        <p className="muted">Raw backend limitation evidence is preserved below and is collapsed to keep the result scannable.</p>
        <ul>{values.map((value, index) => <li key={`${index}-${value}`}>{value}</li>)}</ul>
      </details>
    </div>
  );
}

function ResultAvailabilitySection({
  state,
}: {
  state: ResearchSelectedResult["section_states"][number] | undefined;
}) {
  if (!state) return null;
  return (
    <section
      id={`result-section-${state.key}`}
      className={`result-section card result-section--${state.status}`}
      aria-labelledby={`result-${state.key}-heading`}
    >
      <h3 id={`result-${state.key}-heading`}>{state.label}</h3>
      <p className="result-section__status">{state.status.replaceAll("_", " ")}</p>
      <p>{state.reason}</p>
    </section>
  );
}

function GridTradeSectionView({
  state,
  loaded,
  loading,
  error,
  expansion,
  onExpand,
  onCollapse,
}: {
  state: ResearchSelectedResult["section_states"][number] | undefined;
  loaded?: ResearchResultSectionResponse;
  loading: boolean;
  error?: string;
  expansion: GridTradeExpansion;
  onExpand: (range: { start: number; end: number }) => void;
  onCollapse: () => void;
}) {
  if (!state) return null;
  const gridLoaded = loaded?.section === "grid_and_trades" ? loaded : undefined;
  return (
    <section
      id={`result-section-${state.key}`}
      className={`result-section result-section--grid card result-section--${state.status}`}
      aria-labelledby={`result-${state.key}-heading`}
    >
      <h3 id={`result-${state.key}-heading`}>{state.label}</h3>
      {loading && <p role="status" className="muted">Loading the canonical grid and trade trace…</p>}
      {error && <p role="alert" className="blocker">{error}</p>}
      {!loading && !error && gridLoaded?.payload.status === "computed" && (
        <GridTradeEvidence section={gridLoaded.payload} expansion={expansion} onExpand={onExpand} onCollapse={onCollapse} />
      )}
      {!loading && !error && gridLoaded?.payload.status === "unavailable" && (
        <p role="status" className="blocker">
          Unavailable: {explainReason(gridLoaded.payload.reason_code, gridLoaded.payload.detail)}
        </p>
      )}
      {!loading && !error && !gridLoaded && <p>{state.reason}</p>}
    </section>
  );
}

function LazyResultSection({
  state,
  loaded,
  loading,
  error,
}: {
  state: ResearchSelectedResult["section_states"][number] | undefined;
  loaded?: ResearchResultSectionResponse;
  loading: boolean;
  error?: string;
}) {
  if (!state) return null;
  return (
    <section
      id={`result-section-${state.key}`}
      className={`result-section card result-section--${state.status}`}
      aria-labelledby={`result-${state.key}-heading`}
    >
      <h3 id={`result-${state.key}-heading`}>{state.label}</h3>
      {loading && <p role="status" className="muted">Loading the {state.label.toLowerCase()} artifact partition…</p>}
      {error && <p role="alert" className="blocker">{error}</p>}
      {!loading && !error && loaded && (
        <>
          <p className="result-section__status">Integrity-checked partition loaded</p>
          <p>{state.reason}</p>
          <p className="muted">This view reads only the selected partition; financial values remain backend-owned.</p>
          <details>
            <summary>Show backend partition data</summary>
            <pre>{JSON.stringify(loaded.payload, null, 2)}</pre>
          </details>
        </>
      )}
      {!loading && !error && !loaded && <p>{state.reason}</p>}
    </section>
  );
}
