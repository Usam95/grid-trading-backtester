import type { EvidenceBundle, EvidenceRecipe, OperatorControlsPresentation, OperationsPort, SafetyPosturePresentation } from "./port";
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
  listEvidenceRecipes(): Promise<EvidenceRecipe[]> {
    return jsonResponse(fetch("/api/studio/runtime-evidence/recipes"));
  }

  buildEvidenceBundle(recipe: EvidenceRecipe): Promise<EvidenceBundle> {
    if (!/^[a-f0-9]{64}$/.test(recipe.sha256)) return Promise.reject(new Error("Invalid recipe checksum"));
    return jsonResponse(fetch(
      `/api/studio/runtime-evidence/recipes/${encodeURIComponent(recipe.id)}/build?sha256=${recipe.sha256}`,
      { method: "POST" },
    ));
  }

  listEvidenceBundles(): Promise<EvidenceBundle[]> {
    return jsonResponse(fetch("/api/studio/runtime-evidence/bundles"));
  }

  async downloadEvidenceBundle(bundle: EvidenceBundle): Promise<Blob> {
    if (!/^[a-f0-9]{64}$/.test(bundle.sha256)) throw new Error("Invalid evidence checksum");
    const response = await fetch(
      `/api/studio/runtime-evidence/bundles/${encodeURIComponent(bundle.id)}/download?sha256=${bundle.sha256}`,
    );
    if (!response.ok) throw new Error(`Evidence download returned ${response.status}`);
    if (response.headers.get("X-Evidence-SHA256") !== bundle.sha256)
      throw new Error("Evidence checksum header mismatch");
    const bytes = await response.arrayBuffer();
    const digest = await crypto.subtle.digest("SHA-256", bytes);
    const actual = Array.from(new Uint8Array(digest), (byte) => byte.toString(16).padStart(2, "0")).join("");
    if (actual !== bundle.sha256) throw new Error("Evidence checksum mismatch");
    return new Blob([bytes], { type: "application/zip" });
  }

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
