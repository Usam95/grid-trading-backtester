import { useCallback, useEffect, useRef, useState } from "react";

import type {
  CandidateDecisionCandidate,
  CandidateReference,
  QualificationTrack,
  ResearchCandidateDecisionView,
  ResearchCandidatesPort,
} from "../research/candidates";
import { ProjectError } from "../research/port";
import { projectHref } from "../routing";

type ViewState = "loading" | "ready" | "error";

function referenceLabel(reference: CandidateReference): string {
  return `${reference.job_id} · candidate ${reference.candidate_ordinal + 1} · ${reference.result_id}`;
}

function formatTime(value: string): string {
  const parsed = new Date(value);
  return Number.isNaN(parsed.getTime())
    ? value
    : new Intl.DateTimeFormat(undefined, { dateStyle: "medium", timeStyle: "short" }).format(parsed);
}

function errorText(reason: unknown): string {
  return reason instanceof Error && reason.message
    ? reason.message
    : "The candidate decision could not be completed.";
}

export function CandidatesWorkspace({
  port,
  projectId,
}: {
  port: ResearchCandidatesPort;
  projectId: string;
}) {
  const [view, setView] = useState<ResearchCandidateDecisionView>();
  const [state, setState] = useState<ViewState>("loading");
  const [loadError, setLoadError] = useState<string>();
  const [actionError, setActionError] = useState<string>();
  const [rationale, setRationale] = useState("");
  const [candidateKey, setCandidateKey] = useState("");
  const [busy, setBusy] = useState(false);
  const [qualificationTrack, setQualificationTrack] = useState<QualificationTrack>("symbol_specific");
  const draftProjectId = useRef(projectId);
  const loadGeneration = useRef(0);

  const load = useCallback(async () => {
    const generation = ++loadGeneration.current;
    setState("loading");
    setLoadError(undefined);
    setActionError(undefined);
    try {
      const current = await port.getCandidateDecisionView(projectId, qualificationTrack);
      if (generation !== loadGeneration.current) return false;
      if (current.project_id !== projectId) {
        throw new Error("The backend returned a candidate decision for a different project.");
      }
      setView(current);
      if (current.qualification_track !== qualificationTrack) {
        setQualificationTrack(current.qualification_track);
      }
      setState("ready");
      return true;
    } catch (reason) {
      if (generation !== loadGeneration.current) return false;
      setLoadError(errorText(reason));
      setState("error");
      return false;
    }
  }, [port, projectId, qualificationTrack]);

  useEffect(() => {
    if (draftProjectId.current === projectId) return;
    draftProjectId.current = projectId;
    setCandidateKey("");
    setRationale("");
    setActionError(undefined);
  }, [projectId]);

  useEffect(() => {
    void load();
    return () => { loadGeneration.current += 1; };
  }, [load]);

  const submitDecision = async () => {
    if (
      !view ||
      !candidateKey ||
      !rationale.trim() ||
      view.selection ||
      view.qualification_track !== qualificationTrack
    ) return;
    const candidate = view.candidates.find(
      (item) => referenceKey(item.candidate) === candidateKey && item.eligibility === "eligible",
    );
    if (!candidate) return;

    setBusy(true);
    setActionError(undefined);
    try {
      await port.recordCandidateDecision(projectId, {
        expected_revision: view.project_revision,
        candidate: candidate.candidate,
        qualification_track: qualificationTrack,
        qualification_policy_id: view.qualification_policy_id,
        rationale: rationale.trim(),
      });
      await load();
    } catch (reason) {
      if (reason instanceof ProjectError && reason.kind === "stale") {
        const refreshed = await load();
        setActionError(refreshed
          ? "The project changed after this review loaded. The latest candidate evidence is shown; your selection and rationale are preserved. Review it before retrying."
          : "The project changed after this review loaded, but the latest candidate evidence could not be fetched. Your selection and rationale are preserved. Refresh the review before retrying.");
      } else {
        setActionError(errorText(reason));
      }
    } finally {
      setBusy(false);
    }
  };

  const prepareHandoff = async () => {
    if (!view?.selection || !view.handoff.eligible || view.handoff.manifest) return;
    setBusy(true);
    setActionError(undefined);
    try {
      await port.prepareCandidateHandoff(projectId, {
        expected_revision: view.project_revision,
        selection_id: view.selection.id,
      });
      await load();
    } catch (reason) {
      setActionError(errorText(reason));
    } finally {
      setBusy(false);
    }
  };

  if (state === "loading" || (state === "ready" && view?.project_id !== projectId)) {
    return <div className="workspace" aria-busy="true"><p role="status" className="muted">Loading candidate review…</p></div>;
  }

  if (state === "error" || !view || view.project_id !== projectId) {
    return (
      <div className="workspace" aria-labelledby="candidate-error-heading">
        <section className="card message-card">
          <h2 id="candidate-error-heading">Candidate review unavailable</h2>
          <p role="alert">{loadError ?? "The backend did not return candidate decision evidence."}</p>
          {actionError && <p className="status-callout tone-blocked" role="alert">{actionError}</p>}
          <button type="button" className="button button--primary" onClick={() => void load()}>Reload review</button>
        </section>
      </div>
    );
  }

  if (!view.search_family_identity && !view.selection && view.candidates.length === 0) {
    return (
      <section className="card message-card" aria-labelledby="candidate-empty-heading">
        <h2 id="candidate-empty-heading">No candidate results yet</h2>
        <p>Run a parameter search in Research to produce candidates. After the run, review its evidence in Results before deciding which strategy to prepare for handoff.</p>
        <a className="button button--primary" href={projectHref(projectId, "research")}>Go to Research</a>
      </section>
    );
  }

  const selectedKey = view.selection ? referenceKey(view.selection.candidate) : "";

  return (
    <div className="workspace candidates-workspace" aria-labelledby="candidates-heading">
      <header className="workspace-heading">
        <div>
          <p className="eyebrow">Candidates</p>
          <h2 id="candidates-heading">Review the search family</h2>
          <p>Review backend-ranked candidates, record one decision, and prepare its immutable handoff manifest.</p>
        </div>
        <button type="button" className="button button--ghost" onClick={() => void load()} disabled={busy}>Refresh review</button>
      </header>

      <section className="card" aria-labelledby="candidate-family-heading">
        <h2 id="candidate-family-heading">Search family and decision policy</h2>
        <dl className="kv">
          <div><dt>Search family identity</dt><dd className="tnum">{view.search_family_identity}</dd></div>
          <div><dt>Qualification claim</dt><dd>{view.qualification_track.replaceAll("_", " ")}</dd></div>
          <div><dt>Qualification policy</dt><dd className="tnum">{view.qualification_policy_id}</dd></div>
          <div><dt>Ranking policy identity</dt><dd className="tnum">{view.ranking_policy.identity}</dd></div>
          <div><dt>Policy</dt><dd>{view.ranking_policy.description}</dd></div>
        </dl>
        <p className="muted">Candidate order and eligibility come from the backend. This review does not rank or recalculate candidates.</p>
        <IdentityList title="Bound evidence identities" identities={view.evidence_identities} />
      </section>

      {actionError && <p className="status-callout tone-blocked" role="alert">{actionError}</p>}

      <section className="card" aria-labelledby="candidate-list-heading">
        <h2 id="candidate-list-heading">{view.candidates.length > 0 && !view.candidates.some((candidate) => candidate.eligibility === "eligible") ? "No eligible candidates" : "Candidate outcomes"}</h2>
        {view.candidates.length === 0 ? (
          <p>No candidate decisions are available for this search family yet.</p>
        ) : (
          <ol className="candidate-decision-list" aria-label="Candidate outcomes">
            {view.candidates.map((candidate, index) => (
              <li key={referenceKey(candidate.candidate)}>
                <CandidateCard
                  candidate={candidate}
                  index={index}
                  selected={candidateKey === referenceKey(candidate.candidate) || selectedKey === referenceKey(candidate.candidate)}
                  disabled={Boolean(view.selection) || candidate.eligibility !== "eligible" || busy}
                  onSelect={() => setCandidateKey(referenceKey(candidate.candidate))}
                />
              </li>
            ))}
          </ol>
        )}
      </section>

      {view.selection ? (
        <section className="card" aria-labelledby="selection-record-heading">
          <h2 id="selection-record-heading">Recorded candidate decision</h2>
          <p><strong>{referenceLabel(view.selection.candidate)}</strong></p>
          <p>{view.selection.rationale}</p>
          <dl className="kv">
            <div><dt>Decision record</dt><dd className="tnum">{view.selection.id}</dd></div>
            <div><dt>Recorded</dt><dd>{formatTime(view.selection.recorded_at)}</dd></div>
            <div><dt>Ranking policy</dt><dd className="tnum">{view.selection.ranking_policy_identity}</dd></div>
          </dl>
          <IdentityList title="Evidence identities at decision time" identities={view.selection.evidence_identities} />
          <h3>Alternatives retained</h3>
          <ul>
            {view.selection.alternatives.map((alternative) => (
              <li key={referenceKey(alternative.candidate)}>
                {referenceLabel(alternative.candidate)} · {alternative.eligibility}
                {alternative.reasons.length > 0 && <ul>{alternative.reasons.map((reason) => <li key={reason}>{reason}</li>)}</ul>}
              </li>
            ))}
          </ul>
        </section>
      ) : (
        <form className="card candidate-decision-form" onSubmit={(event) => { event.preventDefault(); void submitDecision(); }}>
          <h2>Record your decision</h2>
          <p>Choose an eligible candidate above and explain why it is selected. This creates a durable decision record; it does not qualify or activate a strategy.</p>
          <label htmlFor="qualification-track">Qualification claim</label>
          <select
            id="qualification-track"
            value={qualificationTrack}
            onChange={(event) => setQualificationTrack(event.target.value as QualificationTrack)}
            disabled={busy}
            aria-describedby="qualification-track-help"
          >
            <option value="symbol_specific">Symbol-specific qualification</option>
            <option value="cross_symbol_generalization">Cross-symbol generalization</option>
          </select>
          <p id="qualification-track-help" className="muted">
            Symbol-specific requires this symbol's own evidence. Cross-symbol generalization also requires the declared panel breadth. Both retain correctness, provenance, execution safety, sensitivity, and family-exposure gates.
          </p>
          <label htmlFor="candidate-rationale">Decision rationale</label>
          <textarea
            id="candidate-rationale"
            value={rationale}
            onChange={(event) => setRationale(event.target.value)}
            rows={4}
            required
            maxLength={4000}
            aria-describedby="candidate-rationale-help"
          />
          <p id="candidate-rationale-help" className="muted">Explain the decision using the evidence shown above.</p>
          <button type="submit" className="button button--primary" disabled={busy || view.qualification_track !== qualificationTrack || !candidateKey || !rationale.trim()}>
            {busy ? "Saving decision…" : "Record candidate decision"}
          </button>
        </form>
      )}

      <section className="card" aria-labelledby="handoff-heading">
        <h2 id="handoff-heading">Qualification handoff</h2>
        <p>Preparing a handoff records an immutable evidence manifest. It does not admit a package, start qualification, or grant trading authority.</p>
        {view.handoff.manifest ? (
          <dl className="kv">
            <div><dt>Manifest</dt><dd className="tnum">{view.handoff.manifest.id}</dd></div>
            <div><dt>Content identity</dt><dd className="tnum">{view.handoff.manifest.content_identity}</dd></div>
            <div><dt>Prepared</dt><dd>{formatTime(view.handoff.manifest.prepared_at)}</dd></div>
            <div><dt>Manifest state</dt><dd>Immutable · prepared for later qualification review</dd></div>
          </dl>
        ) : (
          <>
            {view.handoff.blocking_reasons.length > 0 && (
              <div className="status-callout tone-blocked" role="note">
                <p className="status-callout__label">Handoff is blocked</p>
                <ul>{view.handoff.blocking_reasons.map((reason) => <li key={reason}>{reason}</li>)}</ul>
              </div>
            )}
            <button
              type="button"
              className="button button--primary"
              onClick={() => void prepareHandoff()}
              disabled={busy || !view.selection || !view.handoff.eligible}
            >
              {busy ? "Preparing manifest…" : "Prepare handoff manifest"}
            </button>
          </>
        )}
      </section>
    </div>
  );
}

