import { describe, expect, it } from "vitest";

import type { ResearchResultCatalogueItem } from "./port";
import { filterAndSortResults, type ResultsQuery } from "./results";

function item(
  jobId: string,
  jobType: ResearchResultCatalogueItem["job_type"],
  lifecycle: ResearchResultCatalogueItem["lifecycle"],
  updatedAt: string,
): ResearchResultCatalogueItem {
  return {
    job_id: jobId,
    job_type: jobType,
    result_type: "none",
    lifecycle,
    source_status: lifecycle.toUpperCase(),
    created_at: "2026-08-30T08:00:00Z",
    updated_at: updatedAt,
    progress: lifecycle === "completed" ? 100 : 50,
    phase: lifecycle,
    identities: { project: "project-57", job: jobId },
    provenance: { computed: false, source: "test" },
    candidates: [],
    links: { project: "/projects/project-57", detail: `/jobs/${jobId}` },
  };
}

const ITEMS = [
  item("search-completed", "parameter_search_family", "completed", "2026-08-30T10:00:00Z"),
  item("selected-running", "selected_configuration_run", "running", "2026-08-30T11:00:00Z"),
  item("benchmark-failed", "benchmark", "failed", "2026-08-30T09:00:00Z"),
];

describe("Results catalogue view model", () => {
  it("filters only on typed backend lifecycle and job-family fields", () => {
    const query: ResultsQuery = {
      jobType: "parameter_search_family",
      lifecycle: "completed",
      sort: "updated_desc",
    };
    expect(filterAndSortResults(ITEMS, query).map((entry) => entry.job_id)).toEqual([
      "search-completed",
    ]);
  });

  it("sorts timestamps without ranking candidates or returns", () => {
    const query: ResultsQuery = { jobType: "all", lifecycle: "all", sort: "updated_desc" };
    expect(filterAndSortResults(ITEMS, query).map((entry) => entry.job_id)).toEqual([
      "selected-running",
      "search-completed",
      "benchmark-failed",
    ]);
  });

  it("does not mutate the backend catalogue order", () => {
    const before = ITEMS.map((entry) => entry.job_id);
    filterAndSortResults(ITEMS, { jobType: "all", lifecycle: "all", sort: "job_type" });
    expect(ITEMS.map((entry) => entry.job_id)).toEqual(before);
  });
});
