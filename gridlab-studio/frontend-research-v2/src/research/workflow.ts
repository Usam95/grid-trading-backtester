import type { ResearchProject, WorkflowDestination } from "./port";

/**
 * Derived, backend-honest state for one workflow destination.
 *
 * Every field is computed only from real backend facts already on the project
 * record — the bound `references` and `lifecycle_state`. Nothing here invents a
 * dataset, run, result, metric, gate, or candidate. `available` stays `false`
 * until the destination's own feature ticket lands, so the shell can present an
 * honest "arrives later" affordance without implying the capability exists.
 */
export type StepTone = "action" | "waiting" | "done";

export interface StepState {
  /** Short, colour-independent state label, e.g. "Action required". */
  readonly label: string;
  /** One-line explanation of the real current/blocked condition. */
  readonly detail: string;
  /** Non-colour severity used for icons and text prefixes, never colour alone. */
  readonly tone: StepTone;
  /** Whether this destination's interactive capability exists yet. */
  readonly available: boolean;
  /** The primary next action label for this destination. */
  readonly action: string;
  /**
   * The upstream destination the operator should visit next when this step is
   * blocked. When set, the primary action is a real navigation to it; when
   * absent, the destination owns its own (later-ticket) action.
   */
  readonly prerequisite?: WorkflowDestination;
}

const REFERENCE_FIELD: Record<WorkflowDestination, keyof NonNullable<ResearchProject["references"]>> = {
  data: "data",
  research: "configuration",
  results: "results",
  candidates: "candidate",
};

/** The exact backend reference bound to a destination, or `undefined`. */
export function boundReference(
  project: ResearchProject,
  destination: WorkflowDestination,
): string | undefined {
  return project.references?.[REFERENCE_FIELD[destination]] ?? undefined;
}

/**
 * Compute the honest state of every destination for a project. The phrasing of
 * the blocked labels ("Action required", "Waiting for data", "No experiments",
 * "No candidates") is the approved UI-contract vocabulary.
 */
export function workflowState(project: ResearchProject): Record<WorkflowDestination, StepState> {
  const hasData = boundReference(project, "data") !== undefined;
  const hasResearch = boundReference(project, "research") !== undefined;
  const hasBenchmark = Boolean(project.references?.benchmark);
  const hasResults = boundReference(project, "results") !== undefined;
  const hasCandidate = boundReference(project, "candidates") !== undefined;

  return {
    data: hasData
      ? {
          label: "Dataset bound",
          detail: "A backend-verified dataset is bound to this project.",
          tone: "done",
          available: false,
          action: "Review dataset",
        }
      : {
          label: "Action required",
          detail: "No dataset is selected. Choose backend-verified market data to begin.",
          tone: "action",
          available: false,
          action: "Select dataset",
        },
    research: hasResearch
      ? {
          label: hasBenchmark ? "Strategy and benchmarks saved" : "Choose benchmarks",
          detail: hasBenchmark ? "Review a run plan when you are ready." : "Your strategy is saved. Choose a baseline to compare it with.",
          tone: hasBenchmark ? "done" : "action",
          available: true,
          action: hasBenchmark ? "Review a run plan" : "Choose benchmarks",
        }
      : hasData
        ? {
            label: "Ready to configure",
            detail: "Data is selected. Configure the regime-aware strategy before starting research.",
            tone: "action",
            available: true,
            action: "Configure strategy",
          }
        : {
            label: "Waiting for data",
            detail: "Select a dataset before configuring the regime-aware strategy.",
            tone: "waiting",
            available: false,
            action: "Go to Data",
            prerequisite: "data",
          },
    results: hasResults
      ? {
          label: "Results available",
          detail: "Completed runs are recorded for this project.",
          tone: "done",
          available: false,
          action: "Review results",
        }
      : {
          label: "No experiments",
          detail: "Run research to produce completed results and evidence.",
          tone: "waiting",
          available: false,
          action: "Go to Research",
          prerequisite: "research",
        },
    candidates: hasCandidate
      ? {
          label: "Candidate recorded",
          detail: "A candidate decision is recorded for this project.",
          tone: "done",
          available: false,
          action: "Review candidate",
        }
      : {
          label: "No candidates",
          detail: "Complete results before recording a candidate decision.",
          tone: "waiting",
          available: false,
          action: "Go to Results",
          prerequisite: "results",
        },
  };
}
