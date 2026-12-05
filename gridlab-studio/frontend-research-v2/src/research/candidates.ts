/**
 * Ticket 60 candidate decision projection. These are presentation contracts
 * only: ordering, eligibility, gate outcomes, evidence identity, and handoff
 * readiness are supplied by the backend.
 */
export type CandidateReference = {
  job_id: string;
  candidate_ordinal: number;
  result_id: string;
};

export type QualificationTrack =
  | "symbol_specific"
  | "cross_symbol_generalization";

export type CandidateDecisionGate = {
  id: string;
  label: string;
  state: "passed" | "failed" | "unavailable";
  reason: string;
};

export type CandidateDecisionAlternative = {
  candidate: CandidateReference;
  eligibility: "eligible" | "rejected";
  reasons: string[];
};

export type CandidateDecisionCandidate = {
  candidate: CandidateReference;
  symbol: string;
  configuration_identity: string;
  eligibility: "eligible" | "rejected";
  eligibility_reasons: string[];
  gates: CandidateDecisionGate[];
  evidence_identities: Record<string, string>;
  fixed_assumptions: Array<{ label: string; value: string }>;
  practical_equivalence?: { group: string; summary: string } | null;
  plateau?: { state: string; summary: string } | null;
  dsr?: {
    status: "EVALUATED" | "NOT_EVALUATED";
    eligible: boolean;
    dsr_probability: number | null;
    threshold: number | null;
    nonduplicated_trial_count: number;
    family_trial_count: number;
    exposure_snapshot_identity: string | null;
    semantics: string;
    blockers: string[];
  } | null;
};

export type CandidateSelectionRecord = {
  id: string;
  candidate: CandidateReference;
  rationale: string;
  recorded_at: string;
  qualification_track?: QualificationTrack | null;
  qualification_policy_id?: string | null;
  ranking_policy_identity: string;
  evidence_identities: Record<string, string>;
  alternatives: CandidateDecisionAlternative[];
};

export type CandidateHandoffManifest = {
  id: string;
  content_identity: string;
  prepared_at: string;
  selection_id: string;
  immutable: true;
};

export type ResearchCandidateDecisionView = {
  project_id: string;
  project_revision: number;
  search_family_identity: string;
  qualification_track: QualificationTrack;
  qualification_policy_id: string;
  ranking_policy: { identity: string; description: string };
  evidence_identities: Record<string, string>;
  candidates: CandidateDecisionCandidate[];
  selection: CandidateSelectionRecord | null;
  handoff: {
    eligible: boolean;
    blocking_reasons: string[];
    manifest: CandidateHandoffManifest | null;
  };
};

export type RecordCandidateDecisionRequest = {
  expected_revision: number;
  candidate: CandidateReference;
  qualification_track: QualificationTrack;
  qualification_policy_id: string;
  rationale: string;
};

export type PrepareCandidateHandoffRequest = {
  expected_revision: number;
  selection_id: string;
};

export interface ResearchCandidatesPort {
  getCandidateDecisionView(
    projectId: string,
    qualificationTrack?: QualificationTrack,
  ): Promise<ResearchCandidateDecisionView>;
  recordCandidateDecision(
    projectId: string,
    request: RecordCandidateDecisionRequest,
  ): Promise<CandidateSelectionRecord>;
  prepareCandidateHandoff(
    projectId: string,
    request: PrepareCandidateHandoffRequest,
  ): Promise<CandidateHandoffManifest>;
}
