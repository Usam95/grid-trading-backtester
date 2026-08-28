import type { LifecycleState, WorkflowDestination } from "./port";
import type { StepTone } from "./workflow";

export interface DestinationMeta {
  readonly label: string;
  /** Honest one-line purpose of the destination. Never implies data exists. */
  readonly summary: string;
}

/**
 * Presentation metadata for the four ordered destinations. Copy states each
 * destination's purpose only — it never implies a dataset, run, gate, metric, or
 * candidate exists. Current readiness is derived separately in `workflow.ts`
 * from real backend facts.
 */
export const DESTINATION_META: Record<WorkflowDestination, DestinationMeta> = {
  data: {
    label: "Data",
    summary:
      "Choose the backend-verified market data this project will replay. Availability, gaps, and admissibility stay backend-owned.",
  },
  research: {
    label: "Research",
    summary:
      "Configure the regime-aware strategy with guided defaults or inspect the complete backend catalogue before research runs.",
  },
  results: {
    label: "Results",
    summary:
      "Review completed runs, evidence, and robustness. V2 renders backend results; it never recomputes a metric.",
  },
  candidates: {
    label: "Candidates",
    summary:
      "Record candidate decisions and prepare handoff. No Paper, Testnet, or live authority is granted anywhere in Research Studio.",
  },
};

/**
 * Non-colour glyph for a step tone, so state is legible without relying on
 * colour alone (paired with the visible text label everywhere it is used).
 */
export const STEP_TONE_ICON: Record<StepTone, string> = {
  action: "●",
  waiting: "○",
  done: "✓",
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
