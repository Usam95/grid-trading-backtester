import type { ResearchResultCatalogueItem } from "./port";

export type ResultsJobTypeFilter = "all" | ResearchResultCatalogueItem["job_type"];
export type ResultsLifecycleFilter = "all" | ResearchResultCatalogueItem["lifecycle"];
export type ResultsSort = "updated_desc" | "created_desc" | "job_type" | "lifecycle";

export interface ResultsQuery {
  jobType: ResultsJobTypeFilter;
  lifecycle: ResultsLifecycleFilter;
  sort: ResultsSort;
}

export const DEFAULT_RESULTS_QUERY: ResultsQuery = {
  jobType: "all",
  lifecycle: "all",
  sort: "updated_desc",
};

/**
 * Presentation-only catalogue filtering. Every compared field is already a
 * typed backend fact; this function never reads candidate metrics, gates, or
 * eligibility and therefore cannot become a browser-owned ranking policy.
 */
export function filterAndSortResults(
  items: readonly ResearchResultCatalogueItem[],
  query: ResultsQuery,
): ResearchResultCatalogueItem[] {
  const filtered = items.filter((item) =>
    (query.jobType === "all" || item.job_type === query.jobType) &&
    (query.lifecycle === "all" || item.lifecycle === query.lifecycle),
  );
  return [...filtered].sort((left, right) => {
    if (query.sort === "updated_desc") {
      return Date.parse(right.updated_at) - Date.parse(left.updated_at);
    }
    if (query.sort === "created_desc") {
      return Date.parse(right.created_at) - Date.parse(left.created_at);
    }
    const field = query.sort === "job_type" ? "job_type" : "lifecycle";
    return left[field].localeCompare(right[field]) || left.job_id.localeCompare(right.job_id);
  });
}
