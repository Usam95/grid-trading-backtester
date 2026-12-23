import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { EvidenceBundlesView } from "./EvidenceBundlesView";
import type { OperationsPort } from "./port";

const bundle = { id: "archive", bundle_id: "bundle-1", sha256: "a".repeat(64) };
const base = {
  getSafetyPosture: vi.fn(),
  getOperatorControls: vi.fn(),
};

describe("evidence bundles", () => {
  it("builds only after the operator selects a server recipe", async () => {
    const recipe = { id: "recipe", sha256: "b".repeat(64) };
    const build = vi.fn().mockResolvedValue(bundle);
    render(<EvidenceBundlesView operations={{
      ...base, listEvidenceBundles: async () => [], listEvidenceRecipes: async () => [recipe],
      buildEvidenceBundle: build,
    }} />);
    const button = await screen.findByRole("button", { name: "Build evidence bundle" });
    expect(build).not.toHaveBeenCalled();
    fireEvent.click(button);
    expect(await screen.findByText("bundle-1")).toBeTruthy();
    expect(build).toHaveBeenCalledWith(recipe);
  });

  it("requests the selected checksum-bound bundle and reports download failures", async () => {
    const download = vi.fn().mockRejectedValue(new Error("Evidence checksum mismatch"));
    const operations: OperationsPort = {
      ...base, listEvidenceBundles: async () => [bundle], downloadEvidenceBundle: download,
    };
    render(<EvidenceBundlesView operations={operations} />);
    fireEvent.click(await screen.findByRole("button", { name: "Download ZIP" }));
    expect(download).toHaveBeenCalledWith(bundle);
    expect(await screen.findByRole("alert")).toHaveProperty("textContent", "Evidence checksum mismatch");
  });

  it("shows an empty result and reports listing errors", async () => {
    const { rerender } = render(<EvidenceBundlesView operations={{ ...base, listEvidenceBundles: async () => [] }} />);
    expect(await screen.findByText("No evidence bundles available.")).toBeTruthy();
    rerender(<EvidenceBundlesView operations={{ ...base, listEvidenceBundles: async () => { throw new Error("Unavailable"); } }} />);
    await waitFor(() => expect(screen.getByRole("alert").textContent).toBe("Unavailable"));
  });
});
