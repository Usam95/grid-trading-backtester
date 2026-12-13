import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";

import type {
  ArchiveSyncJob,
  DatasetAnalysisResponse,
  ResearchDataPort,
  ResearchDataWorkspace,
  ResearchProject,
} from "../research/port";
import { isArchiveSyncJobActive } from "../research/jobLifecycle";

type DataRole = "descriptive" | "strict_replay";
type LoadState = "loading" | "ready" | "error";
type BindReview = {
  dataset_identity: string;
  range_identity: string;
  dataset_id: string;
  selected_range_identity: string;
  project_id: string;
  project_revision: number;
  symbol: string;
  start: string;
  end: string;
};

type AnalysisRequestIdentity = {
  generation: number;
  projectId: string;
  symbol: string;
  datasetId: string;
  rangeIdentity: string;
  start: string;
  end: string;
};

function inputDate(value: string): string {
  return value.slice(0, 16);
}

function isoDate(value: string): string {
  return new Date(`${value}:00Z`).toISOString();
}

function inputTimestamp(value: string): number {
  return Date.parse(`${value}:00Z`);
}

function formatDate(value?: string | null): string {
  if (!value) return "Not reported";
  return new Date(value).toLocaleString(undefined, { timeZone: "UTC" });
}

function formatBytes(value: number): string {
  if (value < 1_000_000) return `${Math.round(value / 1_000)} KB`;
  if (value < 1_000_000_000) return `${(value / 1_000_000).toFixed(1)} MB`;
  return `${(value / 1_000_000_000).toFixed(2)} GB`;
}

function stateLabel(state: string): string {
  return {
    available_locally: "Available locally",
    partially_downloaded: "Incomplete local coverage",
    not_downloaded: "Not downloaded",
    blocked: "Blocked",
  }[state] ?? state;
}

function dependencyLabel(dependency: string): string {
  return {
    configuration: "Strategy configuration",
    benchmark: "Benchmark selection",
    search: "Search",
  }[dependency] ?? dependency;
}

function formatList(items: string[]): string {
  if (items.length < 2) return items[0] ?? "";
  if (items.length === 2) return `${items[0]} and ${items[1]}`;
  return `${items.slice(0, -1).join(", ")}, and ${items[items.length - 1]}`;
}

function jobLabel(job: ArchiveSyncJob): string {
  if (job.status === "CANCELLING") return "Cancelling at the next partition boundary";
  if (job.status === "CANCELLED") return "Download cancelled; completed partitions remain available";
  if (job.status === "FAILED") return job.error ?? "Download failed";
  if (job.status === "COMPLETED") return "Download complete";
  return `${job.phase || job.status} · ${job.progress}% complete`;
}

