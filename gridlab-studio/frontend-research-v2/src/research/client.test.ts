import { afterEach, describe, expect, it, vi } from "vitest";

import { FastApiResearchProjectClient } from "./client";
import { ProjectError } from "./port";

describe("FastApiResearchProjectClient search capability errors", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("explains when an older backend is missing the Ticket 56 search routes", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => new Response(JSON.stringify({ detail: "Not Found" }), { status: 404 })),
    );

    const error = await new FastApiResearchProjectClient()
      .listSearchJobs("project-56")
      .catch((reason: unknown) => reason);

    expect(error).toBeInstanceOf(ProjectError);
    expect((error as ProjectError).kind).toBe("outdated");
    expect((error as ProjectError).message).toContain("Restart the backend");
  });

  it("keeps unknown individual jobs as ordinary not-found errors", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => new Response(JSON.stringify({ detail: "Research search job not found" }), { status: 404 })),
    );

    const error = await new FastApiResearchProjectClient()
      .getSearchJob("project-56", "missing-job")
      .catch((reason: unknown) => reason);

    expect(error).toBeInstanceOf(ProjectError);
    expect((error as ProjectError).kind).toBe("not_found");
  });
});
