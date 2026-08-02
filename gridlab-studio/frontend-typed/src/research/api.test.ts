import { afterEach, describe, expect, it, vi } from "vitest";

import { FastApiResearchClient } from "./api";

describe("FastApiResearchClient errors", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("renders FastAPI validation details instead of object coercion", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(new Response(JSON.stringify({
      detail: [{
        type: "value_error",
        loc: ["body", "production_archive"],
        msg: "Value error, adaptive production replay is invalid",
      }],
    }), {
      status: 422,
      headers: { "Content-Type": "application/json" },
    })));

    await expect(new FastApiResearchClient().getConfiguration()).rejects.toThrow(
      "production_archive: Value error, adaptive production replay is invalid",
    );
  });
});