function CandidateCard({
  candidate,
  index,
  selected,
  disabled,
  onSelect,
}: {
  candidate: CandidateDecisionCandidate;
  index: number;
  selected: boolean;
  disabled: boolean;
  onSelect: () => void;
}) {
  const headingId = `candidate-outcome-${index}`;
  return (
    <article className="card candidate-decision-card" aria-labelledby={headingId}>
      <div className="candidate-decision-card__heading">
        <h3 id={headingId}>{candidate.symbol} · {referenceLabel(candidate.candidate)}</h3>
        <span className={`badge state-${candidate.eligibility}`}>{candidate.eligibility}</span>
      </div>
      <dl className="kv">
        <div><dt>Configuration identity</dt><dd className="tnum">{candidate.configuration_identity}</dd></div>
      </dl>

      {candidate.eligibility === "eligible" ? (
        <label className="candidate-decision-card__choice">
          <input
            type="radio"
            name="candidate-decision-choice"
            aria-label={`Select candidate ${candidate.candidate.candidate_ordinal + 1}, ${candidate.symbol}`}
            checked={selected}
            disabled={disabled}
            onChange={onSelect}
          />
          Select this eligible candidate
        </label>
      ) : (
        <p className="muted">This candidate is not selectable.</p>
      )}

      {candidate.eligibility_reasons.length > 0 && (
        <section aria-label="Eligibility reasons">
          <h4>Eligibility reasons</h4>
          <ul>{candidate.eligibility_reasons.map((reason) => <li key={reason}>{reason}</li>)}</ul>
        </section>
      )}

      <section aria-label="Candidate gates">
        <h4>Gate outcomes</h4>
        {candidate.gates.length === 0 ? <p>No gate details were supplied.</p> : (
          <ul>{candidate.gates.map((gate) => (
            <li key={gate.id}><strong>{gate.label}: {gate.state}</strong> · {gate.reason}</li>
          ))}</ul>
        )}
      </section>

      {candidate.practical_equivalence && (
        <p><strong>Practical-equivalence group:</strong> {candidate.practical_equivalence.group}. {candidate.practical_equivalence.summary}</p>
      )}
      {candidate.dsr && (
        <section aria-label="Multiple-testing evidence">
          <h4>Multiple-testing credibility</h4>
          <dl className="kv">
            <div><dt>Evaluation</dt><dd>{candidate.dsr.status === "EVALUATED" ? "Evaluated" : "Not evaluated"}</dd></div>
            <div><dt>DSR probability (0–1)</dt><dd>{candidate.dsr.dsr_probability ?? "Unavailable"}</dd></div>
            <div><dt>Required probability (0–1)</dt><dd>{candidate.dsr.threshold ?? "Unavailable"}</dd></div>
            <div><dt>Known unique inspected configurations</dt><dd>{candidate.dsr.nonduplicated_trial_count}</dd></div>
            <div><dt>Search family trials</dt><dd>{candidate.dsr.family_trial_count}</dd></div>
            <div><dt>Method</dt><dd>{candidate.dsr.semantics || "Unavailable"}</dd></div>
            <div><dt>Inspection inventory identity</dt><dd className="tnum">{candidate.dsr.exposure_snapshot_identity ?? "Unavailable"}</dd></div>
          </dl>
          {candidate.dsr.blockers.length > 0 && <ul>{candidate.dsr.blockers.map((reason) => <li key={reason}>{reason}</li>)}</ul>}
        </section>
      )}
      {candidate.plateau && (
        <p><strong>Plateau and stability:</strong> {candidate.plateau.state}. {candidate.plateau.summary}</p>
      )}
      {candidate.fixed_assumptions.length > 0 && (
        <section aria-label="Fixed assumptions">
          <h4>Fixed assumptions</h4>
          <dl className="kv">{candidate.fixed_assumptions.map((item) => <div key={item.label}><dt>{item.label}</dt><dd>{item.value}</dd></div>)}</dl>
        </section>
      )}
      <IdentityList title="Candidate evidence identities" identities={candidate.evidence_identities} />
    </article>
  );
}

function IdentityList({ title, identities }: { title: string; identities: Record<string, string> }) {
  const entries = Object.entries(identities);
  return (
    <section className="candidate-identities" aria-label={title}>
      <h3>{title}</h3>
      {entries.length === 0 ? <p>None supplied</p> : (
        <dl className="kv">{entries.map(([name, value]) => <div key={name}><dt>{name.replaceAll("_", " ")}</dt><dd className="tnum">{value}</dd></div>)}</dl>
      )}
    </section>
  );
}

function referenceKey(reference: CandidateReference): string {
  return `${reference.job_id}:${reference.candidate_ordinal}:${reference.result_id}`;
}
