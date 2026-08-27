import { DESTINATION_META, STEP_TONE_ICON } from "../research/destinations";
import type { ResearchProject, WorkflowDestination } from "../research/port";
import { boundReference, type StepState } from "../research/workflow";

/**
 * The active destination panel. It leads with one heading, the exact backend
 * state for this step, and one primary next action. It never fabricates a
 * dataset, run, result, gate, metric, or candidate: a not-yet-built capability
 * is presented as an explicit, disabled action, and a blocked step offers a real
 * navigation to the prerequisite destination.
 */
export function DestinationPanel({
  destination,
  project,
  state,
  onNavigate,
}: {
  destination: WorkflowDestination;
  project: ResearchProject;
  state: StepState;
  onNavigate: (destination: WorkflowDestination) => void;
}) {
  const meta = DESTINATION_META[destination];
  const reference = boundReference(project, destination);
  return (
    <section className="card destination" aria-labelledby="destination-heading">
      <p className="eyebrow">Destination</p>
      <h2 id="destination-heading">{meta.label}</h2>
      <p className="destination__summary">{meta.summary}</p>

      <div className={`status-callout tone-${state.tone}`} role="note">
        <p className="status-callout__label">
          <span className="status-callout__glyph" aria-hidden="true">{STEP_TONE_ICON[state.tone]}</span>
          {state.label}
        </p>
        <p className="status-callout__detail">{state.detail}</p>
      </div>

      <div className="destination__actions">
        {state.prerequisite ? (
          <button
            type="button"
            className="button button--primary"
            onClick={() => onNavigate(state.prerequisite as WorkflowDestination)}
          >
            {state.action}
          </button>
        ) : (
          <>
            <button type="button" className="button button--primary" disabled aria-describedby="destination-pending">
              {state.action}
            </button>
            <p id="destination-pending" className="destination__pending muted">
              This capability arrives in a later ticket. Nothing here is assumed to exist yet.
            </p>
          </>
        )}
      </div>

      <dl className="kv">
        <div>
          <dt>Bound record</dt>
          <dd className="tnum">{reference ?? "None"}</dd>
        </div>
      </dl>
    </section>
  );
}