export function DataWorkspace({
  port,
  project,
  onProjectChange,
  onReturnToReview,
  onContinueToResearch,
}: {
  port: ResearchDataPort;
  project: ResearchProject;
  onProjectChange: (project: ResearchProject) => void;
  onReturnToReview?: () => void;
  onContinueToResearch?: () => void;
}) {
  const [workspace, setWorkspace] = useState<ResearchDataWorkspace>();
  const [loadState, setLoadState] = useState<LoadState>("loading");
  const [loadError, setLoadError] = useState<string>();
  const [symbol, setSymbol] = useState("");
  const [filter, setFilter] = useState("");
  const [role, setRole] = useState<DataRole>("descriptive");
  const [rangeIdentity, setRangeIdentity] = useState("");
  const [start, setStart] = useState("");
  const [end, setEnd] = useState("");
  const [busy, setBusy] = useState(false);
  const [actionError, setActionError] = useState<string>();
  const [acquisitionPreview, setAcquisitionPreview] = useState(false);
  const [analysis, setAnalysis] = useState<DatasetAnalysisResponse>();
  const [analysisState, setAnalysisState] = useState<"idle" | "busy">("idle");
  const [confirmBind, setConfirmBind] = useState(false);
  const [reviewingBind, setReviewingBind] = useState(false);
  const [bindStatus, setBindStatus] = useState<string>();
  const [bindReview, setBindReview] = useState<BindReview>();
  const loadGeneration = useRef(0);
  const analysisGeneration = useRef(0);
  const latestProjectId = useRef(project.id);
  const latestSymbol = useRef(symbol);
  const workspaceRef = useRef(workspace);
  const roleProjectId = useRef<string | undefined>(undefined);

  useLayoutEffect(() => {
    latestProjectId.current = project.id;
    latestSymbol.current = "";
    loadGeneration.current += 1;
  }, [project.id]);

  const load = useCallback(async (requestedSymbol?: string) => {
    const request = {
      generation: ++loadGeneration.current,
      projectId: project.id,
      symbol: requestedSymbol,
    };
    const isCurrentRequest = () =>
      request.generation === loadGeneration.current &&
      request.projectId === latestProjectId.current &&
      (!request.symbol || request.symbol === latestSymbol.current);
    setLoadError(undefined);
    try {
      const result = await port.loadDataWorkspace(request.projectId, request.symbol);
      if (!isCurrentRequest()) return;
      if (result.project.id !== request.projectId) {
        setLoadState(workspaceRef.current?.project.id === request.projectId ? "ready" : "error");
        setLoadError("The data workspace response does not match the selected project.");
        return;
      }
      if (request.symbol && !result.symbols.some((item) => item.symbol === request.symbol)) {
        setLoadState(workspaceRef.current?.project.id === request.projectId ? "ready" : "error");
        setLoadError(`The data workspace response does not include ${request.symbol}.`);
        return;
      }
      const hasCurrentProjectWorkspace = workspaceRef.current?.project.id === request.projectId;
      const nextSymbol = request.symbol ??
        (hasCurrentProjectWorkspace && latestSymbol.current && result.symbols.some((item) => item.symbol === latestSymbol.current)
          ? latestSymbol.current
          : result.selection?.symbol ?? result.symbols[0]?.symbol ?? "");
      latestSymbol.current = nextSymbol;
      workspaceRef.current = result;
      setWorkspace(result);
      setLoadState("ready");
      if (result.project.revision !== project.revision) onProjectChange(result.project);
      setSymbol(nextSymbol);
      if (roleProjectId.current !== request.projectId) {
        roleProjectId.current = request.projectId;
        setRole(result.selection?.role === "strict_replay" ? "strict_replay" : "descriptive");
      }
    } catch (reason) {
      if (!isCurrentRequest()) return;
      setLoadState(workspaceRef.current?.project.id === request.projectId ? "ready" : "error");
      setLoadError(reason instanceof Error ? reason.message : "Could not load the data workspace.");
    }
  }, [onProjectChange, port, project.id, project.revision]);

  useEffect(() => {
    void load();
  }, [load]);

  const currentWorkspace = workspace?.project.id === project.id ? workspace : undefined;
  const selectedDataset = currentWorkspace?.datasets.find((item) => item.symbol === symbol);
  const selectedSymbol = currentWorkspace?.symbols.find((item) => item.symbol === symbol);
  const ranges = useMemo(
    () => (role === "strict_replay" ? selectedDataset?.verified_ranges : selectedDataset?.analysis_ranges) ?? [],
    [role, selectedDataset],
  );
  const bound = currentWorkspace?.selection;
  const boundRange = bound?.symbol === symbol && bound.role === role
    ? ranges.find((item) =>
        Date.parse(item.start) <= Date.parse(bound.requested_start) &&
        Date.parse(item.end) >= Date.parse(bound.requested_end))
    : undefined;
  const activeRange = ranges.find((item) => item.identity === rangeIdentity) ?? boundRange ?? ranges[0];
  const suggestions = (currentWorkspace?.replay_range_suggestions ?? []).filter((item) => item.symbol === symbol);
  const pendingSuggestion = useRef<(typeof suggestions)[number]>(undefined);
  const matchesBoundRange = bound?.symbol === symbol && bound.role === role &&
    Boolean(bound.requested_start && bound.requested_end) &&
    start === inputDate(bound.requested_start) && end === inputDate(bound.requested_end);
  const unchangedRecoveryRange = Boolean(onReturnToReview && matchesBoundRange);
  const selectionLocked = confirmBind || reviewingBind;
  const analysisIdentity = useRef<Omit<AnalysisRequestIdentity, "generation"> | undefined>(undefined);
  useLayoutEffect(() => {
    analysisIdentity.current = selectedDataset && activeRange
      ? {
          projectId: project.id,
          symbol,
          datasetId: selectedDataset.dataset_id,
          rangeIdentity: activeRange.identity,
          start,
          end,
        }
      : undefined;
    analysisGeneration.current += 1;
  }, [project.id, symbol, selectedDataset?.dataset_id, activeRange?.identity, start, end]);

  useEffect(() => {
    analysisGeneration.current += 1;
    setAnalysis(undefined);
    setAnalysisState("idle");
  }, [project.id, symbol, selectedDataset?.dataset_id, activeRange?.identity, start, end]);

  useEffect(() => {
    const suggested = pendingSuggestion.current;
    pendingSuggestion.current = undefined;
    if (!activeRange) {
      setRangeIdentity("");
      setStart("");
      setEnd("");
      return;
    }
    setRangeIdentity(activeRange.identity);
    if (suggested?.verified_range_identity === activeRange.identity && suggested.symbol === symbol) {
      setStart(inputDate(suggested.start));
      setEnd(inputDate(suggested.end_exclusive));
      return;
    }
    const bound = currentWorkspace?.selection;
    const preserveBound = bound?.symbol === symbol && bound.role === role &&
      Date.parse(bound.requested_start) >= Date.parse(activeRange.start) &&
      Date.parse(bound.requested_end) <= Date.parse(activeRange.end);
    setStart(inputDate(preserveBound ? bound.requested_start : activeRange.start));
    setEnd(inputDate(preserveBound ? bound.requested_end : activeRange.end));
  }, [activeRange?.identity, activeRange?.start, activeRange?.end]);

  const filteredSymbols = (workspace?.symbols ?? []).filter((item) =>
    `${item.symbol} ${item.quote_asset}`.toLowerCase().includes(filter.trim().toLowerCase()),
  );
  const localRange = selectedDataset?.local_coverage;
  const strictBlockedReason =
    selectedDataset?.blocking_reasons[0] ??
    selectedDataset?.quality_findings[0] ??
    (selectedSymbol?.state !== "available_locally"
      ? `Strict replay is not admitted while ${stateLabel(selectedSymbol?.state ?? "unknown").toLowerCase()}.`
      : "Choose a backend-verified continuous range for strict replay.");
  const analysisBlockedReason =
    selectedDataset?.blocking_reasons[0] ??
    selectedDataset?.quality_findings[0] ??
    (selectedSymbol?.state === "not_downloaded"
      ? `No local history for ${symbol}. Download available history to inspect and use this symbol.`
      : "The backend did not report an admissible analysis range for this symbol.");
  const validDates = Boolean(
    activeRange &&
      start &&
      end &&
      inputTimestamp(start) >= Date.parse(activeRange.start) &&
      inputTimestamp(end) <= Date.parse(activeRange.end) &&
      inputTimestamp(start) < inputTimestamp(end),
  );
  const strictReady = Boolean(
    role === "strict_replay" &&
      selectedSymbol?.strict_replay_readiness === "ready" &&
      activeRange &&
      validDates,
  );
  const activeJob = currentWorkspace?.acquisitions.find(
    (job) => (job.symbol === symbol || (job.scope === "all" && !job.symbol)) && isArchiveSyncJobActive(job.status),
  );
  const matchingJob = currentWorkspace?.acquisitions.find((job) => job.symbol === symbol || (job.scope === "all" && !job.symbol));
  const partitionChecksums = selectedDataset?.partition_checksums ?? [];

  useEffect(() => {
    if (!activeJob) return;
    const timer = window.setInterval(() => void load(symbol), 2_000);
    return () => window.clearInterval(timer);
  }, [activeJob?.id, activeJob?.status, load, symbol]);

  const chooseSymbol = (next: string) => {
    latestSymbol.current = next;
    setSymbol(next);
    setActionError(undefined);
    setAnalysis(undefined);
    setAcquisitionPreview(false);
    void load(next);
  };

  const startAcquisition = async () => {
    if (!symbol) return;
    setBusy(true);
    setActionError(undefined);
    try {
      await port.startOrReuseAcquisition(symbol);
      setAcquisitionPreview(false);
      await load();
    } catch (reason) {
      setActionError(reason instanceof Error ? reason.message : "Could not start the download.");
    } finally {
      setBusy(false);
    }
  };

  const cancelAcquisition = async () => {
    if (!activeJob) return;
    setBusy(true);
    setActionError(undefined);
    try {
      await port.cancelAcquisition(activeJob.id);
      await load();
    } catch (reason) {
      setActionError(reason instanceof Error ? reason.message : "Could not cancel the download.");
    } finally {
      setBusy(false);
    }
  };

  const analyze = async () => {
    const identity = analysisIdentity.current;
    if (!selectedDataset || !activeRange || !validDates || !identity) return;
    const request: AnalysisRequestIdentity = {
      ...identity,
      generation: ++analysisGeneration.current,
    };
    const isCurrentRequest = () => {
      const current = analysisIdentity.current;
      return request.generation === analysisGeneration.current &&
        current?.projectId === request.projectId &&
        current.symbol === request.symbol &&
        current.datasetId === request.datasetId &&
        current.rangeIdentity === request.rangeIdentity &&
        current.start === request.start &&
        current.end === request.end;
    };
    setAnalysisState("busy");
    setAnalysis(undefined);
    setActionError(undefined);
    try {
      const result = await port.analyzeRange(request.datasetId, {
        start: isoDate(request.start),
        end: isoDate(request.end),
        max_points: 2000,
        profile: "descriptive.v1",
        range_identity: request.rangeIdentity,
      });
      if (!isCurrentRequest()) return;
      if (result.dataset.dataset_id !== request.datasetId || result.range?.identity !== request.rangeIdentity) {
        setActionError("The analysis response did not match the selected dataset and range.");
        return;
      }
      setAnalysis(result);
    } catch (reason) {
      if (!isCurrentRequest()) return;
      setActionError(reason instanceof Error ? reason.message : "Could not analyze this range.");
    } finally {
      if (isCurrentRequest()) setAnalysisState("idle");
    }
  };

  const bind = async () => {
    if (!bindReview) return;
    if (project.id !== bindReview.project_id || project.revision !== bindReview.project_revision) {
      setActionError("The project changed while you reviewed this selection. Review the current data before binding.");
      setConfirmBind(false);
      setBindReview(undefined);
      await load();
      return;
    }
    const matchesReviewedSelection = Boolean(
      selectedDataset && activeRange && strictReady && start && end &&
      selectedDataset.dataset_id === bindReview.dataset_id &&
      activeRange.identity === bindReview.selected_range_identity &&
      symbol === bindReview.symbol &&
      isoDate(start) === bindReview.start &&
      isoDate(end) === bindReview.end,
    );
    if (!matchesReviewedSelection) {
      setActionError("The reviewed selection changed. Review it again before binding.");
      setConfirmBind(false);
      setBindReview(undefined);
      return;
    }
    setBusy(true);
    setActionError(undefined);
    setBindStatus(undefined);
    try {
      const result = await port.bindDataSelection(bindReview.project_id, {
        expected_revision: bindReview.project_revision,
        symbol: bindReview.symbol,
        role: "strict_replay",
        dataset_identity: bindReview.dataset_identity,
        range_identity: bindReview.range_identity,
        start: bindReview.start,
        end: bindReview.end,
      });
      onProjectChange(result.project);
      setWorkspace((current) => (current ? { ...current, project: result.project, selection: result.selection } : current));
      setConfirmBind(false);
      setBindReview(undefined);
      setBindStatus(result.staled_dependencies.length
        ? `Detached references: ${formatList(result.staled_dependencies.map(dependencyLabel))}. Their immutable records remain available.`
        : "No references were detached. Existing immutable records remain available.");
    } catch (reason) {
      setActionError(reason instanceof Error ? reason.message : "The data selection was rejected.");
      setConfirmBind(false);
      setBindReview(undefined);
      await load();
    } finally {
      setBusy(false);
    }
  };

  const projectReferences = project.references;
  const referencesToDetach = projectReferences?.data
    ? (["configuration", "benchmark", "search"] as const)
      .filter((reference) => Boolean(projectReferences[reference]))
    : [];
  const requestBind = async () => {
    if (!selectedDataset || !activeRange || !strictReady || unchangedRecoveryRange) return;
    setBindStatus(undefined);
    setBusy(true);
    setReviewingBind(true);
    setActionError(undefined);
    const reviewedSymbol = symbol;
    const reviewedStart = isoDate(start);
    const reviewedEnd = isoDate(end);
    const reviewedDatasetId = selectedDataset.dataset_id;
    const selectedRangeIdentity = activeRange.identity;
    const reviewedProjectId = project.id;
    const reviewedProjectRevision = project.revision;
    try {
      const resolved = await port.resolveDataSelection({
        symbol: reviewedSymbol,
        strict_replay: true,
        start: reviewedStart,
        end: reviewedEnd,
      });
      setBindReview({
        dataset_identity: resolved.dataset_identity,
        range_identity: resolved.range_identity,
        dataset_id: reviewedDatasetId,
        selected_range_identity: selectedRangeIdentity,
        project_id: reviewedProjectId,
        project_revision: reviewedProjectRevision,
        symbol: reviewedSymbol,
        start: reviewedStart,
        end: reviewedEnd,
      });
      setConfirmBind(true);
    } catch (reason) {
      setActionError(reason instanceof Error ? reason.message : "Could not review this data selection.");
    } finally {
      setReviewingBind(false);
      setBusy(false);
    }
  };

  if (!currentWorkspace && loadState !== "error") {
    return <section className="card data-screen" aria-busy="true"><p className="muted" role="status">Loading backend data inventory…</p></section>;
  }
  if (!currentWorkspace) {
    return (
      <section className="card data-screen" aria-labelledby="data-heading">
        <h2 id="data-heading">Data</h2>
        <p className="inline-error" role="alert">{loadError ?? "The data workspace is unavailable."}</p>
        <button type="button" className="button button--primary" onClick={() => void load()}>Refresh data</button>
      </section>
    );
  }

  return (
    <section className="data-screen" aria-labelledby="data-heading">
      <div className="page-head data-screen__head">
        <div>
          <p className="eyebrow">Production archive · Binance Spot EUR · 1-minute candles</p>
          <h2 id="data-heading">Choose symbol</h2>
          <p className="page-head__lede">Select backend-listed market data for this project. Browsing does not change project state.</p>
        </div>
        <button type="button" className="button button--ghost" disabled={selectionLocked} onClick={() => void load()}>Refresh data</button>
      </div>
      {loadError && <p className="inline-error" role="alert">Data refresh failed: {loadError}. Showing the last loaded data workspace.</p>}

      <div className="data-layout">
        <div className="data-main">
          <section className="card" aria-labelledby="symbol-heading">
            <h3 id="symbol-heading">Choose symbol</h3>
            <div className="field">
              <label htmlFor="symbol-filter">Filter symbols</label>
              <input id="symbol-filter" value={filter} onChange={(event) => setFilter(event.currentTarget.value)} placeholder="Search symbol or quote asset" disabled={selectionLocked} />
            </div>
            <div className="symbol-list" aria-label="Backend-listed symbols">
              {filteredSymbols.length === 0 && <p className="muted">No symbols match this filter.</p>}
              {filteredSymbols.map((item) => (
                <button
                  type="button"
                  disabled={selectionLocked}
                  id={`symbol-${item.symbol}`}
                  aria-pressed={item.symbol === symbol}
                  className={`symbol-option${item.symbol === symbol ? " is-selected" : ""}`}
                  key={item.symbol}
                  onClick={() => chooseSymbol(item.symbol)}
                >
                  <span><strong>{item.symbol}</strong><small>{item.quote_asset} · {item.interval}</small></span>
                  <span className="symbol-option__state">{stateLabel(item.state)}</span>
                </button>
              ))}
            </div>
          </section>

          {selectedDataset && selectedSymbol ? (
            <section className="card data-details" aria-labelledby="coverage-heading">
              <div className="section-heading">
                <div><h3 id="coverage-heading">{symbol} coverage</h3><p className="muted">{selectedDataset.interval} · {selectedDataset.quote_asset}</p></div>
              </div>
              <div className="coverage-grid">
                <div><span className="data-label">Archive files</span><strong>{selectedDataset.pending_partition_months.length ? `${selectedDataset.pending_partition_months.length} months pending` : selectedDataset.partition_count > 0 ? "No months pending" : "No local files"}</strong></div>
                <div><span className="data-label">Gaps in history</span><strong>{selectedDataset.validation.gaps.toLocaleString()}</strong></div>
                <div><span className="data-label">Official availability</span><strong>{formatDate(selectedDataset.coverage.first_date)} – {formatDate(selectedDataset.coverage.last_date)}</strong></div>
                <div><span className="data-label">Local analysis coverage</span><strong>{localRange ? `${formatDate(localRange.first_date)} – ${formatDate(localRange.last_date)}` : "None reported"}</strong></div>
                <div><span className="data-label">Analysis ranges</span><strong>{selectedDataset.analysis_ranges.length || "None"}</strong></div>
                <div><span className="data-label">Strict replay ranges</span><strong>{selectedDataset.verified_ranges.length || "None"}</strong></div>
              </div>

              {selectedSymbol.state === "partially_downloaded" && selectedDataset.pending_partition_months.length === 0 && selectedDataset.verified_ranges.length > 0 && (
                <p className="bound-note">Verified replay ranges are available. Choose one below to replay continuously.</p>
              )}
              {(selectedSymbol.state === "not_downloaded" || selectedSymbol.state === "blocked" || selectedDataset.pending_partition_months.length > 0) && !activeJob && (
                <div className="context-action">
                  <div><strong>{selectedSymbol.state === "partially_downloaded" || selectedSymbol.state === "blocked" ? "Repair missing data" : "Download available history"}</strong><p>{selectedSymbol.state === "not_downloaded" ? `No local history for ${symbol}. Download available history to inspect and use this symbol.` : "Review the affected partitions before downloading. You can already use any verified ranges shown below."}</p></div>
                  <button type="button" className="button button--primary" onClick={() => setAcquisitionPreview(true)}>{selectedSymbol.state === "partially_downloaded" || selectedSymbol.state === "blocked" ? "Repair missing data" : "Download available history"}</button>
                </div>
              )}
              {(activeJob || matchingJob?.status === "CANCELLED" || matchingJob?.status === "FAILED") && (
                <div className="job-callout" role="status" aria-live="polite">
                  <div><strong>Download status</strong><p>{activeJob ? jobLabel(activeJob) : matchingJob ? jobLabel(matchingJob) : ""}</p></div>
                  {activeJob && <><progress max="100" value={activeJob.progress} aria-label={`Download progress ${activeJob.progress}%`} /><button type="button" className="button button--ghost" disabled={busy || activeJob.status === "CANCELLING"} onClick={() => void cancelAcquisition()}>Cancel download</button></>}
                </div>
              )}
              {acquisitionPreview && (
                <div className="estimate-panel" aria-labelledby="estimate-heading">
                  <h4 id="estimate-heading">Review download estimate</h4>
                  <p>This backend estimate covers the selected symbol only. Existing active work is reused.</p>
                  <dl className="kv"><div><dt>Estimated download</dt><dd>{formatBytes(selectedDataset.estimated_download_bytes)}</dd></div><div><dt>Additional storage</dt><dd>{formatBytes(selectedDataset.estimated_additional_storage_bytes)}</dd></div><div><dt>Affected partitions</dt><dd>{selectedDataset.pending_partition_months.length ? selectedDataset.pending_partition_months.join(", ") : "None reported"}</dd></div></dl>
                  <div className="estimate-panel__actions"><button type="button" className="button button--primary" disabled={busy} onClick={() => void startAcquisition()}>{busy ? "Starting…" : "Start download"}</button><button type="button" className="button button--ghost" onClick={() => setAcquisitionPreview(false)}>Keep current data</button></div>
                </div>
              )}
              <details className="provenance-details">
                <summary>Review data quality and provenance</summary>
                <dl className="kv">
                  <div><dt>Rows</dt><dd>{selectedDataset.validation.rows.toLocaleString()}</dd></div>
                  <div><dt>Partitions</dt><dd>{selectedDataset.validation.verified_partitions} verified / {selectedDataset.validation.total_partitions} total</dd></div>
                  <div><dt>Gaps</dt><dd>{selectedDataset.validation.gaps}</dd></div>
                  <div><dt>Duplicates</dt><dd>{selectedDataset.validation.duplicates}</dd></div>
                  <div><dt>Excluded invalid rows</dt><dd>{selectedDataset.validation.invalid_records}</dd></div>
                  <div><dt>Stored bytes</dt><dd>{formatBytes(selectedDataset.stored_bytes)}</dd></div>
                  <div><dt>Freshness</dt><dd>{formatDate(selectedDataset.freshness)}</dd></div>
                  <div><dt>Archive identity</dt><dd className="tnum">{selectedDataset.archive_id}</dd></div>
                  <div><dt>Dataset identity</dt><dd className="tnum">{selectedDataset.dataset_id}</dd></div>
                  <div><dt>Partition identities</dt><dd>{selectedDataset.partition_identities.length}</dd></div>
                  <div><dt>Partition checksums</dt><dd>{partitionChecksums.length ? <><span>{partitionChecksums.length} recorded</span><ul className="checksum-list">{partitionChecksums.map((checksum) => <li key={checksum}><code>{checksum}</code></li>)}</ul></> : "Not reported"}</dd></div>
                </dl>
                {(selectedDataset.quality_findings.length > 0 || selectedDataset.blocking_reasons.length > 0) && <ul className="finding-list">{[...selectedDataset.blocking_reasons, ...selectedDataset.quality_findings].map((finding) => <li key={finding}>{finding}</li>)}</ul>}
              </details>
            </section>
          ) : (
            <section className="card"><p className="muted">Choose a symbol to see backend availability and ranges.</p></section>
          )}

          {selectedDataset && (
            <section className="card range-card" aria-labelledby="range-heading">
              <h3 id="range-heading" tabIndex={onReturnToReview ? -1 : undefined} ref={onReturnToReview ? focusRangeHeading : undefined}>{onReturnToReview ? "Edit the replay range" : "Choose intended use and range"}</h3>
              {onReturnToReview && <p>Use a suggested development range or enter your own dates, then bind the range. Changing it may require saving the strategy and benchmarks again.</p>}
              <fieldset className="role-choice"><legend>Intended use</legend><label><input type="radio" name="data-role" checked={role === "descriptive"} onChange={() => setRole("descriptive")} disabled={selectionLocked} /> Analyze data</label><label><input type="radio" name="data-role" checked={role === "strict_replay"} onChange={() => setRole("strict_replay")} disabled={selectionLocked} /> Use for strict replay</label></fieldset>
              {role === "strict_replay" && currentWorkspace?.selected_replay_bar_limit != null && (
                <div className="range-guidance">
                  <h4>Suggested replay ranges</h4>
                  {suggestions.length ? (
                    <ul>
                      {suggestions.map((item) => (
                        <li key={item.kind}>
                          <button type="button" className="button button--ghost" disabled={selectionLocked} onClick={() => {
                            if (activeRange?.identity !== item.verified_range_identity) pendingSuggestion.current = item;
                            setRangeIdentity(item.verified_range_identity);
                            setStart(inputDate(item.start));
                            setEnd(inputDate(item.end_exclusive));
                          }}>{item.kind === "recent" ? "Use recent verified range" : "Use longest suggested range"}</button>
                          <span>{formatDate(item.start)} to {formatDate(item.end_exclusive)} UTC · {item.bars.toLocaleString()} bars</span>
                        </li>
                      ))}
                    </ul>
                  ) : <p>No continuous verified range is available inside the development period for this symbol.</p>}
                  <p className="muted">These ranges pass the data and single-run length checks. Studio checks the strategy, benchmarks, and workstation qualification separately.</p>
                  <details>
                    <summary>Why is there a range limit?</summary>
                    <p>The historical capacity measurement covered up to {currentWorkspace.selected_replay_bar_limit.toLocaleString()} one-minute bars for one backtest (365 days). Parameter search has a separate {currentWorkspace.parameter_search_bar_limit?.toLocaleString()}-bar limit. The current build still needs matching workstation qualification.</p>
                  </details>
                </div>
              )}
              <div className="field"><label htmlFor="range-identity">Backend-reported range</label><select id="range-identity" value={activeRange?.identity ?? ""} onChange={(event) => setRangeIdentity(event.currentTarget.value)} disabled={!ranges.length || selectionLocked}><option value="">No admissible range reported</option>{ranges.map((range) => <option value={range.identity} key={range.identity}>{formatDate(range.start)} – {formatDate(range.end)}</option>)}</select></div>
              <div className="control-row">
                <div className="field">
                  <label htmlFor="range-start">Start</label>
                  <input id="range-start" type="datetime-local" value={start}
                    min={activeRange ? inputDate(activeRange.start) : undefined}
                    max={activeRange ? inputDate(activeRange.end) : undefined}
                    onInput={(event) => setStart(event.currentTarget.value)}
                    onChange={(event) => setStart(event.currentTarget.value)}
                    disabled={selectionLocked} />
                </div>
                <div className="field">
                  <label htmlFor="range-end">End</label>
                  <input id="range-end" type="datetime-local" value={end}
                    min={activeRange ? inputDate(activeRange.start) : undefined}
                    max={activeRange ? inputDate(activeRange.end) : undefined}
                    onInput={(event) => setEnd(event.currentTarget.value)}
                    onChange={(event) => setEnd(event.currentTarget.value)}
                    disabled={selectionLocked} />
                </div>
              </div>
              <p className="muted range-time-note">Range times are shown and submitted in UTC.</p>
              {unchangedRecoveryRange && <p className="muted">Change the start or end time to review a different range.</p>}
              {!validDates && activeRange && <p className="inline-error" role="alert">Start and end must stay inside the selected backend range.</p>}
              {role === "strict_replay" && !strictReady && <p className="blocker" role="note"><strong>Strict replay blocked:</strong> {strictBlockedReason}</p>}
              {role === "descriptive" && selectedSymbol?.analysis_readiness !== "ready" && <p className="blocker" role="note"><strong>Analysis blocked:</strong> {analysisBlockedReason}</p>}
              {role === "descriptive" && selectedSymbol?.analysis_readiness === "ready" && selectedSymbol.strict_replay_readiness !== "ready" && <p className="blocker" role="note">This range contains gaps and can be analyzed, but it cannot be used for strict replay. Choose a verified range or repair the missing data.</p>}
              <div className="range-actions">
                {role === "descriptive" ? <button type="button" className="button button--primary" disabled={!validDates || analysisState === "busy"} onClick={() => void analyze()}>{analysisState === "busy" ? "Analyzing…" : "Analyze selected range"}</button> : <button type="button" className="button button--primary" disabled={!strictReady || busy || confirmBind || unchangedRecoveryRange} onClick={requestBind}>{busy ? (confirmBind ? "Attaching…" : "Reviewing…") : "Use in Research"}</button>}
              </div>
              {confirmBind && bindReview && <div className="estimate-panel" role="group" aria-labelledby="bind-confirm-heading"><h4 id="bind-confirm-heading">Review data selection</h4><p>Symbol: {bindReview.symbol}</p><p>Dataset identity: <code>{bindReview.dataset_identity}</code></p><p>Range: {formatDate(bindReview.start)} – {formatDate(bindReview.end)}</p><p>Range identity: <code>{bindReview.range_identity}</code></p>{referencesToDetach.length > 0 && <p>Binding this data will detach these references: {formatList(referencesToDetach.map(dependencyLabel))}. Their immutable records remain available.</p>}<div className="estimate-panel__actions"><button type="button" className="button button--primary" disabled={busy} onClick={() => void bind()}>Confirm and bind</button><button type="button" className="button button--ghost" disabled={busy} onClick={() => { setConfirmBind(false); setBindReview(undefined); }}>Cancel</button></div></div>}
              {analysis && <AnalysisResult result={analysis} />}
            </section>
          )}
          {actionError && <p className="inline-error" role="alert">{actionError}</p>}
          <p className="bound-note" role="status" aria-live="polite" aria-label="Data selection status">{bindStatus ?? ""}</p>
          {onReturnToReview && bindStatus && <button type="button" className="button button--primary" onClick={onReturnToReview}>Continue to run review</button>}
          {!onReturnToReview && onContinueToResearch && matchesBoundRange && role === "strict_replay" && !selectionLocked && (
            <div className="workflow-next">
              <p><strong>Replay range saved.</strong> {project.references?.configuration ? "Continue with your saved strategy." : "Next, configure the strategy that will trade this range."}</p>
              <button type="button" className="button button--primary" onClick={onContinueToResearch}>Continue to Research</button>
            </div>
          )}
        </div>

        <SelectionSummary workspace={currentWorkspace} dataset={selectedDataset} selectedSymbol={selectedSymbol} symbol={symbol} role={role} range={activeRange} strictReady={strictReady} blocker={role === "descriptive" ? analysisBlockedReason : strictBlockedReason} />
      </div>
    </section>
  );
}

