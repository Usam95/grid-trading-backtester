import type {
  ResearchCandidateEvidence,
  ResearchEvidenceAuditRecord,
} from "../research/port";
import { AuditRecordLink } from "./CandidateEvidenceAudit";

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

type CandidateCalendarReadiness = NonNullable<ResearchCandidateEvidence["calendar_readiness"]>;

export function CandidateCalendarReadinessEvidence({
  readiness,
}: {
  readiness?: CandidateCalendarReadiness | null;
}) {
  if (!readiness) return null;
  return (
    <section className="result-section" aria-labelledby="candidate-calendar-readiness-heading">
      <h4 id="candidate-calendar-readiness-heading">Ticket 17 calendar readiness</h4>
      <p role={readiness.status === "blocked" ? "alert" : "status"}>
        {readiness.status === "ready" ? "Ready" : "Blocked"}: {readiness.reason}
      </p>
      <p role="note">This calendar does not establish an unseen holdout. Historical exposure must be checked separately; reserved values remain unevaluated here.</p>
      <dl className="identity-grid" aria-label="Archive-derived calendar and coverage requirements">
        <div><dt>Calendar identity</dt><dd className="tnum">{readiness.calendar_identity}</dd></div>
        <div><dt>Calendar window</dt><dd className="tnum">{textValue(readiness.calendar_start)} – {textValue(readiness.calendar_end_exclusive)}</dd></div>
        <div><dt>Development window</dt><dd className="tnum">{textValue(readiness.development_start)} – {textValue(readiness.development_end_exclusive)}</dd></div>
        <div><dt>Development geometry</dt><dd>{readiness.development_months} months · {readiness.training_months}-month training · {readiness.rolling_test_folds} × {readiness.test_months}-month rolling tests</dd></div>
        <div><dt>Required panel breadth</dt><dd>{readiness.required_panel_members} of {(readiness.canonical_panel_symbols ?? []).length}, including {readiness.proposed_symbol}</dd></div>
        <div><dt>Search range in development</dt><dd>{readiness.search_range_in_development ? "Yes" : "No"} · {textValue(readiness.search_range_start)} – {textValue(readiness.search_range_end_exclusive)}</dd></div>
        <div><dt>Eligible panel symbols</dt><dd>{(readiness.eligible_symbols ?? []).join(", ") || "None"}</dd></div>
        <div><dt>Locked holdout</dt><dd>{readiness.locked_holdout_status} · {readiness.locked_holdout_months} months · values exposed: {readiness.holdout_values_exposed ? "Yes" : "No"}</dd></div>
        <div><dt>Locked holdout window</dt><dd className="tnum">{textValue(readiness.locked_holdout_start)} – {textValue(readiness.locked_holdout_end_exclusive)}</dd></div>
      </dl>
      <table className="regime-table">
        <caption>Per-symbol local analytical coverage metadata</caption>
        <thead><tr><th scope="col">Symbol</th><th scope="col">Coverage</th><th scope="col">Dataset identity</th><th scope="col">Available analysis ranges</th><th scope="col">Failure reasons</th></tr></thead>
        <tbody>
          {(readiness.symbols ?? []).map((item) => (
            <tr key={item.symbol}>
              <th scope="row">{item.symbol}</th>
              <td>{item.status}</td>
              <td className="tnum">{textValue(item.dataset_id)}</td>
              <td className="tnum">{(item.analysis_ranges ?? []).map((range) => `${range.start} – ${range.end}`).join("; ") || "Unavailable"}</td>
              <td>{(item.failure_reasons ?? []).join("; ") || "None"}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </section>
  );
}

function EvidenceNotice({ error }: { error?: string }) {
  return error ? <p role="alert" className="blocker">{error}</p> : null;
}

function AuditedValue({
  value,
  records,
  recordKey,
  hrefForKey,
  label,
}: {
  value: unknown;
  records?: ResearchEvidenceAuditRecord[];
  recordKey?: string;
  hrefForKey: (key: string) => string;
  label: string;
}) {
  return (
    <>
      {textValue(value)}{" "}
      <AuditRecordLink records={records} recordKey={recordKey} hrefForKey={hrefForKey}>
        Audit {label}
      </AuditRecordLink>
    </>
  );
}

export function WalkForwardEvidence({
  value,
  auditRecords,
  auditHref,
}: {
  value?: Record<string, unknown> | null;
  auditRecords: ResearchEvidenceAuditRecord[];
  auditHref: (key: string) => string;
}) {
  if (!value) {
    return <p className="muted">Project-scoped walk-forward folds are unavailable in this artifact.</p>;
  }
  const development = recordValue(value.development);
  const candidateIdentity = recordValue(value.candidate_identity);
  const identity = recordValue(value.identity);
  const artifactId = identity.artifact_id;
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
  const identityRecord = auditRecords.find((record) =>
    record.upstream_identities?.walk_forward_artifact === artifactId
    && record.dimensions?.path === "rolling_primary"
    && record.dimensions?.fold === undefined,
  );
  return (
    <section className="result-section" aria-labelledby="result-walk-forward-heading">
      <h4 id="result-walk-forward-heading">Walk-forward: rolling-primary and expanding sensitivity</h4>
      <p className="muted">
        Primary path: <AuditedValue value={selection.primary_path} records={auditRecords} recordKey={identityRecord?.key} hrefForKey={auditHref} label="walk-forward primary path" /> · Expanding sensitivity influences primary selection:{" "}
        <AuditedValue value={selection.expanding_influences_primary === false ? "No" : "Not verified"} records={auditRecords} recordKey={identityRecord?.key} hrefForKey={auditHref} label="walk-forward selection rule" />
      </p>
      <dl className="identity-grid" aria-label="Walk-forward identity and data scope">
        <div><dt>Walk-forward evidence kind</dt><dd><AuditedValue value={provenance.kind} records={auditRecords} recordKey={identityRecord?.key} hrefForKey={auditHref} label="walk-forward evidence kind" /></dd></div>
        <div><dt>Walk-forward evidence computed</dt><dd><AuditedValue value={computed} records={auditRecords} recordKey={identityRecord?.key} hrefForKey={auditHref} label="walk-forward computation status" /></dd></div>
        <div><dt>Development-only evidence</dt><dd><AuditedValue value={developmentOnly} records={auditRecords} recordKey={identityRecord?.key} hrefForKey={auditHref} label="walk-forward data scope" /></dd></div>
        <div><dt>Holdout values exposed</dt><dd><AuditedValue value={holdoutExposed} records={auditRecords} recordKey={identityRecord?.key} hrefForKey={auditHref} label="walk-forward holdout exposure status" /></dd></div>
        <div><dt>Search candidate configuration</dt><dd className="tnum"><AuditedValue value={candidateIdentity.search_configuration} records={auditRecords} recordKey={identityRecord?.key} hrefForKey={auditHref} label="Search candidate configuration identity" /></dd></div>
        <div><dt>Engine configuration</dt><dd className="tnum"><AuditedValue value={candidateIdentity.engine_configuration} records={auditRecords} recordKey={identityRecord?.key} hrefForKey={auditHref} label="engine configuration identity" /></dd></div>
        <div><dt>Bound source dataset</dt><dd className="tnum"><AuditedValue value={candidateIdentity.source_dataset} records={auditRecords} recordKey={identityRecord?.key} hrefForKey={auditHref} label="bound source dataset identity" /></dd></div>
        <div><dt>Development dataset</dt><dd className="tnum"><AuditedValue value={development.dataset_identity} records={auditRecords} recordKey={identityRecord?.key} hrefForKey={auditHref} label="development dataset identity" /></dd></div>
        <div><dt>Development range</dt><dd className="tnum"><AuditedValue value={`${textValue(development.start)} – ${textValue(development.end_exclusive)}`} records={auditRecords} recordKey={identityRecord?.key} hrefForKey={auditHref} label="development coverage range" /></dd></div>
        <div><dt>Source walk-forward artifact</dt><dd className="tnum"><AuditedValue value={identity.artifact_id} records={auditRecords} recordKey={identityRecord?.key} hrefForKey={auditHref} label="source walk-forward artifact identity" /></dd></div>
      </dl>
      {paths.map(({ key, label }) => {
        const path = recordValue(value[key]);
        const summary = recordValue(path.summary);
        const gates = recordValue(path.gates);
        const folds = recordList(path.folds);
        const failures = stringList(path.failure_reasons);
        const pathRecord = auditRecords.find((record) =>
          record.upstream_identities?.walk_forward_artifact === artifactId
          && record.dimensions?.path === key
          && record.dimensions?.fold === undefined,
        );
        return (
          <section className="result-section" key={key} aria-label={`${label} evidence`}>
            <h5>{label}</h5>
            <p>
              <AuditRecordLink records={auditRecords} recordKey={pathRecord?.key} hrefForKey={auditHref}>
                Review {label.toLowerCase()} summary evidence
              </AuditRecordLink>
            </p>
            <dl className="result-card__facts">
              <div><dt>Positive folds</dt><dd><AuditedValue value={summary.quarterly_positive} records={auditRecords} recordKey={pathRecord?.key} hrefForKey={auditHref} label={`${label.toLowerCase()} positive-fold`} /></dd></div>
              <div><dt>Allocation-linked return</dt><dd><AuditedValue value={summary.linked_return} records={auditRecords} recordKey={pathRecord?.key} hrefForKey={auditHref} label={`${label.toLowerCase()} allocation-linked return`} /></dd></div>
              <div><dt>Annualized return</dt><dd><AuditedValue value={summary.linked_annualized_return} records={auditRecords} recordKey={pathRecord?.key} hrefForKey={auditHref} label={`${label.toLowerCase()} annualized return`} /></dd></div>
              <div><dt>Worst fold drawdown</dt><dd><AuditedValue value={summary.drawdown} records={auditRecords} recordKey={pathRecord?.key} hrefForKey={auditHref} label={`${label.toLowerCase()} drawdown`} /></dd></div>
              <div><dt>Finalized paired cycles</dt><dd><AuditedValue value={recordValue(summary.completed_cycle_breadth).total_finalized_cycles} records={auditRecords} recordKey={pathRecord?.key} hrefForKey={auditHref} label={`${label.toLowerCase()} paired-cycle`} /></dd></div>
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
                  <th scope="col">Artifact record</th>
                </tr>
              </thead>
              <tbody>
                {folds.map((fold) => {
                  const training = recordValue(fold.training);
                  const test = recordValue(fold.test);
                  const results = recordValue(fold.results);
                  const allocation = recordValue(fold.allocation_denominator);
                  const reset = recordValue(fold.reset_proof);
                  const foldNumber = textValue(fold.fold);
                  const foldRecord = auditRecords.find((record) =>
                    record.upstream_identities?.walk_forward_artifact === artifactId
                    && record.dimensions?.path === key
                    && record.dimensions?.fold === fold.fold,
                  );
                  return (
                    <tr key={`${key}-${textValue(fold.fold)}`}>
                      <th scope="row">
                        Fold {foldNumber} · <AuditedValue
                          value={`train ${textValue(training.start)} – ${textValue(training.end_exclusive)}; test ${textValue(test.start)} – ${textValue(test.end_exclusive)}`}
                          records={auditRecords}
                          recordKey={foldRecord?.key}
                          hrefForKey={auditHref}
                          label={`fold ${foldNumber} windows`}
                        />
                      </th>
                      <td><AuditedValue value={results.flow_adjusted_return} records={auditRecords} recordKey={foldRecord?.key} hrefForKey={auditHref} label={`fold ${textValue(fold.fold)} return`} /></td>
                      <td><AuditedValue value={results.fees_paid} records={auditRecords} recordKey={foldRecord?.key} hrefForKey={auditHref} label={`fold ${textValue(fold.fold)} fees`} /></td>
                      <td><AuditedValue value={results.completed_cycles} records={auditRecords} recordKey={foldRecord?.key} hrefForKey={auditHref} label={`fold ${textValue(fold.fold)} paired cycles`} /></td>
                      <td><AuditedValue value={`${textValue(allocation.value)} ${textValue(allocation.currency)}`} records={auditRecords} recordKey={foldRecord?.key} hrefForKey={auditHref} label={`fold ${textValue(fold.fold)} allocation`} /></td>
                      <td>
                        <AuditedValue
                          value={reset.cross_fold_state_carried === false ? "No state carried" : "Not verified"}
                          records={auditRecords}
                          recordKey={foldRecord?.key}
                          hrefForKey={auditHref}
                          label={`fold ${foldNumber} reset proof`}
                        />
                        <br /><AuditedValue
                          value={reset.reset_identity}
                          records={auditRecords}
                          recordKey={foldRecord?.key}
                          hrefForKey={auditHref}
                          label={`fold ${foldNumber} reset identity`}
                        />
                      </td>
                      <td className="tnum"><AuditedValue value={fold.configuration_identity} records={auditRecords} recordKey={foldRecord?.key} hrefForKey={auditHref} label={`fold ${foldNumber} configuration identity`} /></td>
                      <td>
                        <AuditRecordLink records={auditRecords} recordKey={foldRecord?.key} hrefForKey={auditHref}>
                          Review fold {textValue(fold.fold)} evidence
                        </AuditRecordLink>
                      </td>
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
                      {" "}<AuditRecordLink records={auditRecords} recordKey={pathRecord?.key} hrefForKey={auditHref}>Audit {label.toLowerCase()} {name.replaceAll("_", " ")}</AuditRecordLink>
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

export function AttributionEvidence({
  value,
  auditRecords,
  auditHref,
}: {
  value: Record<string, unknown>;
  auditRecords: ResearchEvidenceAuditRecord[];
  auditHref: (key: string) => string;
}) {
  const buyAndHold = recordValue(value.buy_and_hold_base_appreciation);
  const pairedCycles = recordValue(value.positive_realized_paired_cycle_evidence);
  const cycleProvenance = recordValue(pairedCycles.cycle_provenance);
  const regime = recordValue(value.regime_attribution);
  return (
    <section className="result-section" aria-labelledby="result-attribution-heading">
      <h4 id="result-attribution-heading">Benchmark and realized paired-cycle attribution</h4>
      <dl className="result-card__facts">
        <div><dt>Buy-and-hold base appreciation</dt><dd><AuditedValue value={buyAndHold.value} records={auditRecords} recordKey="economics_buy_and_hold_base_appreciation" hrefForKey={auditHref} label="buy-and-hold benchmark attribution" /></dd></div>
        <div><dt>Buy-and-hold attribution</dt><dd><AuditedValue value={buyAndHold.attribution} records={auditRecords} recordKey="economics_buy_and_hold_base_appreciation" hrefForKey={auditHref} label="buy-and-hold attribution" /></dd></div>
        <div><dt>Realized paired-cycle result</dt><dd><AuditedValue value={pairedCycles.value} records={auditRecords} recordKey="economics_positive_realized_paired_cycle_evidence" hrefForKey={auditHref} label="paired-cycle result" /></dd></div>
        <div><dt>Completed paired cycles</dt><dd><AuditedValue value={pairedCycles.cycles} records={auditRecords} recordKey="economics_positive_realized_paired_cycle_evidence" hrefForKey={auditHref} label="completed paired cycles" /></dd></div>
        <div><dt>Cycle evidence computed</dt><dd><AuditedValue value={cycleProvenance.computed} records={auditRecords} recordKey="economics_positive_realized_paired_cycle_evidence" hrefForKey={auditHref} label="cycle computation status" /></dd></div>
        <div><dt>Trade-ledger reconciliation</dt><dd><AuditedValue value={cycleProvenance.matches_trade_ledger} records={auditRecords} recordKey="economics_positive_realized_paired_cycle_evidence" hrefForKey={auditHref} label="trade-ledger reconciliation" /></dd></div>
        <div><dt>Cell-attributed realized result</dt><dd><AuditedValue value={regime.attributed_to_cells} records={auditRecords} recordKey="economics_regime_attribution" hrefForKey={auditHref} label="regime attribution" /></dd></div>
        <div><dt>Unattributed warm-up result</dt><dd><AuditedValue value={regime.unattributed_warmup} records={auditRecords} recordKey="economics_regime_attribution" hrefForKey={auditHref} label="unattributed warm-up result" /></dd></div>
      </dl>
      {typeof buyAndHold.note === "string" && <p className="muted">{buyAndHold.note}</p>}
      {typeof pairedCycles.reason === "string" && <p className="muted">{pairedCycles.reason}</p>}
    </section>
  );
}

export function PanelBreadthEvidence({
  symbols,
  auditRecords,
  auditHref,
}: {
  symbols: Record<string, unknown>[];
  auditRecords: ResearchEvidenceAuditRecord[];
  auditHref: (key: string) => string;
}) {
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
            <th scope="col">Artifact record</th>
          </tr>
        </thead>
        <tbody>
          {symbols.map((item) => (
            <tr key={textValue(item.symbol)}>
              <th scope="row">{textValue(item.symbol)}</th>
              <td><AuditedValue value={`${textValue(item.calendar_months)} of ${textValue(item.required_months)} months`} records={auditRecords} recordKey={`panel_symbol_${textValue(item.symbol)}`} hrefForKey={auditHref} label={`${textValue(item.symbol)} coverage`} /></td>
              <td><AuditedValue value={item.rolling_passed === true ? "Passed" : item.rolling_passed === false ? "Failed" : "Unavailable"} records={auditRecords} recordKey={`panel_symbol_${textValue(item.symbol)}`} hrefForKey={auditHref} label={`${textValue(item.symbol)} rolling-primary outcome`} /></td>
              <td><AuditedValue value={item.expanding_passed === true ? "Passed" : item.expanding_passed === false ? "Failed" : "Unavailable"} records={auditRecords} recordKey={`panel_symbol_${textValue(item.symbol)}`} hrefForKey={auditHref} label={`${textValue(item.symbol)} expanding-sensitivity outcome`} /></td>
              <td><AuditedValue value={item.flow_adjusted_return} records={auditRecords} recordKey={`panel_symbol_${textValue(item.symbol)}`} hrefForKey={auditHref} label={`${textValue(item.symbol)} return`} /></td>
              <td><AuditedValue value={item.reason} records={auditRecords} recordKey={`panel_symbol_${textValue(item.symbol)}`} hrefForKey={auditHref} label={`${textValue(item.symbol)} failure reason`} /></td>
              <td>
                <AuditRecordLink records={auditRecords} recordKey={`panel_symbol_${textValue(item.symbol)}`} hrefForKey={auditHref}>
                  Review {textValue(item.symbol)} panel evidence
                </AuditRecordLink>
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </section>
  );
}

export function RobustnessAuditEvidence({
  concentration,
  stress,
  invariants,
  auditRecords,
  auditHref,
}: {
  concentration: Record<string, unknown>;
  stress: Record<string, unknown>;
  invariants: Record<string, unknown>;
  auditRecords: ResearchEvidenceAuditRecord[];
  auditHref: (key: string) => string;
}) {
  const settings = recordList(stress.settings);
  const invariantEntries = Object.entries(invariants);
  const combined = recordValue(stress.combined);
  const concentrationDiagnostics = recordValue(concentration.diagnostics);
  const positiveCellResults = recordList(concentration.positive_cell_results);
  const concentrationStatus = textValue(concentration.status);
  const concentrationStatusLabel = concentrationStatus === "PASSED"
    ? "Passed"
    : concentrationStatus === "FAILED"
      ? "Failed"
      : concentrationStatus === "INSUFFICIENT_POSITIVE_RESULT"
        ? "Insufficient positive result"
        : "Not evaluated";
  const concentrationUnits = recordValue(concentration.units);
  return (
    <details>
      <summary>Concentration, adverse execution, combined stress, and invariants</summary>
      <h4>Positive regime-cell net-result concentration</h4>
      <p>{textValue(concentration.reason)}</p>
      <dl className="result-card__facts">
        <div><dt>Gate status</dt><dd>{concentrationStatusLabel}</dd></div>
        <div><dt>Positive-cell net result</dt><dd><AuditedValue value={concentration.numerator} records={auditRecords} recordKey="concentration" hrefForKey={auditHref} label="positive-cell net result numerator" /> {textValue(concentrationUnits.net_result)}</dd></div>
        <div><dt>Total positive-cell net result</dt><dd><AuditedValue value={concentration.denominator} records={auditRecords} recordKey="concentration" hrefForKey={auditHref} label="positive-cell net result denominator" /> {textValue(concentrationUnits.net_result)}</dd></div>
        <div><dt>Positive-cell result share</dt><dd><AuditedValue value={concentration.share} records={auditRecords} recordKey="concentration" hrefForKey={auditHref} label="positive-cell result share" /> {textValue(concentrationUnits.share)}</dd></div>
        <div><dt>Accepted limit</dt><dd>{textValue(concentration.accepted_limit)} {textValue(concentrationUnits.share)}</dd></div>
      </dl>
      {positiveCellResults.length > 0 && <ul aria-label="Positive regime-cell net results">
        {positiveCellResults.map((cell, index) => <li key={`${textValue(cell.cell)}-${index}`}>{textValue(cell.cell)}: {textValue(cell.net_pnl)} {textValue(concentrationUnits.net_result)}</li>)}
      </ul>}
      <h5>Diagnostics (not admission gates)</h5>
      <dl className="result-card__facts" aria-label="Non-gating concentration diagnostics">
        <div><dt>Maximum symbol share</dt><dd><AuditedValue value={concentrationDiagnostics.max_symbol_share} records={auditRecords} recordKey="concentration" hrefForKey={auditHref} label="maximum symbol share diagnostic" /></dd></div>
        <div><dt>Maximum month share</dt><dd><AuditedValue value={concentrationDiagnostics.max_interval_share} records={auditRecords} recordKey="concentration" hrefForKey={auditHref} label="maximum month share diagnostic" /></dd></div>
        <div><dt>Contributing symbols</dt><dd>{textValue(concentrationDiagnostics.contributing_symbols)}</dd></div>
        <div><dt>Contributing months</dt><dd>{textValue(concentrationDiagnostics.contributing_intervals)}</dd></div>
      </dl>
      <h4>Adverse execution settings</h4>
      <table className="regime-table">
        <caption>Backend-run transformed execution settings</caption>
        <thead><tr><th scope="col">Setting</th><th scope="col">Result</th><th scope="col">Drawdown</th><th scope="col">Execution path changed</th><th scope="col">Within risk</th><th scope="col">Artifact record</th></tr></thead>
        <tbody>
          {settings.map((setting) => (
            <tr key={textValue(setting.name)}>
              <th scope="row">{textValue(setting.name)}</th>
              <td><AuditedValue value={setting.result} records={auditRecords} recordKey={`stress_setting_${textValue(setting.name)}`} hrefForKey={auditHref} label={`${textValue(setting.name)} result`} /></td>
              <td><AuditedValue value={setting.drawdown} records={auditRecords} recordKey={`stress_setting_${textValue(setting.name)}`} hrefForKey={auditHref} label={`${textValue(setting.name)} drawdown`} /></td>
              <td><AuditedValue value={setting.changed_execution_path} records={auditRecords} recordKey={`stress_setting_${textValue(setting.name)}`} hrefForKey={auditHref} label={`${textValue(setting.name)} execution-path change`} /></td>
              <td><AuditedValue value={setting.within_risk} records={auditRecords} recordKey={`stress_setting_${textValue(setting.name)}`} hrefForKey={auditHref} label={`${textValue(setting.name)} risk status`} /></td>
              <td><AuditRecordLink records={auditRecords} recordKey={`stress_setting_${textValue(setting.name)}`} hrefForKey={auditHref}>Review {textValue(setting.name)} evidence</AuditRecordLink></td>
            </tr>
          ))}
        </tbody>
      </table>
      <h4>Combined stress</h4>
      <dl className="result-card__facts">
        <div><dt>Flow-adjusted result</dt><dd><AuditedValue value={combined.flow_adjusted_total_result} records={auditRecords} recordKey="stress_combined" hrefForKey={auditHref} label="combined stress result" /></dd></div>
        <div><dt>Drawdown</dt><dd><AuditedValue value={combined.drawdown} records={auditRecords} recordKey="stress_combined" hrefForKey={auditHref} label="combined stress drawdown" /></dd></div>
        <div><dt>Within risk</dt><dd><AuditedValue value={combined.within_risk} records={auditRecords} recordKey="stress_combined" hrefForKey={auditHref} label="combined stress risk status" /></dd></div>
        <div><dt>Terminal stop</dt><dd><AuditedValue value={combined.terminal_stop} records={auditRecords} recordKey="stress_combined" hrefForKey={auditHref} label="combined stress terminal stop" /></dd></div>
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
              <AuditRecordLink records={auditRecords} recordKey={`invariant_${name}`} hrefForKey={auditHref}>Review {name.replaceAll("_", " ")} evidence</AuditRecordLink>
            </li>
          );
        })}
      </ul>
    </details>
  );
}

export function WalkForwardMethodologyEvidence({
  value,
}: {
  value?: Record<string, unknown> | null;
}) {
  if (!value) return null;
  const classifications = recordValue(value.classifications);
  const independent = recordValue(value.independent_oos_evidence);
  const candidateEligibility = recordValue(value.panel_candidate_eligibility);
  const exposureBySymbol = recordValue(value.frozen_candidate_exposure);
  const proposedSymbol = String(
    candidateEligibility.proposed_symbol ?? independent.proposed_symbol ?? "",
  );
  const exposure = recordValue(exposureBySymbol[proposedSymbol]);
  const developmentSearch = recordValue(value.development_search);
  const holdout = recordValue(value.locked_promotion_holdout);
  const rows = [
    ["Frozen-configuration historical evaluation", classifications.frozen_configuration_historical_evaluation],
    ["Genuine fold-local parameter selection", classifications.genuine_fold_local_parameter_selection],
    ["Rolling walk-forward evaluation", classifications.rolling_walk_forward_evaluation],
    ["Expanding-window sensitivity", classifications.expanding_window_sensitivity],
    ["Development Search", classifications.development_search],
    ["Independent out-of-sample evidence", classifications.independent_out_of_sample_evidence],
    ["Locked promotion holdout", classifications.locked_promotion_holdout],
  ] as const;
  return (
    <section className="result-section" aria-labelledby="result-walk-forward-methodology-heading">
      <h4 id="result-walk-forward-methodology-heading">Walk-forward methodology and eligibility</h4>
      <dl className="identity-grid" aria-label="Backend walk-forward classifications">
        {rows.map(([label, classification]) => (
          <div key={label}><dt>{label}</dt><dd>{textValue(classification)}</dd></div>
        ))}
        <div><dt>Independent evidence eligibility</dt><dd>{textValue(independent.eligible)}</dd></div>
        <div><dt>Independent evidence reason</dt><dd>{textValue(independent.reason)}</dd></div>
        <div><dt>Independent and economic panel breadth</dt><dd>{textValue(candidateEligibility.passed)}</dd></div>
        <div><dt>Panel breadth reason</dt><dd>{textValue(candidateEligibility.reason)}</dd></div>
        <div><dt>Frozen candidate direct interval overlaps</dt><dd>{textValue(exposure.direct_interval_overlap_count)}</dd></div>
        <div><dt>Frozen candidate retrospective selection exposures</dt><dd>{textValue(exposure.retrospective_selection_exposure_count)}</dd></div>
        <div><dt>Development Search family</dt><dd className="tnum">{textValue(developmentSearch.family_identity)}</dd></div>
        <div><dt>Development Search range</dt><dd className="tnum">{textValue(developmentSearch.range_start)} – {textValue(developmentSearch.range_end_exclusive)}</dd></div>
        <div><dt>Locked holdout values read</dt><dd>{textValue(holdout.values_read)}</dd></div>
      </dl>
    </section>
  );
}

export function RegimeAdaptationEvidence({
  evidence,
  error,
  auditHref,
}: {
  evidence?: ResearchCandidateEvidence;
  error?: string;
  auditHref: (key: string) => string;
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
  const evidenceScope = recordValue(robustness.evidence_scope);
  const regimeCoverage = recordValue(robustness.regime_coverage);
  const proposedCoverage = recordValue(regimeCoverage.proposed_symbol);
  const panelCoverage = recordValue(regimeCoverage.panel);
  const proposedCells = recordList(proposedCoverage.cells);
  const proposedClassCoverage = [
    ...recordList(proposedCoverage.trend_classes).map((item) => ({
      dimension: "Trend",
      className: item.class,
      classifiedDays: item.classified_days,
      requiredDays: item.required_days,
      passed: item.passed,
    })),
    ...recordList(proposedCoverage.volatility_classes).map((item) => ({
      dimension: "Volatility",
      className: item.class,
      classifiedDays: item.classified_days,
      requiredDays: item.required_days,
      passed: item.passed,
    })),
  ];
  const panelCells = recordList(panelCoverage.cells);
  const diagnostic = recordValue(robustness.diagnostic_whole_development_replay);
  return (
    <section className="result-section card" aria-labelledby="result-regime-evidence-heading">
      <h3 id="result-regime-evidence-heading">Analytical regimes and adaptation states</h3>
      <p>
        Evidence scope: <strong>{textValue(evidenceScope.classification)}</strong> using independent rolling primary test folds.
        Training data may warm the past-only classifier and select each fold's configuration; training dates do not contribute economic results or counted coverage.
      </p>
      <p role="note">Final promotion is not evaluated here. The reserved holdout was not read.</p>
      <p className="muted">Regime cells classify observed UTC test dates. Dates with zero exposure count; source gaps, duplicate dates, and unclassified dates do not count. Adaptation states remain separate from the nine regime cells.</p>
      <h4>Proposed-symbol coverage minimums</h4>
      <p>{textValue(proposedCoverage.symbol)} · {proposedCoverage.passed === true ? "All proposed-symbol day minimums passed" : "One or more minimums are insufficient; this is not a negative performance result"}</p>
      <table className="regime-table">
        <caption>Trend and volatility class coverage for the proposed symbol</caption>
        <thead><tr><th scope="col">Classification</th><th scope="col">Class</th><th scope="col">Observed days</th><th scope="col">Required days</th><th scope="col">Coverage</th></tr></thead>
        <tbody>
          {proposedClassCoverage.map((item) => (
            <tr key={`${textValue(item.dimension)}:${textValue(item.className)}`}>
              <th scope="row">{textValue(item.dimension)}</th>
              <td>{textValue(item.className)}</td>
              <td>{textValue(item.classifiedDays)}</td>
              <td>{textValue(item.requiredDays)}</td>
              <td>{item.passed === true ? "Sufficient" : "Insufficient"}</td>
            </tr>
          ))}
        </tbody>
      </table>
      <table className="regime-table">
        <caption>Distinct classified UTC days from rolling test folds</caption>
        <thead><tr><th scope="col">Regime cell</th><th scope="col">Observed days</th><th scope="col">Required days</th><th scope="col">Coverage</th><th scope="col">Source folds</th></tr></thead>
        <tbody>
          {proposedCells.map((cell) => (
            <tr key={textValue(cell.cell)}>
              <th scope="row">{textValue(cell.cell)}</th>
              <td>{textValue(cell.classified_days)}</td>
              <td>{textValue(cell.required_days)}</td>
              <td>{cell.passed === true ? "Sufficient" : "Insufficient"}</td>
              <td>{stringList(cell.folds).join(", ") || "None"}</td>
            </tr>
          ))}
        </tbody>
      </table>
      <h4>Cross-symbol panel coverage</h4>
      <p>{panelCoverage.passed === true ? "All panel day minimums passed" : "Panel coverage is insufficient; the breadth result is not a negative performance result"}</p>
      <table className="regime-table">
        <caption>Distinct symbol-days across the configured panel</caption>
        <thead><tr><th scope="col">Regime cell</th><th scope="col">Symbol-days</th><th scope="col">Symbols</th><th scope="col">Test folds</th><th scope="col">Coverage</th></tr></thead>
        <tbody>
          {panelCells.map((cell) => (
            <tr key={textValue(cell.cell)}>
              <th scope="row">{textValue(cell.cell)}</th>
              <td>{textValue(cell.symbol_days)} of {textValue(cell.required_symbol_days)}</td>
              <td>{textValue(cell.symbol_count)} of {textValue(cell.required_symbols)} · {stringList(cell.symbols).join(", ")}</td>
              <td>{textValue(cell.fold_count)} of {textValue(cell.required_folds)} · {stringList(cell.folds).join(", ")}</td>
              <td>{cell.passed === true ? "Sufficient" : "Insufficient"}</td>
            </tr>
          ))}
        </tbody>
      </table>
      <h4>Whole-development replay diagnostic</h4>
      <p role="note">This single replay includes the full development range and is descriptive only. It never contributes to candidate gates.</p>
      <dl className="result-card__facts">
        <div><dt>Diagnostic status</dt><dd>{textValue(diagnostic.status)}</dd></div>
        <div><dt>Scope</dt><dd>{textValue(diagnostic.scope)}</dd></div>
        <div><dt>Eligible for candidate gates</dt><dd>{diagnostic.eligible_for_candidate_gates === false ? "No" : "Not verified"}</dd></div>
        <div><dt>Flow-adjusted return</dt><dd>{textValue(diagnostic.flow_adjusted_return)}</dd></div>
        <div><dt>Realized PnL</dt><dd>{textValue(diagnostic.realized_pnl)}</dd></div>
        <div><dt>Maximum drawdown</dt><dd>{textValue(diagnostic.max_drawdown)}</dd></div>
      </dl>
      <table className="regime-table">
        <caption>Nine rolling-test analytical regime cells</caption>
        <thead><tr><th scope="col">Cell</th><th scope="col">Evidence</th><th scope="col">Classified days</th><th scope="col">Realized cycle return</th><th scope="col">Net return</th><th scope="col">Artifact record</th></tr></thead>
        <tbody>
          {(robustness.regime_cells ?? []).map((cell) => (
            <tr key={textValue(cell.cell)}>
              <th scope="row">{textValue(cell.cell)}</th>
              <td>
                {cell.status === "VERIFIED"
                  ? "Coverage sufficient"
                  : !robustness.computed
                    ? "Not computed"
                    : !robustness.calendar_coverage_complete
                      ? `Incomplete source calendar; coverage status is unverified (${textValue(cell.reason)})`
                      : cell.status === "INSUFFICIENT_COVERAGE"
                        ? `Insufficient evidence (${textValue(cell.reason)})`
                        : `Unverified (${textValue(cell.status)})`}
              </td>
              <td><AuditedValue value={`${textValue(cell.calendar_days)} of ${textValue(cell.required_days)}`} records={robustness.audit_records} recordKey={`regime_cell_${textValue(cell.cell).replaceAll(":", "_")}`} hrefForKey={auditHref} label={`${textValue(cell.cell)} classified test days`} /></td>
              <td><AuditedValue value={cell.realized_only_flow_adjusted_return} records={robustness.audit_records} recordKey={`regime_cell_${textValue(cell.cell).replaceAll(":", "_")}`} hrefForKey={auditHref} label={`${textValue(cell.cell)} realized cycle return`} /></td>
              <td><AuditedValue value={cell.net_flow_adjusted_return} records={robustness.audit_records} recordKey={`regime_cell_${textValue(cell.cell).replaceAll(":", "_")}`} hrefForKey={auditHref} label={`${textValue(cell.cell)} net return`} /></td>
              <td>
                <AuditRecordLink records={robustness.audit_records} recordKey={`regime_cell_${textValue(cell.cell).replaceAll(":", "_")}`} hrefForKey={auditHref}>
                  Review {textValue(cell.cell)} evidence
                </AuditRecordLink>
              </td>
            </tr>
          ))}
        </tbody>
      </table>
      <table className="regime-table">
        <caption>Adaptation states</caption>
        <thead><tr><th scope="col">State</th><th scope="col">Observed</th><th scope="col">Months</th><th scope="col">Artifact record</th></tr></thead>
        <tbody>
          {(robustness.adaptation_states ?? []).map((state) => (
            <tr key={textValue(state.state)}>
              <th scope="row">{textValue(state.state)}</th>
              <td><AuditedValue value={state.covered ? "Yes" : "No"} records={robustness.audit_records} recordKey={`adaptation_state_${textValue(state.state)}`} hrefForKey={auditHref} label={`${textValue(state.state)} observation status`} /></td>
              <td><AuditedValue value={state.calendar_months} records={robustness.audit_records} recordKey={`adaptation_state_${textValue(state.state)}`} hrefForKey={auditHref} label={`${textValue(state.state)} covered months`} /></td>
              <td>
                <AuditRecordLink records={robustness.audit_records} recordKey={`adaptation_state_${textValue(state.state)}`} hrefForKey={auditHref}>
                  Review {textValue(state.state)} adaptation evidence
                </AuditRecordLink>
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </section>
  );
}
