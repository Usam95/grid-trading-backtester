import type { LifecycleState, WorkflowDestination } from "./port";

export interface DestinationMeta {
  readonly label: string;
  /** Honest placeholder copy: what a later ticket will add here, no fabricated data. */
  readonly summary: string;
  readonly upcoming: string;
}

/**
 * Presentation metadata for the four ordered destinations. Every "empty" copy
 * is explicit that the workflow is not yet built here — it never implies a
 * dataset, run, gate, metric, or candidate exists.
 */
export const DESTINATION_META: Record<WorkflowDestination, DestinationMeta> = {
  data: {
    label: "Data",
    summary:
      "Choose the backend-verified market data this project will replay. Availability, gaps, and admissibility stay backend-owned.",
    upcoming:
      "A later ticket adds real dataset inventory and selection here. Nothing is selected yet, and no dataset is implied.",
  },
  research: {
    label: "Research",
    summary:
      "Configure the regime-aware strategy and run durable parameter search. The backend performs every financial calculation.",
    upcoming:
      "A later ticket adds guided configuration and durable search here. No configuration, benchmark, or run exists yet.",
  },
  results: {
    label: "Results",
    summary:
      "Review completed runs, evidence, and robustness. V2 renders backend results; it never recomputes a metric.",
    upcoming:
      "A later ticket consolidates completed results and evidence here. There are no results, gates, or metrics to show yet.",
  },
  candidates: {
    label: "Candidates",
    summary:
      "Record candidate decisions and prepare handoff. No Paper, Testnet, or live authority is granted anywhere in Research Studio.",
    upcoming:
      "A later ticket records candidate decisions here. No eligibility, promotion, or handoff is claimed yet.",
  },
};

export const LIFECYCLE_LABELS: Record<LifecycleState, string> = {
  draft: "Draft",
  ready: "Ready",
  running: "Running",
  completed: "Completed",
  candidate_selected: "Candidate selected",
  handed_off: "Handed off",
};

export function lifecycleLabel(state: string): string {
  return (LIFECYCLE_LABELS as Record<string, string>)[state] ?? state.replace(/_/g, " ");
}