function focusRangeHeading(heading: HTMLHeadingElement | null) {
  heading?.focus();
}

function SelectionSummary({ workspace, dataset, selectedSymbol, symbol, role, range, strictReady, blocker }: { workspace: ResearchDataWorkspace; dataset?: ResearchDataWorkspace["datasets"][number]; selectedSymbol?: ResearchDataWorkspace["symbols"][number]; symbol: string; role: DataRole; range?: ResearchDataWorkspace["datasets"][number]["verified_ranges"][number]; strictReady: boolean; blocker: string }) {
  const descriptiveBlocked = selectedSymbol?.analysis_readiness !== "ready";
  const selectedRange = range ? `${formatDate(range.start)} – ${formatDate(range.end)}` : "None";
  return <aside className="card selection-summary" aria-labelledby="selection-summary-heading"><p className="eyebrow">Project data</p><h3 id="selection-summary-heading">Selection summary</h3><dl className="kv"><div><dt>Symbol</dt><dd>{symbol || "None selected"}</dd></div><div><dt>Interval</dt><dd>{dataset?.interval ?? "Not selected"}</dd></div><div><dt>Selected range</dt><dd className="tnum">{selectedRange}</dd></div><div><dt>Intended use</dt><dd>{role === "strict_replay" ? "Strict replay" : "Analysis"}</dd></div><div><dt>Analysis readiness</dt><dd>{selectedSymbol?.analysis_readiness ?? "Not reported"}</dd></div><div><dt>Strict replay</dt><dd>{selectedSymbol?.strict_replay_readiness ?? "Not reported"}</dd></div></dl>{range && <details className="selection-summary__identity"><summary>Backend range identity</summary><code>{range.identity}</code></details>}{role === "strict_replay" && !strictReady && <p className="blocker"><strong>Blocker:</strong> {blocker}</p>}{role === "descriptive" && descriptiveBlocked && <p className="blocker"><strong>Analysis blocked:</strong> {blocker}</p>}<p className="selection-summary__note">Changing this browser selection does not bind it. Use the explicit action after reviewing the backend range.</p>{workspace.selection && <p className="bound-note" role="status">Bound selection: {workspace.selection.selection_id} · revision {workspace.selection.project_revision}</p>}</aside>;
}

