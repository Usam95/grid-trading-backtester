import type { components } from "../api/schema";
import type { TestnetReportPresentation } from "./testnet-report";

export type SafetyPosturePresentation =
  components["schemas"]["SafetyPosturePresentation"];
export type OperatorControlsPresentation =
  components["schemas"]["OperatorControlsPresentation"];

export type EvidenceBundle = components["schemas"]["EvidenceBundle"];
export type EvidenceRecipe = components["schemas"]["EvidenceRecipe"];

export interface OperationsPort {
  getSafetyPosture(): Promise<SafetyPosturePresentation>;
  getOperatorControls(): Promise<OperatorControlsPresentation>;
  getTestnetReport?(): Promise<TestnetReportPresentation>;
  listEvidenceBundles?(): Promise<EvidenceBundle[]>;
  downloadEvidenceBundle?(bundle: EvidenceBundle): Promise<Blob>;
  listEvidenceRecipes?(): Promise<EvidenceRecipe[]>;
  buildEvidenceBundle?(recipe: EvidenceRecipe): Promise<EvidenceBundle>;
}
