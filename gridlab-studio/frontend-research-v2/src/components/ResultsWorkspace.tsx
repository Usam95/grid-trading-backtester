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
} from "../research/port";
import {
  DEFAULT_RESULTS_QUERY,
  filterAndSortResults,
  type ResultsQuery,
} from "../research/results";
import {
  projectHref,
  type ResultSectionKey,
  type ResultSelectionRoute,
} from "../routing";

type LoadState = "loading" | "ready" | "error";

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

function errorMessage(reason: unknown, fallback: string): string {
  return reason instanceof Error && reason.message ? reason.message : fallback;
}

export function ResultsWorkspace({
  port,
  project,
  selection,
  section,
  onResultsAvailable,
}: {
  port: ResearchResultsPort;
  project: ResearchProject;
  selection?: ResultSelectionRoute;
  section?: ResultSectionKey;
  onResultsAvailable?: () => void;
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
  const [evidenceBusy, setEvidenceBusy] = useState(false);
  const [evidenceReload, setEvidenceReload] = useState(0);
  const requestGeneration = useRef(0);
  const sectionCache = useRef(new Map<string, ResearchResultSectionResponse>());
  // The selected result is compact metadata. Heavy partitions are requested
  // only for the active section and remain cached by immutable result identity.
  const selectionKey = selection
    ? selection.kind === "search_candidate"
      ? `search:${selection.jobId}:${selection.ordinal}:${selection.resultId}`
      : `benchmark:${selection.jobId}:${selection.artifactId}`
    : undefined;

  const loadCatalogue = useCallback(async () => {
    const generation = ++requestGeneration.current;
    setState("loading");
    setError(undefined);
    try {
      const value = await port.loadResultsCatalogue(project.id);
      if (generation !== requestGeneration.current) return;
      setCatalogue(value);
      setSelected(undefined);
      if (value.items?.length) onResultsAvailable?.();
      setState("ready");
    } catch (reason) {
      if (generation !== requestGeneration.current) return;
      setError(errorMessage(reason, "Unable to load this project's Results catalogue."));
      setState("error");
    }
  }, [onResultsAvailable, port, project.id]);

  const loadExactResult = useCallback(async () => {
    if (!selection) return;
    const generation = ++requestGeneration.current;
    setState("loading");
    setError(undefined);
    setCatalogue(undefined);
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
      if (generation !== requestGeneration.current) return;
      setSelected(value);
      onResultsAvailable?.();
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
    else void loadCatalogue();
  }, [selectionKey, loadExactResult, loadCatalogue]);

  const activeSection = section ?? "overview";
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
    void port.getSearchResultSection(
      project.id,
      selection.jobId,
      selection.ordinal,
      selection.resultId,
      activeSection,
    ).then((value) => {
      if (cancelled) return;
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
  const EVIDENCE_SECTIONS = ["regimes_and_adaptation", "robustness", "evidence_and_audit", "compare"];
  const needsEvidence = Boolean(searchSelection && selected && EVIDENCE_SECTIONS.includes(activeSection));
  const evidenceStatus = evidence?.robustness.status;
  useEffect(() => {
    if (!needsEvidence || !searchSelection) {
      setEvidence(undefined);
      setEvidenceError(undefined);
      return;
    }
    let cancelled = false;
    setEvidenceError(undefined);
    void port.getCandidateEvidence(
      project.id,
      searchSelection.jobId,
      searchSelection.ordinal,
      searchSelection.resultId,
    ).then((value) => {
      if (!cancelled) setEvidence(value);
    }).catch((reason: unknown) => {
      if (!cancelled) setEvidenceError(errorMessage(reason, "The Ticket 17 evidence is unavailable."));
    });
    return () => { cancelled = true; };
  }, [needsEvidence, port, project.id, searchSelection?.jobId, searchSelection?.ordinal, searchSelection?.resultId, evidenceReload]);

  useEffect(() => {
    if (evidenceStatus !== "queued" && evidenceStatus !== "running" && evidenceStatus !== "resumable") return;
    const timer = window.setTimeout(() => setEvidenceReload((value) => value + 1), 4000);
    return () => window.clearTimeout(timer);
  }, [evidenceStatus]);

  const submitRobustness = useCallback(async () => {
    if (!searchSelection) return;
    setEvidenceBusy(true);
    setEvidenceError(undefined);
    try {
      setEvidence(await port.submitCandidateRobustnessJob(
        project.id,
        searchSelection.jobId,
        searchSelection.ordinal,
        searchSelection.resultId,
      ));
    } catch (reason) {
      setEvidenceError(errorMessage(reason, "The Ticket 17 job could not be submitted."));
    } finally {
      setEvidenceBusy(false);
    }
  }, [port, project.id, searchSelection?.jobId, searchSelection?.ordinal, searchSelection?.resultId]);

  if (state === "loading") {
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

  if (selected) {
    return (
      <SelectedResultView
        port={port}
        project={project}
        result={selected}
        section={section}
        loadedSection={loadedSection}
        sectionLoading={sectionLoading}
        sectionError={sectionError}
        evidence={evidence}
        evidenceError={evidenceError}
        evidenceBusy={evidenceBusy}
        onSubmitRobustness={submitRobustness}
        onRefreshEvidence={() => setEvidenceReload((value) => value + 1)}
      />
    );
  }

  return (
    <ResultsCatalogueView
      project={project}
      catalogue={catalogue as ResearchResultsCatalogue}
      query={query}
      onQueryChange={setQuery}
      onRefresh={loadCatalogue}
    />
  );
}

function ResultsCatalogueView({
  project,
  catalogue,
  query,
  onQueryChange,
  onRefresh,
}: {
  project: ResearchProject;
  catalogue: ResearchResultsCatalogue;
  query: ResultsQuery;
  onQueryChange: (query: ResultsQuery) => void;
  onRefresh: () => Promise<void>;
}) {
  const catalogueItems = catalogue.items ?? [];
  const supportedJobFamilies = catalogue.supported_job_families ?? [];
  const lifecycleValues = catalogue.lifecycle_values ?? [];
  const unsupportedJobFamilies = catalogue.unsupported_job_families ?? [];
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
          <p className="eyebrow">Project catalogue</p>
          <h2 id="results-heading">Results</h2>
          <p>
            Open immutable project work across its real job families. Metrics, gates, ranking, compatibility, and provenance remain backend-owned.
          </p>
        </div>
        <button type="button" className="button button--ghost" onClick={() => void onRefresh()}>
          Refresh Results
        </button>
      </header>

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
          <p className="eyebrow">{JOB_LABELS[item.job_type]}</p>
          <h3 className="tnum">{item.job_id}</h3>
        </div>
        <span className={`badge result-badge result-badge--${item.lifecycle}`}>
          {LIFECYCLE_LABELS[item.lifecycle]}
        </span>
      </header>
      <dl className="result-card__facts">
        <div><dt>Source status</dt><dd>{item.source_status}</dd></div>
        <div><dt>Created</dt><dd>{dateTime(item.created_at)}</dd></div>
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
  loadedSection,
  sectionLoading,
  sectionError,
  evidence,
  evidenceError,
  evidenceBusy,
  onSubmitRobustness,
  onRefreshEvidence,
}: {
  port: ResearchResultsPort;
  project: ResearchProject;
  result: ResearchSelectedResult;
  section?: ResultSectionKey;
  loadedSection?: ResearchResultSectionResponse;
  sectionLoading: boolean;
  sectionError?: string;
  evidence?: ResearchCandidateEvidence;
  evidenceError?: string;
  evidenceBusy: boolean;
  onSubmitRobustness: () => void;
  onRefreshEvidence: () => void;
}) {
  const sectionHref = (key: ResultSectionKey) => {
    const base = result.links.result ?? projectHref(project.id, "results");
    return `${base}${base.includes("?") ? "&" : "?"}section=${encodeURIComponent(key)}`;
  };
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
        </section>
      )}

      {activeKey === "grid_and_trades" && (
        <LazyResultSection state={stateByKey.get("grid_and_trades")} loaded={loadedSection} loading={sectionLoading} error={sectionError} />
      )}

      {activeKey === "performance" && (
        <LazyResultSection state={stateByKey.get("performance")} loaded={loadedSection} loading={sectionLoading} error={sectionError} />
      )}

      {activeKey === "regimes_and_adaptation" && (
        <>
          <LazyResultSection state={stateByKey.get("regimes_and_adaptation")} loaded={loadedSection} loading={sectionLoading} error={sectionError} />
          <RegimeAdaptationEvidence evidence={evidence} error={evidenceError} />
        </>
      )}
      {activeKey === "robustness" && (
        <RobustnessEvidence
          evidence={evidence}
          error={evidenceError}
          busy={evidenceBusy}
          onSubmit={onSubmitRobustness}
          onRefresh={onRefreshEvidence}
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
      {comparison && <CandidateComparisonResult comparison={comparison} />}
    </section>
  );
}

function CandidateComparisonResult({
  comparison,
}: {
  comparison: ResearchCandidateComparison;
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
                <dd className="tnum">{textValue(value)}</dd>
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
                      {comparisonReferenceLabel(candidate.candidate)}
                      <small>{candidate.evidence_kind} · {candidate.identities.candidate ?? "configuration unavailable"}</small>
                    </th>
                    <td>{textValue(candidate.net_return)}</td>
                    <td>{textValue(candidate.max_drawdown)}</td>
                    <td>{textValue(candidate.fees_paid)}</td>
                    <td>{textValue(candidate.completed_paired_cycles)}</td>
                    <td>
                      {candidate.hard_gate_state} · {candidate.eligibility_state}
                      <small>{candidate.eligibility_reason}</small>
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

function textValue(value: unknown): string {
  if (value === null || value === undefined || value === "") return "Unavailable";
  if (typeof value === "number") return Number.isInteger(value) ? String(value) : value.toFixed(4);
  return String(value);
}

function recordValue(value: unknown): Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value)
    ? value as Record<string, unknown>
    : {};
}

function recordList(value: unknown): Record<string, unknown>[] {
  return Array.isArray(value)
    ? value.filter((item): item is Record<string, unknown> =>
      typeof item === "object" && item !== null && !Array.isArray(item),
    )
    : [];
}

function stringList(value: unknown): string[] {
  return Array.isArray(value) ? value.filter((item): item is string => typeof item === "string") : [];
}

function EvidenceNotice({ error }: { error?: string }) {
  return error ? <p role="alert" className="blocker">{error}</p> : null;
}

function RobustnessEvidence({
  evidence,
  error,
  busy,
  onSubmit,
  onRefresh,
}: {
  evidence?: ResearchCandidateEvidence;
  error?: string;
  busy: boolean;
  onSubmit: () => void;
  onRefresh: () => void;
}) {
  if (!evidence) {
    return (
      <section id="result-section-robustness" className="result-section card" aria-labelledby="result-robustness-heading">
        <h3 id="result-robustness-heading">Robustness</h3>
        {error ? <EvidenceNotice error={error} /> : <p role="status" className="muted">Loading the Ticket 17 evidence bound to this candidate…</p>}
      </section>
    );
  }
  const robustness = evidence.robustness;
  const canSubmit = evidence.binding_status === "bound"
    && (robustness.status === "not_submitted" || robustness.status === "failed" || robustness.status === "cancelled");
  const inFlight = robustness.status === "queued" || robustness.status === "running" || robustness.status === "resumable";
  const failureReasons = stringList(robustness.failure_reasons);
  const freshness = robustness.freshness ?? "unknown";
  const computationStatus = robustness.computed === true
    ? freshness === "stale" ? "Previously computed; artifact is stale" : "Computed"
    : robustness.computed === false ? "Not computed" : "Not reported";
  const artifactIdentities = Object.entries(robustness.identities ?? {})
    .filter(([, value]) => value);
  return (
    <section id="result-section-robustness" className={`result-section card result-section--${robustness.status}`} aria-labelledby="result-robustness-heading">
      <h3 id="result-robustness-heading">Robustness</h3>
      <p className="result-section__status">{ROBUSTNESS_STATUS_LABEL[robustness.status] ?? robustness.status}</p>
      <p>{robustness.reason}</p>
      <EvidenceNotice error={error} />
      <p className="muted">
        Binding: {evidence.binding_status === "bound" ? "bound to this exact candidate" : "unavailable"} · {evidence.binding_reason}
      </p>
      <dl className="result-card__facts" aria-label="Robustness evidence classification">
        <div><dt>Evidence freshness</dt><dd>{freshness}</dd></div>
        <div><dt>Evidence kind</dt><dd>{textValue(robustness.provenance_kind)}</dd></div>
        <div><dt>Computed evidence</dt><dd>{computationStatus}</dd></div>
        {robustness.status !== "completed" && (
          <div><dt>Backend gate outcome</dt><dd>{robustness.gate_outcome?.replaceAll("_", " ") ?? "Not evaluated"}</dd></div>
        )}
      </dl>
      {artifactIdentities.length > 0 && (
        <dl className="identity-grid" aria-label="Ticket 17 artifact identities">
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
        <button type="button" className="button button--primary" disabled={busy} onClick={onSubmit}>
          {robustness.status === "not_submitted" ? "Submit durable Ticket 17 evidence" : "Resubmit durable Ticket 17 evidence"}
        </button>
      )}
      {inFlight && (
        <div role="status" aria-live="polite">
          <progress value={robustness.progress ?? 0} max={100} aria-label="Ticket 17 job progress" />
          <p>{robustness.progress ?? 0}% · {robustness.phase ?? "Waiting"} · job {robustness.job_id}</p>
          <button type="button" className="button button--ghost" onClick={onRefresh}>Refresh job status</button>
        </div>
      )}
      {robustness.error && <p className="blocker">{robustness.error}</p>}
      {robustness.status === "completed" && (
        <>
          <p className="result-gate" role="note">
            <strong>{robustness.gate_outcome?.replaceAll("_", " ") ?? "Not evaluated"}</strong>
            <span> gate outcome — non-compensating: every gate below must pass; no score or return offsets a failure.</span>
          </p>
          <dl className="result-card__facts">
            <div><dt>Unverified sections</dt><dd>{(robustness.unverified_sections ?? []).join(", ") || "None"}</dd></div>
            <div><dt>Populated regime cells</dt><dd>{textValue(robustness.populated_cells)} of {textValue(robustness.total_cells)}</dd></div>
            <div><dt>Regime coverage complete</dt><dd>{robustness.coverage_complete ? "Yes" : "No — unobserved cells are reported, not filled"}</dd></div>
            <div><dt>Calendar coverage complete</dt><dd>{robustness.calendar_coverage_complete ? "Yes" : "No"}</dd></div>
          </dl>
          <ul className="result-gates" aria-label="Robustness gate matrix">
            {(robustness.gates ?? []).map((gate) => (
              <li key={gate.name} data-gate-status={gate.status}>
                <strong>{gate.label}</strong>
                <span>{GATE_STATUS_LABEL[gate.status]}</span>
                <small>{gate.reason}</small>
              </li>
            ))}
          </ul>
          <WalkForwardEvidence value={robustness.walk_forward} />
          <AttributionEvidence value={robustness.attribution ?? {}} />
          <PanelBreadthEvidence symbols={robustness.panel_symbols ?? []} />
          <RobustnessAuditEvidence
            concentration={robustness.concentration ?? {}}
            stress={robustness.stress ?? {}}
            invariants={robustness.invariants ?? {}}
          />
        </>
      )}
    </section>
  );
}

function WalkForwardEvidence({ value }: { value?: Record<string, unknown> | null }) {
  if (!value) {
    return <p className="muted">Project-scoped walk-forward folds are unavailable in this artifact.</p>;
  }
  const development = recordValue(value.development);
  const candidateIdentity = recordValue(value.candidate_identity);
  const identity = recordValue(value.identity);
  const provenance = recordValue(value.provenance);
  const selection = recordValue(value.selection);
  const computed = provenance.computed === true
    ? "Yes"
    : provenance.computed === false ? "No" : "Not reported";
  const developmentOnly = provenance.development_only === true
    ? "Yes"
    : provenance.development_only === false ? "No" : "Not reported";
  const holdoutExposed = provenance.holdout_exposed === true
    ? "Yes"
    : provenance.holdout_exposed === false ? "No" : "Not reported";
  const paths = [
    { key: "rolling_primary", label: "Rolling-primary" },
    { key: "expanding_sensitivity", label: "Expanding sensitivity" },
  ];
  return (
    <section className="result-section" aria-labelledby="result-walk-forward-heading">
      <h4 id="result-walk-forward-heading">Walk-forward: rolling-primary and expanding sensitivity</h4>
      <p className="muted">
        Primary path: {textValue(selection.primary_path)} · Expanding sensitivity influences primary selection:{" "}
        {selection.expanding_influences_primary === false ? "No" : "Not verified"}
      </p>
      <dl className="identity-grid" aria-label="Walk-forward identity and data scope">
        <div><dt>Walk-forward evidence kind</dt><dd>{textValue(provenance.kind)}</dd></div>
        <div><dt>Walk-forward evidence computed</dt><dd>{computed}</dd></div>
        <div><dt>Development-only evidence</dt><dd>{developmentOnly}</dd></div>
        <div><dt>Holdout values exposed</dt><dd>{holdoutExposed}</dd></div>
        <div><dt>Search candidate configuration</dt><dd className="tnum">{textValue(candidateIdentity.search_configuration)}</dd></div>
        <div><dt>Engine configuration</dt><dd className="tnum">{textValue(candidateIdentity.engine_configuration)}</dd></div>
        <div><dt>Bound source dataset</dt><dd className="tnum">{textValue(candidateIdentity.source_dataset)}</dd></div>
        <div><dt>Development dataset</dt><dd className="tnum">{textValue(development.dataset_identity)}</dd></div>
        <div><dt>Development range</dt><dd className="tnum">{textValue(development.start)} – {textValue(development.end_exclusive)}</dd></div>
        <div><dt>Walk-forward artifact</dt><dd className="tnum">{textValue(identity.artifact_id)}</dd></div>
      </dl>
      {paths.map(({ key, label }) => {
        const path = recordValue(value[key]);
        const summary = recordValue(path.summary);
        const gates = recordValue(path.gates);
        const folds = recordList(path.folds);
        const failures = stringList(path.failure_reasons);
        return (
          <section className="result-section" key={key} aria-label={`${label} evidence`}>
            <h5>{label}</h5>
            <dl className="result-card__facts">
              <div><dt>Positive folds</dt><dd>{textValue(summary.quarterly_positive)}</dd></div>
              <div><dt>Allocation-linked return</dt><dd>{textValue(summary.linked_return)}</dd></div>
              <div><dt>Annualized return</dt><dd>{textValue(summary.linked_annualized_return)}</dd></div>
              <div><dt>Worst fold drawdown</dt><dd>{textValue(summary.drawdown)}</dd></div>
              <div><dt>Finalized paired cycles</dt><dd>{textValue(recordValue(summary.completed_cycle_breadth).total_finalized_cycles)}</dd></div>
            </dl>
            <table className="regime-table">
              <caption>{label} folds, reset evidence, and allocation-normalized outcomes</caption>
              <thead>
                <tr>
                  <th scope="col">Fold windows</th>
                  <th scope="col">Return</th>
                  <th scope="col">Fees</th>
                  <th scope="col">Paired cycles</th>
                  <th scope="col">Allocation</th>
                  <th scope="col">Reset proof</th>
                  <th scope="col">Configuration identity</th>
                </tr>
              </thead>
              <tbody>
                {folds.map((fold) => {
                  const training = recordValue(fold.training);
                  const test = recordValue(fold.test);
                  const results = recordValue(fold.results);
                  const allocation = recordValue(fold.allocation_denominator);
                  const reset = recordValue(fold.reset_proof);
                  return (
                    <tr key={`${key}-${textValue(fold.fold)}`}>
                      <th scope="row">
                        Fold {textValue(fold.fold)} · train {textValue(training.start)} – {textValue(training.end_exclusive)}
                        <br />test {textValue(test.start)} – {textValue(test.end_exclusive)}
                      </th>
                      <td>{textValue(results.flow_adjusted_return)}</td>
                      <td>{textValue(results.fees_paid)}</td>
                      <td>{textValue(results.completed_cycles)}</td>
                      <td>{textValue(allocation.value)} {textValue(allocation.currency)}</td>
                      <td>
                        {reset.cross_fold_state_carried === false ? "No state carried" : "Not verified"}
                        <br /><span className="tnum">{textValue(reset.reset_identity)}</span>
                      </td>
                      <td className="tnum">{textValue(fold.configuration_identity)}</td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
            <dl className="result-card__facts">
              {Object.entries(gates).map(([name, value]) => {
                const gate = recordValue(value);
                return (
                  <div key={name}>
                    <dt>{name.replaceAll("_", " ")}</dt>
                    <dd>
                      {gate.passed === true ? "Passed" : gate.passed === false ? "Failed" : "Not evaluated"}
                      {" · required "}{textValue(gate.required)}{" · actual "}{textValue(gate.actual)}
                    </dd>
                  </div>
                );
              })}
            </dl>
            <p className={failures.length > 0 ? "blocker" : "muted"}>
              {failures.length > 0 ? `Failure reasons: ${failures.join("; ")}` : "No path-level failure reasons recorded."}
            </p>
          </section>
        );
      })}
    </section>
  );
}

function AttributionEvidence({ value }: { value: Record<string, unknown> }) {
  const buyAndHold = recordValue(value.buy_and_hold_base_appreciation);
  const pairedCycles = recordValue(value.positive_realized_paired_cycle_evidence);
  const cycleProvenance = recordValue(pairedCycles.cycle_provenance);
  const regime = recordValue(value.regime_attribution);
  return (
    <section className="result-section" aria-labelledby="result-attribution-heading">
      <h4 id="result-attribution-heading">Benchmark and realized paired-cycle attribution</h4>
      <dl className="result-card__facts">
        <div><dt>Buy-and-hold base appreciation</dt><dd>{textValue(buyAndHold.value)}</dd></div>
        <div><dt>Buy-and-hold attribution</dt><dd>{textValue(buyAndHold.attribution)}</dd></div>
        <div><dt>Realized paired-cycle result</dt><dd>{textValue(pairedCycles.value)}</dd></div>
        <div><dt>Completed paired cycles</dt><dd>{textValue(pairedCycles.cycles)}</dd></div>
        <div><dt>Cycle evidence computed</dt><dd>{textValue(cycleProvenance.computed)}</dd></div>
        <div><dt>Trade-ledger reconciliation</dt><dd>{textValue(cycleProvenance.matches_trade_ledger)}</dd></div>
        <div><dt>Cell-attributed realized result</dt><dd>{textValue(regime.attributed_to_cells)}</dd></div>
        <div><dt>Unattributed warm-up result</dt><dd>{textValue(regime.unattributed_warmup)}</dd></div>
      </dl>
      {typeof buyAndHold.note === "string" && <p className="muted">{buyAndHold.note}</p>}
      {typeof pairedCycles.reason === "string" && <p className="muted">{pairedCycles.reason}</p>}
    </section>
  );
}

function PanelBreadthEvidence({ symbols }: { symbols: Record<string, unknown>[] }) {
  if (symbols.length === 0) return null;
  return (
    <section className="result-section" aria-labelledby="result-panel-breadth-heading">
      <h4 id="result-panel-breadth-heading">Cross-symbol panel breadth</h4>
      <table className="regime-table">
        <caption>Backend-computed panel symbols and walk-forward outcomes</caption>
        <thead>
          <tr>
            <th scope="col">Symbol</th>
            <th scope="col">Coverage</th>
            <th scope="col">Rolling-primary</th>
            <th scope="col">Expanding sensitivity</th>
            <th scope="col">Return</th>
            <th scope="col">Failure reason</th>
          </tr>
        </thead>
        <tbody>
          {symbols.map((item) => (
            <tr key={textValue(item.symbol)}>
              <th scope="row">{textValue(item.symbol)}</th>
              <td>{textValue(item.calendar_months)} of {textValue(item.required_months)} months</td>
              <td>{item.rolling_passed === true ? "Passed" : item.rolling_passed === false ? "Failed" : "Unavailable"}</td>
              <td>{item.expanding_passed === true ? "Passed" : item.expanding_passed === false ? "Failed" : "Unavailable"}</td>
              <td>{textValue(item.flow_adjusted_return)}</td>
              <td>{textValue(item.reason)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </section>
  );
}

function RobustnessAuditEvidence({
  concentration,
  stress,
  invariants,
}: {
  concentration: Record<string, unknown>;
  stress: Record<string, unknown>;
  invariants: Record<string, unknown>;
}) {
  const settings = recordList(stress.settings);
  const invariantEntries = Object.entries(invariants);
  const combined = recordValue(stress.combined);
  return (
    <details>
      <summary>Concentration, adverse execution, combined stress, and invariants</summary>
      <h4>Concentration</h4>
      <dl className="result-card__facts">
        <div><dt>Maximum symbol share</dt><dd>{textValue(concentration.max_symbol_share)}</dd></div>
        <div><dt>Maximum interval share</dt><dd>{textValue(concentration.max_interval_share)}</dd></div>
        <div><dt>Accepted limit</dt><dd>{textValue(concentration.accepted_limit)}</dd></div>
        <div><dt>Concentration gate</dt><dd>{concentration.passed === true ? "Passed" : concentration.passed === false ? "Failed" : "Not evaluated"}</dd></div>
      </dl>
      <h4>Adverse execution settings</h4>
      <table className="regime-table">
        <caption>Backend-run transformed execution settings</caption>
        <thead><tr><th scope="col">Setting</th><th scope="col">Result</th><th scope="col">Drawdown</th><th scope="col">Execution path changed</th><th scope="col">Within risk</th></tr></thead>
        <tbody>
          {settings.map((setting) => (
            <tr key={textValue(setting.name)}>
              <th scope="row">{textValue(setting.name)}</th>
              <td>{textValue(setting.result)}</td>
              <td>{textValue(setting.drawdown)}</td>
              <td>{textValue(setting.changed_execution_path)}</td>
              <td>{textValue(setting.within_risk)}</td>
            </tr>
          ))}
        </tbody>
      </table>
      <h4>Combined stress</h4>
      <dl className="result-card__facts">
        <div><dt>Flow-adjusted result</dt><dd>{textValue(combined.flow_adjusted_total_result)}</dd></div>
        <div><dt>Drawdown</dt><dd>{textValue(combined.drawdown)}</dd></div>
        <div><dt>Within risk</dt><dd>{textValue(combined.within_risk)}</dd></div>
        <div><dt>Terminal stop</dt><dd>{textValue(combined.terminal_stop)}</dd></div>
      </dl>
      <h4>Invariants</h4>
      <ul className="result-gates" aria-label="Robustness invariants">
        {invariantEntries.map(([name, value]) => {
          const invariant = recordValue(value);
          return (
            <li key={name} data-gate-status={invariant.passed === true ? "PASSED" : invariant.passed === false ? "FAILED" : "MISSING"}>
              <strong>{name.replaceAll("_", " ")}</strong>
              <span>{invariant.passed === true ? "Passed" : invariant.passed === false ? "Failed" : "Not evaluated"}</span>
              <small>{textValue(invariant.checked)}</small>
            </li>
          );
        })}
      </ul>
    </details>
  );
}

function RegimeAdaptationEvidence({
  evidence,
  error,
}: {
  evidence?: ResearchCandidateEvidence;
  error?: string;
}) {
  const robustness = evidence?.robustness;
  if (!robustness) {
    return error ? <EvidenceNotice error={error} /> : null;
  }
  if (robustness.status !== "completed") {
    return (
      <section className="result-section card" aria-labelledby="result-regime-evidence-heading">
        <h3 id="result-regime-evidence-heading">Analytical regimes and adaptation states</h3>
        <p>{robustness.reason}</p>
      </section>
    );
  }
  return (
    <section className="result-section card" aria-labelledby="result-regime-evidence-heading">
      <h3 id="result-regime-evidence-heading">Analytical regimes and adaptation states</h3>
      <p className="muted">Regime cells classify market months. Adaptation states describe observed market states and are kept separate from cells.</p>
      <table className="regime-table">
        <caption>Nine analytical regime cells</caption>
        <thead><tr><th scope="col">Cell</th><th scope="col">Evidence</th><th scope="col">Months</th><th scope="col">Flow-adjusted return</th></tr></thead>
        <tbody>
          {(robustness.regime_cells ?? []).map((cell) => (
            <tr key={textValue(cell.cell)}>
              <th scope="row">{textValue(cell.cell)}</th>
              <td>
                {cell.status === "VERIFIED"
                  ? "Populated"
                  : !robustness.computed
                    ? "Not computed"
                    : !robustness.calendar_coverage_complete
                      ? `Incomplete calendar coverage; cell status is unverified (${textValue(cell.reason)})`
                      : cell.status === "INSUFFICIENT_COVERAGE"
                        ? `Computed, no observations (${textValue(cell.reason)})`
                        : `Unverified (${textValue(cell.status)})`}
              </td>
              <td>{textValue(cell.calendar_months)}</td>
              <td>{textValue(cell.flow_adjusted_return)}</td>
            </tr>
          ))}
        </tbody>
      </table>
      <table className="regime-table">
        <caption>Adaptation states</caption>
        <thead><tr><th scope="col">State</th><th scope="col">Observed</th><th scope="col">Months</th></tr></thead>
        <tbody>
          {(robustness.adaptation_states ?? []).map((state) => (
            <tr key={textValue(state.state)}>
              <th scope="row">{textValue(state.state)}</th>
              <td>{state.covered ? "Yes" : "No"}</td>
              <td>{textValue(state.calendar_months)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </section>
  );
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
    ["Ticket 17 job", evidence.robustness.job_id],
    ["Submitted", evidence.robustness.submitted_at],
    ["Last updated", evidence.robustness.updated_at],
    ["Reused from cache", evidence.robustness.cache_hit ? "Yes" : "No"],
    ...Object.entries(evidence.robustness.identities ?? {}).map(([key, value]) => [key.replaceAll("_", " "), value] as [string, string | null | undefined]),
  ];
  return (
    <section className="result-section" aria-labelledby="result-evidence-binding-heading">
      <h4 id="result-evidence-binding-heading">Ticket 17 binding and identities</h4>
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
