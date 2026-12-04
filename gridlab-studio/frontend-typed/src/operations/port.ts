import type { components } from "../api/schema";

export type SafetyPosturePresentation =
  components["schemas"]["SafetyPosturePresentation"];
export type OperatorControlsPresentation =
  components["schemas"]["OperatorControlsPresentation"];

export interface OperationsPort {
  getSafetyPosture(): Promise<SafetyPosturePresentation>;
  getOperatorControls(): Promise<OperatorControlsPresentation>;
}
