import { DESTINATION_META } from "../research/destinations";
import type { ResearchProject, WorkflowDestination } from "../research/port";

const REFERENCE_FIELD: Record<WorkflowDestination, keyof NonNullable<ResearchProject["references"]>> = {
  data: "data",
  research: "configuration",
  results: "results",
  candidates: "candidate",
};

/**
 * Honest empty destination state. It explains what a later ticket will add and
 * never fabricates a dataset, job, result, gate, metric, or eligibility.
 */
export function DestinationPanel({
  destination,
  project,
}: {
  destination: WorkflowDestination;
  project: ResearchProject;
}) {
  const meta = DESTINATION_META[destination];
  const reference = project.references?.[REFERENCE_FIELD[destination]] ?? undefined;
  return (
    <section className="card destination" aria-labelledby="destination-heading">
      <p className="eyebrow">Destination</p>
      <h2 id="destination-heading">{meta.label}</h2>
      <p className="destination__summary">{meta.summary}</p>
      <div className="destination__empty" role="note">
        <p className="destination__empty-title">Not built here yet</p>
        <p>{meta.upcoming}</p>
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
