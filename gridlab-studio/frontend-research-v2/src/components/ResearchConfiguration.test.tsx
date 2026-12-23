import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import { ResearchConfiguration } from "./ResearchConfiguration";
import { ProjectError, type ResearchConfigurationCatalogue, type ResearchConfigurationField, type ResearchConfigurationPort, type ResearchConfigurationReview, type ResearchProject } from "../research/port";

const project: ResearchProject = {
  id: "project-1", name: "Research", revision: 4, lifecycle_state: "draft", resume_step: "research",
  created_at: "2026-01-01T00:00:00Z", updated_at: "2026-01-01T00:00:00Z",
  references: { data: "data-1" },
};

const field = (path: string, group: ResearchConfigurationField["group"], value: unknown, fixed = false, extra: Partial<ResearchConfigurationField> = {}): ResearchConfigurationField => ({
  path, canonical_path: path, name: path.split(".").at(-1) ?? path, canonical_name: path, group,
  purpose: "Explains this research control.", unit: typeof value === "boolean" ? "boolean" : "bars",
  legal_range: "backend-defined", allowed_values: path.includes("allowed_actions") ? ["hold", "reduce_only_sell"] : typeof value === "boolean" ? [true, false] : [],
  value_type: path.includes("allowed_actions") ? "action_set" : typeof value === "boolean" ? "boolean" : "number",
  supported_units: [typeof value === "boolean" ? "boolean" : "bars"],
  supported_scales: ["linear"], supported_resolutions: ["values"], supported_mappings: [path.includes("allowed_actions") ? "canonical_actions" : "identity"], nullable: false,
  default_value: value, default_source: "test", default_version: "v1", fixed, search_eligible: !fixed,
  interactions: [], increase_consequence: "More", decrease_consequence: "Less",
  ...extra,
});

const groups = ["Core grid", "Range adaptation", "Regime classifier", "Transition policy", "State action policy", "Sizing and bootstrap", "Costs and execution", "Risk and constraints", "Venue rules"] as const;
const catalogue: ResearchConfigurationCatalogue = {
  schema_version: "test/v1", strategy_family: "regime_aware",
  fields: groups.flatMap((group, index) => [field(`group${index}.editable`, group, index + 1), field(`group${index}.fixed`, group, true, true)]),
  groups: groups.map((name, index) => ({ name, fields: [field(`group${index}.editable`, name, index + 1), field(`group${index}.fixed`, name, true, true)] })),
  exclusions: [],
};

const conditionalFields = [
  field("grid.regime.range_policy", "Range adaptation", "rolling", false, { allowed_values: ["rolling", "atr"], unit: "enum" }),
  field("grid.regime.range_lookback_bars", "Range adaptation", 100, false, { active_when: [{ path: "grid.regime.range_policy", operator: "equals", values: ["rolling"] }], inactive_reason: "Only used when Range policy is Rolling." }),
  field("grid.regime.range_atr_multiplier", "Range adaptation", 2, false, { active_when: [{ path: "grid.regime.range_policy", operator: "equals", values: ["atr"] }], inactive_reason: "Only used when Range policy is ATR." }),
];
const conditionalCatalogue: ResearchConfigurationCatalogue = {
  schema_version: "test/v1", strategy_family: "regime_aware",
  fields: conditionalFields,
  groups: [{ name: "Range adaptation", fields: conditionalFields }], exclusions: [],
};

const review = (valid: boolean): ResearchConfigurationReview => ({ valid, requested: {}, effective: {}, derived: { strategy_family: "regime_aware" }, dataset_interval: "1m", warmup_bars: 48, warmup_duration_seconds: 2880, estimated_eligible_replay_start: "2026-01-01T00:48:00Z", active_fields: [], ignored_fields: [], configuration_identity: valid ? "research-config/v1:sha256:test" : null, errors: valid ? [] : [{ field: "group0.editable", message: "Choose a valid value", action: "Adjust the value." }] });

function port(): ResearchConfigurationPort {
  return {
    loadConfigurationCatalogue: vi.fn(async () => catalogue),
    getConfiguration: vi.fn(async () => { throw new ProjectError("not_found", "No configuration is bound to this project"); }),
    previewConfiguration: vi.fn(async () => review(true)),
    saveConfiguration: vi.fn(async () => ({ project: { ...project, revision: 5, references: { ...project.references, configuration: "config-1" } }, configuration: { configuration_id: "config-1", project_id: project.id, project_revision: 5, schema_version: "v1", strategy_family: "regime_aware" as const, requested: {}, effective: {}, review: review(true), staled_dependencies: {}, created_at: "2026-01-01T00:00:00Z" }, staled_dependencies: [] })),
  };
}