function AnalysisResult({ result }: { result: DatasetAnalysisResponse }) {
  if (result.status === "blocked") return <div className="analysis-result blocker" role="status"><strong>Analysis blocked</strong><p>{result.failure_reasons.join(" ") || "The backend did not admit this analysis."}</p></div>;
  const downsamplingMethod = result.downsampling_method;
  const statistics = result.analysis?.statistics;
  const formatPrice = (value: number) => new Intl.NumberFormat(undefined, { maximumFractionDigits: 8 }).format(value);
  const outOfOrder = result.quality?.out_of_order;
  return (
    <div className="analysis-result" role="status">
      <strong>Analysis {result.status}</strong>
      <p>{result.returned_points} of {result.source_rows} source rows returned{result.downsampled ? ` after backend downsampling${downsamplingMethod ? ` (${downsamplingMethod})` : ""}` : ""}. Coverage: {result.coverage ? `${formatDate(result.coverage.start)} – ${formatDate(result.coverage.end)}` : "not reported"}.</p>
      {statistics && (
        <section aria-labelledby="data-analysis-summary-heading">
          <h4 id="data-analysis-summary-heading">Descriptive price summary</h4>
          <dl className="kv">
            <div><dt>Latest close</dt><dd>{formatPrice(statistics.close)} {result.dataset.quote_asset}</dd></div>
            <div><dt>Observed high</dt><dd>{formatPrice(statistics.high)} {result.dataset.quote_asset}</dd></div>
            <div><dt>Observed low</dt><dd>{formatPrice(statistics.low)} {result.dataset.quote_asset}</dd></div>
            <div><dt>Observations</dt><dd>{statistics.observations.toLocaleString()}</dd></div>
          </dl>
        </section>
      )}
      <p>Out-of-order source records: {outOfOrder ?? "Not measured"}</p>
    </div>
  );
}
