import type { OperatorControlsPresentation, OperationsPort, SafetyPosturePresentation } from "./port";
import type { TestnetReportPresentation } from "./testnet-report";

function formatApiErrorDetail(detail: unknown): string | undefined {
  if (typeof detail === "string" && detail.trim()) return detail;
  if (Array.isArray(detail)) {
    const messages = detail
      .map((item) => {
        if (item === null || typeof item !== "object") return String(item);
        const record = item as Record<string, unknown>;
        const message = typeof record.msg === "string" ? record.msg : undefined;
        const location = Array.isArray(record.loc)
          ? record.loc.filter((part) => part !== "body").map(String).join(".")
          : "";
        if (!message) return undefined;
        return location ? `${location}: ${message}` : message;
      })
      .filter((message): message is string => Boolean(message));
    return messages.length > 0 ? messages.join("; ") : undefined;
  }
  if (detail !== null && typeof detail === "object") {
    const record = detail as Record<string, unknown>;
    if (typeof record.message === "string") return record.message;
    if (typeof record.msg === "string") return record.msg;
  }
  return undefined;
}

async function jsonResponse<T>(request: Promise<Response>): Promise<T> {
  const response = await request;
  if (!response.ok) {
    let detail: unknown;
    try {
      const body = (await response.json()) as { detail?: unknown };
      detail = body.detail;
    } catch {
      detail = undefined;
    }
    throw new Error(
      formatApiErrorDetail(detail) ?? `Operations service returned ${response.status}`,
    );
  }
  return (await response.json()) as T;
}

export class FastApiOperationsClient implements OperationsPort {
  getSafetyPosture(): Promise<SafetyPosturePresentation> {
    return jsonResponse(fetch("/api/studio/safety-posture"));
  }

  getOperatorControls(): Promise<OperatorControlsPresentation> {
    return jsonResponse(fetch("/api/studio/operator-controls"));
  }
  getTestnetReport(): Promise<TestnetReportPresentation> {
    return jsonResponse(fetch("/api/studio/testnet-reports/latest"));
  }
}
