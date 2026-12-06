import type {
  ArchiveSyncJob,
  ResearchBenchmarkJob,
  ResearchDurableJobSummary,
  ResearchSearchJob,
  Ticket16CandidateEvidenceJob,
} from "./port";

const ACTIVE_SEARCH_JOB_STATUSES: ReadonlySet<ResearchSearchJob["status"]> = new Set([
  "QUEUED",
  "RUNNING",
  "RESUMABLE",
  "CANCELLING",
]);

const ACTIVE_BENCHMARK_JOB_STATUSES: ReadonlySet<ResearchBenchmarkJob["status"]> = new Set([
  "QUEUED",
  "RUNNING",
  "RESUMABLE",
  "CANCELLING",
]);

const ACTIVE_DURABLE_SEARCH_STATUSES: ReadonlySet<ResearchDurableJobSummary["lifecycle_status"]> = new Set([
  "QUEUED",
  "RUNNING",
  "RESUMABLE",
  "CANCELLING",
]);

const ACTIVE_DURABLE_BENCHMARK_STATUSES: ReadonlySet<ResearchDurableJobSummary["lifecycle_status"]> = new Set([
  "QUEUED",
  "RUNNING",
  "RESUMABLE",
  "CANCELLING",
]);

const ACTIVE_ARCHIVE_SYNC_STATUSES: ReadonlySet<ArchiveSyncJob["status"]> = new Set([
  "QUEUED",
  "RUNNING",
  "CANCELLING",
]);

const ACTIVE_TICKET16_STATUSES: ReadonlySet<Ticket16CandidateEvidenceJob["status"]> = new Set([
  "QUEUED",
  "RUNNING",
  "RESUMABLE",
]);

export function isResearchSearchJobActive(status: ResearchSearchJob["status"]): boolean {
  return ACTIVE_SEARCH_JOB_STATUSES.has(status);
}

export function isResearchBenchmarkJobActive(status: ResearchBenchmarkJob["status"]): boolean {
  return ACTIVE_BENCHMARK_JOB_STATUSES.has(status);
}

export function isDurableResearchJobActive(
  job: Pick<ResearchDurableJobSummary, "family" | "lifecycle_status">,
): boolean {
  return job.family === "search"
    ? ACTIVE_DURABLE_SEARCH_STATUSES.has(job.lifecycle_status)
    : ACTIVE_DURABLE_BENCHMARK_STATUSES.has(job.lifecycle_status);
}

export function isArchiveSyncJobActive(status: ArchiveSyncJob["status"]): boolean {
  return ACTIVE_ARCHIVE_SYNC_STATUSES.has(status);
}

export function isTicket16CandidateEvidenceJobActive(
  status: Ticket16CandidateEvidenceJob["status"],
): boolean {
  return ACTIVE_TICKET16_STATUSES.has(status);
}
