import { fireEvent, render, screen, within } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import { App, researchV2Href } from "./App";
import type {
  OperatorControlsPresentation,
  OperationsPort,
  SafetyPosturePresentation,
} from "./operations/port";

const safetyPosture = {
  fingerprint: "safety-fingerprint",
  safety: {
    posture: "REDUCE_ONLY",
    reason_codes: ["RANGE_EXHAUSTED"],
    allowed_command_classes: ["REDUCE_ONLY"],
    clock_offset: { value: "0.1" },
    scheduling_delay: { value: "0.2" },
    round_trip_latency: { value: "0.3" },
  },
  lifecycle: {
    grid_lifecycle: "IDLE",
    adaptation_state: "OPERATING",
    epoch_transition_state: "NORMAL",
    runtime_lifecycle: "OPERATING",
    reconciliation_state: "RECONCILED",
  },
  venue: {
    condition: "DELISTING",
    evidence_id: "venue-event-1",
    wind_down_deadline: "2025-01-09T12:00:00.000Z",
  },
  capital: {
    committed_principal: { value: "50" },
    capital_envelope: { kind: "quote_quantity", value: "100" },
    fee_reserve: { value: "1" },
  },
  freshness: [{ evidence_class: "safety", condition: "fresh" }],
} as unknown as SafetyPosturePresentation;

const operatorControls = {
  fingerprint: "controls-fingerprint",
  projection: {
    active_epoch_id: "active-epoch",
    proposed_epoch_id: "proposed-epoch",
    transition_state: "ACTIVATION_PENDING",
    posture: "NORMAL",
  },
  inventory_basis: {
    quantity: { value: "0.80000000" },
    base_asset: "BTC",
    source: "reconciliation-ledger",
    basis_id: "basis-1",
  },
  pause: {
    availability: "AVAILABLE",
    idempotent: true,
    confirmation_required: true,
    preempts_pending_activation: true,
    cancel_obligation_ids: ["cancel-1", "cancel-2"],
    retained_obligation_ids: ["retain-1"],
  },
  resume: {
    availability: "BLOCKED",
    posture: "REDUCE_ONLY",
    gates: [{ name: "freshness", outcome: "FAILED", reason: "stale evidence" }],
    reason_codes: ["CURRENT_EVIDENCE_REQUIRED"],
  },
  operator_stop: {
    availability: "PREVIEW_REQUIRED",
    late_fill_ids: ["late-fill-1"],
    available_dispositions: [],
    selected_disposition: "DISPOSE",
  },
  emergency_stop: {
    availability: "AVAILABLE",
    idempotent: true,
    environment_bound: true,
    blocks_new_epoch_placement: true,
    admission_order_preserved: true,
  },
  terminal: {
    trigger: "NONE",
    state: "DISPOSED",
    waves: [{ wave: 1, order_type: "IOC", outcome: "PARTIAL" }],
    golden_replay_cases: [{ case_name: "GAP_THROUGH" }],
  },
} as unknown as OperatorControlsPresentation;

function operationsPort(): OperationsPort {
  return {
    getSafetyPosture: vi.fn().mockResolvedValue(safetyPosture),
    getOperatorControls: vi.fn().mockResolvedValue(operatorControls),
  };
}

describe("typed Operations shell", () => {
  it("keeps Operations and Research Studio V2 in separate surfaces", () => {
    window.history.replaceState(null, "", "#/operations/command-center");
    render(<App operations={operationsPort()} />);

    expect(screen.getByText("OPERATIONS")).toBeTruthy();
    expect(screen.getByText("NO ENVIRONMENT SELECTED")).toBeTruthy();
    expect(screen.getByRole("link", { name: "Research Studio" }).getAttribute("href")).toBe("/research-v2/");
    expect(screen.getByRole("link", { name: "Command Center" }).getAttribute("aria-current")).toBe("page");
    expect(screen.queryByRole("link", { name: "Experiments" })).toBeNull();
    expect(screen.queryByRole("link", { name: "Grid Lab" })).toBeNull();
  });

  it("renders evidence and controls as read-only status", async () => {
    render(<App operations={operationsPort()} />);

    expect(await screen.findByRole("heading", { name: "Command canvas" })).toBeTruthy();
    const safety = within(await screen.findByRole("region", { name: "Safety and venue evidence" }));
    expect(safety.getByText("safety-fingerprint")).toBeTruthy();
    expect(safety.getByText("DELISTING · evidence preserved as venue-event-1")).toBeTruthy();
    expect(safety.getByText("2025-01-09T12:00:00.000Z")).toBeTruthy();
    const controls = within(await screen.findByRole("region", { name: "Operate controls and terminal disposal" }));
    expect(controls.getByText("0.80000000 BTC · reconciliation-ledger")).toBeTruthy();
    expect(controls.getByText("AVAILABLE · cancel 2 obligations · retain 1")).toBeTruthy();
    expect(screen.queryByRole("button", { name: /pause|resume|stop|emergency/i })).toBeNull();

    fireEvent.click(screen.getByRole("link", { name: "Incidents" }));
    const incidents = within(await screen.findByRole("region", { name: "Operational incidents" }));
    expect(incidents.getByText("RANGE_EXHAUSTED")).toBeTruthy();
    expect(incidents.getByText("REDUCE_ONLY · OPERATING")).toBeTruthy();
    expect(screen.queryByRole("button", { name: /pause|resume|stop|emergency/i })).toBeNull();
  });

  it("routes across the current Operations views", async () => {
    window.history.replaceState(null, "", "#/operations/qualification");
    render(<App operations={operationsPort()} />);

    expect(await screen.findByRole("heading", { name: "Paper and Testnet qualification" })).toBeTruthy();
    fireEvent.click(screen.getByRole("link", { name: "Reconciliation" }));
    expect(await screen.findByRole("heading", { name: "Reconciliation cases" })).toBeTruthy();
    fireEvent.click(screen.getByRole("link", { name: "Incidents" }));
    expect(await screen.findByRole("heading", { name: "Operational incidents" })).toBeTruthy();
    fireEvent.click(screen.getByRole("link", { name: "Evidence & Audit" }));
    expect(await screen.findByRole("heading", { name: "Contextual explanations" })).toBeTruthy();
  });

  it("collapses all old Research links to the V2 landing page", () => {
    expect(researchV2Href("#/research/grid-lab/run-7")).toBe("/research-v2/");
  });
});
