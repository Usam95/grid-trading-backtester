export type EvidencePassOutcome = "Passed" | "Failed" | "Not evaluated" | "Not reported";

export function evidenceValue(value: unknown): string {
  if (value === null || value === undefined || value === "") return "Unavailable";
  return String(value);
}

export function evidencePassOutcome(value: unknown): EvidencePassOutcome {
  if (value === true) return "Passed";
  if (value === false) return "Failed";
  if (value === null) return "Not evaluated";
  return "Not reported";
}

export function backendStatusValue(value: unknown): string {
  return typeof value === "string" && value.length > 0 ? value : "Not reported";
}
