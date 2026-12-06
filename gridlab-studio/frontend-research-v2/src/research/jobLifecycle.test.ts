import { describe, expect, it } from "vitest";

import {
  isArchiveSyncJobActive,
  isDurableResearchJobActive,
  isResearchBenchmarkJobActive,
  isResearchSearchJobActive,
  isTicket16CandidateEvidenceJobActive,
} from "./jobLifecycle";

describe("job-family lifecycle predicates", () => {
  it("keeps activity checks tied to each job family's lifecycle type", () => {
    expect(isResearchSearchJobActive("RESUMABLE")).toBe(true);
    expect(isResearchBenchmarkJobActive("CANCELLING")).toBe(true);
    expect(isArchiveSyncJobActive("CANCELLING")).toBe(true);
    expect(isTicket16CandidateEvidenceJobActive("RESUMABLE")).toBe(true);
    expect(isDurableResearchJobActive({ family: "search", lifecycle_status: "RESUMABLE" })).toBe(true);
    expect(isDurableResearchJobActive({ family: "benchmark", lifecycle_status: "FAILED" })).toBe(false);

    // @ts-expect-error Ticket 16 evidence jobs have no CANCELLING status.
    isTicket16CandidateEvidenceJobActive("CANCELLING");
  });
});
