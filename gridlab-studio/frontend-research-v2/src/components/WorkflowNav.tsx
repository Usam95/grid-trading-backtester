import { DESTINATION_META, STEP_TONE_ICON } from "../research/destinations";
import { WORKFLOW_DESTINATIONS, type WorkflowDestination } from "../research/port";
import type { StepState } from "../research/workflow";
import { projectHref } from "../routing";

/**
 * The primary ordered workflow: Data → Research → Results → Candidates. It is
 * the main navigation of the app, not an appendage to a Classic sidebar.
 *
 * Each step exposes its exact backend-derived state (e.g. "Action required",
 * "Waiting for data") in text with a non-colour glyph, so the current and
 * blocked steps are distinguishable without relying on colour. At narrow widths
 * the cards wrap so every destination stays visible.
 */
export function WorkflowNav({
  projectId,
  active,
  states,
  onNavigate,
}: {
  projectId: string;
  active: WorkflowDestination;
  states: Record<WorkflowDestination, StepState>;
  onNavigate: (destination: WorkflowDestination) => void;
}) {
  return (
    <nav className="workflow-nav" aria-label="Research workflow">
      <ol>
        {WORKFLOW_DESTINATIONS.map((destination, index) => {
          const step = states[destination];
          const isActive = active === destination;
          return (
            <li key={destination}>
              <a
                href={projectHref(projectId, destination)}
                className={`workflow-step${isActive ? " is-active" : ""} tone-${step.tone}`}
                aria-current={isActive ? "page" : undefined}
                onClick={() => onNavigate(destination)}
              >
                <span className="workflow-step__index" aria-hidden="true">{index + 1}</span>
                <span className="workflow-step__body">
                  <span className="workflow-step__label">{DESTINATION_META[destination].label}</span>
                  <span className="workflow-step__purpose">{DESTINATION_META[destination].summary}</span>
                  <span className="workflow-step__state">
                    <span className="workflow-step__glyph" aria-hidden="true">
                      {STEP_TONE_ICON[step.tone]}
                    </span>
                    {step.label}
                  </span>
                </span>
              </a>
            </li>
          );
        })}
      </ol>
    </nav>
  );
}