describe("ResearchConfiguration", () => {
  it("keeps Guided and Advanced on one catalogue and exposes fixed fields", async () => {
    const configPort = port();
    render(<ResearchConfiguration port={configPort} project={project} onProjectChange={vi.fn()} />);
    expect(await screen.findByRole("heading", { name: "Strategy settings" })).toBeTruthy();
    expect(screen.getByText("Core grid")).toBeTruthy();
    expect(screen.getByText("Venue rules")).toBeTruthy();
    expect(screen.getAllByText("Backend-owned").length).toBeGreaterThan(0);
    fireEvent.click(screen.getByRole("button", { name: "Advanced" }));
    expect(screen.getAllByText("Backend-owned").length).toBe(groups.length);
    expect(screen.getAllByRole("spinbutton").length).toBeGreaterThanOrEqual(9);
    expect(screen.getAllByRole("checkbox").length).toBeGreaterThanOrEqual(groups.length);
  });

  it("keeps catalogue defaults unavailable when loading the saved configuration fails", async () => {
    const configPort = port();
    vi.mocked(configPort.getConfiguration).mockRejectedValue(
      new ProjectError("unknown", "The configuration service is unavailable."),
    );
    render(<ResearchConfiguration port={configPort} project={project} onProjectChange={vi.fn()} />);

    expect(await screen.findByRole("alert")).toBeTruthy();
    expect(screen.getByRole("button", { name: "Refresh configuration" })).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Review effective configuration" })).toBeNull();
    expect(screen.queryByRole("spinbutton")).toBeNull();
  });

  it("renders backend review errors and preserves accessible controls", async () => {
    const configPort = port();
    vi.mocked(configPort.previewConfiguration).mockResolvedValue(review(false));
    render(<ResearchConfiguration port={configPort} project={project} onProjectChange={vi.fn()} />);
    fireEvent.click(await screen.findByRole("button", { name: "Advanced" }));
    fireEvent.click(await screen.findByRole("button", { name: "Review effective configuration" }));
    expect(await screen.findByText("Configuration needs attention")).toBeTruthy();
    expect(screen.getByText(/group0\.editable/)).toBeTruthy();
    const invalidControl = screen.getAllByRole("spinbutton")[0];
    expect(invalidControl.getAttribute("aria-invalid")).toBe("true");
    expect(invalidControl.getAttribute("aria-describedby")).toContain("group0-editable-error");
    expect((screen.getByRole("button", { name: "Save and bind configuration" }) as HTMLButtonElement).disabled).toBe(true);
  });

  it("saves with the current project revision and reports the immutable identity", async () => {
    const configPort = port();
    const onProjectChange = vi.fn();
    render(<ResearchConfiguration port={configPort} project={project} onProjectChange={onProjectChange} />);
    fireEvent.click(await screen.findByRole("button", { name: "Review effective configuration" }));
    fireEvent.click(await screen.findByRole("button", { name: "Save and bind configuration" }));
    await waitFor(() => expect(onProjectChange).toHaveBeenCalledWith(expect.objectContaining({ revision: 5 })));
    expect(configPort.saveConfiguration).toHaveBeenCalledWith(project.id, expect.objectContaining({ expected_revision: 4 }));
    expect(await screen.findByText("Strategy saved to this project.")).toBeTruthy();
  });

  it("invalidates a prior review when a value changes", async () => {
    const configPort = port();
    render(<ResearchConfiguration port={configPort} project={project} onProjectChange={vi.fn()} />);
    fireEvent.click(await screen.findByRole("button", { name: "Advanced" }));
    fireEvent.click(await screen.findByRole("button", { name: "Review effective configuration" }));
    expect(await screen.findByText("Configuration valid")).toBeTruthy();
    fireEvent.change(screen.getAllByRole("spinbutton")[0], { target: { value: "7" } });
    await waitFor(() => expect(screen.queryByText("Configuration valid")).toBeNull());
  });

  it("filters the draft by active Search eligibility without losing edits", async () => {
    const configPort = port();
    vi.mocked(configPort.loadConfigurationCatalogue).mockResolvedValue(conditionalCatalogue);
    render(<ResearchConfiguration port={configPort} project={project} onProjectChange={vi.fn()} />);
    fireEvent.click(await screen.findByRole("button", { name: "Parameter explorer" }));
    fireEvent.change(screen.getByLabelText("Search eligibility"), { target: { value: "Search eligible" } });
    expect(screen.queryByLabelText("range_atr_multiplier")).toBeNull();
    fireEvent.change(screen.getByLabelText("range_policy"), { target: { value: "atr" } });
    expect(screen.queryByLabelText("range_lookback_bars")).toBeNull();
    fireEvent.change(screen.getByLabelText("Find a parameter"), { target: { value: "multiplier" } });
    fireEvent.change(screen.getByLabelText("range_atr_multiplier"), { target: { value: "3" } });
    fireEvent.click(screen.getByRole("button", { name: "Guided" }));
    expect((screen.getByLabelText("range_atr_multiplier") as HTMLInputElement).value).toBe("3");
  });

  it("hides inactive Guided controls and keeps them explained and disabled in Advanced", async () => {
    const configPort = port();
    vi.mocked(configPort.loadConfigurationCatalogue).mockResolvedValue(conditionalCatalogue);
    render(<ResearchConfiguration port={configPort} project={project} onProjectChange={vi.fn()} />);

    const policy = await screen.findByRole("combobox", { name: "range_policy" });
    expect(screen.getByRole("spinbutton", { name: "range_lookback_bars" })).toBeTruthy();
    expect(screen.queryByRole("spinbutton", { name: "range_atr_multiplier" })).toBeNull();
    expect(screen.getByRole("status").textContent).toContain("1 inactive control hidden");

    fireEvent.change(policy, { target: { value: "atr" } });
    expect(screen.queryByRole("spinbutton", { name: "range_lookback_bars" })).toBeNull();
    expect(screen.getByRole("spinbutton", { name: "range_atr_multiplier" })).toBeTruthy();

    fireEvent.click(screen.getByRole("button", { name: "Advanced" }));
    const inactiveLookback = screen.getByRole("spinbutton", { name: "range_lookback_bars" }) as HTMLInputElement;
    expect(inactiveLookback.disabled).toBe(true);
    expect(inactiveLookback.getAttribute("aria-describedby")).toContain("inactive");
    expect(screen.getByText(/Only used when Range policy is Rolling\./)).toBeTruthy();
  });
});
