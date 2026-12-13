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
      "Choose a market and historical period.",
  },
  research: {
    label: "Research",
    summary:
      "Set up a strategy, choose benchmarks, and plan a run.",
  },
  results: {
    label: "Results",
    summary:
      "Review runs, compare performance, and inspect evidence.",
  },
  candidates: {
    label: "Candidates",
    summary:
      "Review eligible strategies and prepare a handoff.",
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
