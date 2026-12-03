import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import type {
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
import { explainReason, exactBarsMatchRange } from "../research/gridTradeModel";
import { GridTradeEvidence, type GridTradeExpansion } from "./GridTradeExplorer";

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
  const requestGeneration = useRef(0);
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
    sectionCache.current.clear();
  }, [project.id]);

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
      if (
        value.project_id !== project.id ||
        value.job_id !== selection.jobId ||
        (selection.kind === "search_candidate" && value.result_id !== selection.resultId)
      ) {
        throw new Error("The backend returned a different immutable result than the one requested.");
      }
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
        project={project}
        result={selected}
        section={section}
        loadedSection={loadedSection}
        sectionLoading={sectionLoading}
        sectionError={sectionError}
        expansion={expansion}
        onExpand={onExpandRange}
        onCollapse={onCollapseExpansion}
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
  project,
  result,
  section,
  loadedSection,
  sectionLoading,
  sectionError,
  expansion,
  onExpand,
  onCollapse,
}: {
  project: ResearchProject;
  result: ResearchSelectedResult;
  section?: ResultSectionKey;
  loadedSection?: ResearchResultSectionResponse;
  sectionLoading: boolean;
  sectionError?: string;
  expansion: GridTradeExpansion;
  onExpand: (range: { start: number; end: number }) => void;
  onCollapse: () => void;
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
        <LazyResultSection state={stateByKey.get("regimes_and_adaptation")} loaded={loadedSection} loading={sectionLoading} error={sectionError} />
      )}
      {activeKey === "robustness" && (
        <ResultAvailabilitySection state={stateByKey.get("robustness")} />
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
        </section>
      )}

      {activeKey === "compare" && (
        <section id="result-section-compare" className="result-section card" aria-labelledby="result-compare-heading">
          <h3 id="result-compare-heading">Compare</h3>
          <p>{result.benchmark_comparison.reason}</p>
          {result.benchmark_comparison.compatible ? (
            <BenchmarkDifferences comparison={result.benchmark_comparison} />
          ) : (
            <p className="blocker">No benchmark difference is shown. Resolve the backend-reported compatibility dimensions before comparison.</p>
          )}
        </section>
      )}
    </article>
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
