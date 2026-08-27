import { DESTINATION_META } from "../research/destinations";
import { WORKFLOW_DESTINATIONS, type WorkflowDestination } from "../research/port";
import { projectHref } from "../routing";

/**
 * The primary horizontal workflow navigation: Data, Research, Results,
 * Candidates in that exact order. It is the main navigation of the app, not an
 * appendage to a Classic sidebar. At narrow widths it scrolls horizontally
 * without hiding the current destination.
 */
export function WorkflowNav({
  projectId,
  active,
  onNavigate,
}: {
  projectId: string;
  active: WorkflowDestination;
  onNavigate: (destination: WorkflowDestination) => void;
}) {
  return (
    <nav className="workflow-nav" aria-label="Research workflow">
      <ol>
        {WORKFLOW_DESTINATIONS.map((destination, index) => (
          <li key={destination}>
            <a
              href={projectHref(projectId, destination)}
              className={active === destination ? "workflow-nav__link is-active" : "workflow-nav__link"}
              aria-current={active === destination ? "page" : undefined}
              onClick={() => onNavigate(destination)}
            >
              <span className="workflow-nav__index" aria-hidden="true">{index + 1}</span>
              {DESTINATION_META[destination].label}
            </a>
          </li>
        ))}
      </ol>
    </nav>
  );
}
