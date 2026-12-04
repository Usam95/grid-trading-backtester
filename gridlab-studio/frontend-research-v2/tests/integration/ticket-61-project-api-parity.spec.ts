import { expect, test } from "@playwright/test";

import { FastApiResearchClient } from "../../../frontend-typed/src/research/api";
import { FastApiResearchProjectClient } from "../../src/research/client";

test("Classic and V2 project clients read and update one real isolated backend project", async ({ request, baseURL }) => {
  if (!baseURL) throw new Error("Playwright baseURL is required for the backend bridge.");
  const originalFetch = globalThis.fetch;
  globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = new URL(String(input), baseURL);
    const response = await request.fetch(url.toString(), {
      method: init?.method,
      headers: init?.headers as Record<string, string> | undefined,
      data: init?.body as string | undefined,
    });
    return new Response(await response.text(), {
      status: response.status(),
      headers: response.headers(),
    });
  }) as typeof fetch;

  try {
    const classic = new FastApiResearchClient();
    const v2 = new FastApiResearchProjectClient();
    const created = await classic.createResearchProject({ name: "Ticket 61 API parity" });
    const readByV2 = await v2.getProject(created.id);
    expect(readByV2).toMatchObject({ id: created.id, revision: created.revision });

    const updatedByClassic = await classic.updateResearchProject(created.id, {
      expected_revision: readByV2.revision,
      name: "Updated by Classic client",
    });
    const readUpdatedByV2 = await v2.getProject(created.id);
    expect(readUpdatedByV2).toMatchObject({
      id: created.id,
      revision: updatedByClassic.revision,
      name: "Updated by Classic client",
    });

    const updatedByV2 = await v2.updateProject(created.id, {
      expected_revision: readUpdatedByV2.revision,
      name: "Updated by V2 client",
    });
    const readUpdatedByClassic = await classic.getResearchProject(created.id);
    expect(readUpdatedByClassic).toMatchObject({
      id: created.id,
      revision: updatedByV2.revision,
      name: "Updated by V2 client",
    });
  } finally {
    globalThis.fetch = originalFetch;
  }
});
