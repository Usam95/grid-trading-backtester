import { useEffect, useState } from "react";

import type {
  OperatorControlsPresentation,
  ResearchPort,
  SafetyPosturePresentation,
} from "./research/port";

type OperationsView = "command-center" | "qualification" | "reconciliation" | "incidents" | "evidence-audit";

type StudioRoute = { operationsView: OperationsView; researchRedirectTo?: string };

export function researchV2Href(classicHash: string): string {
  if (!classicHash.startsWith("#/research/")) return "/research-v2/";
  const segments = classicHash.slice(2).split("/");
  const [area, view, third, fourth] = segments;
  const encodedId = (rawSegments: string[]) => {
    const rawId = rawSegments.join("/");
    try {
      return encodeURIComponent(decodeURIComponent(rawId));
    } catch {
      return encodeURIComponent(rawId);
    }
  };
  if (area === "research" && view === "grid-lab" && third) {
    return `/research-v2/#/legacy/gridlab/${encodedId(segments.slice(2))}`;
  }
  if (area === "research" && view === "experiments" && third && third !== "jobs") {
    return `/research-v2/#/research/runs/${encodedId(segments.slice(2))}`;
  }
  if (view === "experiments" && third === "jobs" && fourth) {
    return `/research-v2/#/research/experiments/jobs/${encodedId(segments.slice(3))}`;
  }
  if (view === "runs" && third) {
    return `/research-v2/#/research/runs/${encodedId(segments.slice(2))}`;
  }
  if (view === "evidence-audit" && third === "panel-jobs" && fourth) {
    return `/research-v2/#/research/evidence-audit/panel-jobs/${encodedId(segments.slice(3))}`;
  }
  return "/research-v2/";
}
function parseOperationsView(value: string | undefined): OperationsView {
  return value === "qualification" || value === "reconciliation" || value === "incidents" || value === "evidence-audit" ? value : "command-center";
}

function routeFromHash(hash: string): StudioRoute {
  const segments = hash.replace(/^#\/?/, "").split("/").filter(Boolean);
  if (segments[0] === "research") {
    return { operationsView: "command-center", researchRedirectTo: researchV2Href(hash) };
  }
  return { operationsView: parseOperationsView(segments[1]) };
}

function AuthorityHeader() {
  return (
    <header className="authority operations">
      <div><strong>OPERATIONS</strong><span>NO ENVIRONMENT SELECTED</span><span>GATEWAY NOT CONFIGURED</span></div>
      <div><span>VIEW DISCONNECTED</span><strong>COMMAND AUTHORITY UNAVAILABLE</strong></div>
    </header>
  );
}

function Navigation({ operationsView }: { operationsView: OperationsView }) {
  const operationsLinks: Array<[string, OperationsView]> = [["Command Center", "command-center"], ["Qualification", "qualification"], ["Reconciliation", "reconciliation"], ["Incidents", "incidents"], ["Evidence & Audit", "evidence-audit"]];
  return (
    <nav aria-label="Studio" className="nav-groups">
      <a className="research-v2-link" href="/research-v2/">Research Studio</a>
      <section aria-labelledby="operations-nav">
        <h2 id="operations-nav">Operations</h2>
        {operationsLinks.map(([item, view]) => (
          <a
            className={operationsView === view ? "active" : ""}
            aria-current={operationsView === view ? "page" : undefined}
            href={`#/operations/${view}`}
            key={item}
          >
            {item}
          </a>
        ))}
      </section>
    </nav>
  );
}


function OperationsWorkspace({ research, view }: { research: ResearchPort; view: OperationsView }) {
  const [presentation, setPresentation] = useState<SafetyPosturePresentation>();
  const [controls, setControls] = useState<OperatorControlsPresentation>();
  const [error, setError] = useState<string>();

  useEffect(() => {
    let current = true;
    research.getSafetyPosture()
      .then((value) => current && setPresentation(value))
      .catch((reason: unknown) => current && setError(
        reason instanceof Error ? reason.message : "Safety posture unavailable",
      ));
    research.getOperatorControls()
      .then((value) => current && setControls(value))
      .catch((reason: unknown) => current && setError(
        reason instanceof Error ? reason.message : "Operator controls unavailable",
      ));
    return () => { current = false; };
  }, [research]);

  const commandCards = controls ? [
    {
      title: "Pause",
      summary: `${controls.pause.availability} · ${controls.pause.idempotent ? "idempotent" : "non-idempotent"}`,
      details: [
        `Confirmation required: ${controls.pause.confirmation_required ? "yes" : "no"}`,
        `Preempts pending activation: ${controls.pause.preempts_pending_activation ? "yes" : "no"}`,
        `Cancels ${controls.pause.cancel_obligation_ids.length} obligations and retains ${controls.pause.retained_obligation_ids.length}`,
      ],
    },
    {
      title: "Resume",
      summary: `${controls.resume.availability} · ${controls.resume.posture}`,
      details: [
        `Confirmation required: ${controls.resume.confirmation_required ? "yes" : "no"}`,
        `Failed gates: ${controls.resume.gates.filter((gate) => gate.outcome === "FAILED").map((gate) => gate.name).join(" · ")}`,
        `Reason codes: ${controls.resume.reason_codes.join(" · ")}`,
      ],
    },
    {
      title: "Operator Stop",
      summary: `${controls.operator_stop.availability} · disposition ${controls.operator_stop.selected_disposition ?? "required"}`,
      details: [
        `Late fills admitted: ${controls.operator_stop.late_fill_ids.length}`,
        `Available dispositions: ${controls.operator_stop.available_dispositions.join(" · ") || "none"}`,
        `Inventory basis: ${controls.inventory_basis.quantity.value} ${controls.inventory_basis.base_asset}`,
      ],
    },
    {
      title: "Emergency Stop",
      summary: `${controls.emergency_stop.availability} · ${controls.emergency_stop.idempotent ? "idempotent" : "non-idempotent"}`,
      details: [
        `Environment bound: ${controls.emergency_stop.environment_bound ? "yes" : "no"}`,
        `Blocks new epoch placement: ${controls.emergency_stop.blocks_new_epoch_placement ? "yes" : "no"}`,
        `Admission order preserved: ${controls.emergency_stop.admission_order_preserved ? "yes" : "no"}`,
      ],
    },
  ] : [];

  const page = view === "command-center"
    ? <section className="production-data" aria-labelledby="command-canvas-heading">
      <div className="result-heading">
        <div><p className="eyebrow">Operations · Command Center</p><h1 id="command-canvas-heading">Command canvas</h1></div>
        <span className="scope">{presentation?.safety.posture ?? "WAITING"}</span>
      </div>
      <p>Canonical facts stay read-only here. The command canvas shows command identities, consequences, and outcomes without queueing or dispatching anything from the browser.</p>
      <div className="boundary"><strong>GATEWAY NOT CONFIGURED</strong><span>COMMAND AUTHORITY UNAVAILABLE</span><span>No commands are cached or queued by this browser.</span></div>
      {controls && <div className="summary-grid">{commandCards.map((card) => <article key={card.title}><span>{card.title}</span><strong>{card.summary}</strong><p>{card.details.join(" · ")}</p></article>)}</div>}
      {presentation && <div className="production-provenance">
        <div><strong>Safety fingerprint</strong><code>{presentation.fingerprint}</code></div>
        <div><strong>Active epoch</strong><span>{controls?.projection.active_epoch_id ?? "—"}</span></div>
        <div><strong>Proposed epoch</strong><span>{controls?.projection.proposed_epoch_id ?? "none"}</span></div>
        <div><strong>Inventory basis</strong><span>{controls ? `${controls.inventory_basis.quantity.value} ${controls.inventory_basis.base_asset} · ${controls.inventory_basis.source}` : "—"}</span></div>
        <div><strong>Trade obligations</strong><span>{controls ? `${controls.pause.cancel_obligation_ids.length} pause cancels · ${controls.resume.gates.length} resume gates · ${controls.operator_stop.late_fill_ids.length} late fills` : "—"}</span></div>
        <div><strong>Capital evidence</strong><span>{presentation.capital.committed_principal.value} / {presentation.capital.capital_envelope.value} quote committed · {presentation.capital.fee_reserve.value} fee reserve</span></div>
        <div><strong>Freshness</strong><span>{presentation.freshness.map((item) => `${item.evidence_class}: ${item.condition}`).join(" · ")}</span></div>
      </div>}
      {presentation && <section className="production-data" aria-labelledby="safety-posture-heading">
        <div className="result-heading">
          <div><p className="eyebrow">Canonical overlay</p><h2 id="safety-posture-heading">Safety and venue evidence</h2></div>
          <span className="scope">{presentation.safety.posture}</span>
        </div>
        <div className="production-provenance">
          <span>Deterministic safety fingerprint</span><code>{presentation.fingerprint}</code>
          <div><strong>Grid lifecycle</strong><span>{presentation.lifecycle.grid_lifecycle}</span></div>
          <div><strong>Adaptation state</strong><span>{presentation.lifecycle.adaptation_state}</span></div>
          <div><strong>Epoch transition</strong><span>{presentation.lifecycle.epoch_transition_state}</span></div>
          <div><strong>Runtime lifecycle</strong><span>{presentation.lifecycle.runtime_lifecycle}</span></div>
          <div><strong>Safety posture</strong><span>{presentation.safety.posture}</span></div>
          <div><strong>Freshness</strong><span>{presentation.freshness.map((item) => `${item.evidence_class}: ${item.condition}`).join(" · ")}</span></div>
          <div><strong>Reconciliation</strong><span>{presentation.lifecycle.reconciliation_state}</span></div>
          <div><strong>Venue condition</strong><span>{presentation.venue.condition} · evidence preserved as {presentation.venue.evidence_id}</span></div>
          {presentation.venue.wind_down_deadline && <div><strong>Wind-down deadline</strong><span>{new Date(presentation.venue.wind_down_deadline).toISOString()}</span></div>}
          <div><strong>Allowed command classes</strong><span>{presentation.safety.allowed_command_classes.join(" · ")}</span></div>
          <div><strong>Clock evidence</strong><span>{presentation.safety.clock_offset.value}s offset · {presentation.safety.scheduling_delay.value}s scheduling delay · {presentation.safety.round_trip_latency.value}s observation round trip</span></div>
          <div><strong>Capital evidence</strong><span>{presentation.capital.committed_principal.value} / {presentation.capital.capital_envelope.value} quote committed · {presentation.capital.fee_reserve.value} fee reserve</span></div>
        </div>
      </section>}
      {controls && <section className="production-data" aria-labelledby="operator-controls-heading">
        <div className="result-heading">
          <div><p className="eyebrow">Canonical operator lifecycle</p><h2 id="operator-controls-heading">Operate controls and terminal disposal</h2></div>
          <span className="scope">{controls.projection.transition_state}</span>
        </div>
        <div className="production-provenance">
          <span>Deterministic control fingerprint</span><code>{controls.fingerprint}</code>
          <div><strong>Active epoch</strong><span>{controls.projection.active_epoch_id}</span></div>
          <div><strong>Proposed epoch</strong><span>{controls.projection.proposed_epoch_id ?? "none"}</span></div>
          <div><strong>Posture</strong><span>{controls.projection.posture}</span></div>
          <div><strong>Inventory basis</strong><span>{controls.inventory_basis.quantity.value} {controls.inventory_basis.base_asset} · {controls.inventory_basis.source}</span></div>
          <div><strong>Pause</strong><span>{controls.pause.availability} · cancel {controls.pause.cancel_obligation_ids.length} obligations · retain {controls.pause.retained_obligation_ids.length}</span></div>
          <div><strong>Resume</strong><span>{controls.resume.availability} · {controls.resume.gates.filter((gate) => gate.outcome === "FAILED").map((gate) => gate.name).join(" · ")}</span></div>
          <div><strong>Operator Stop</strong><span>{controls.operator_stop.availability} · {controls.operator_stop.selected_disposition ?? "DISPOSITION REQUIRED"} · {controls.operator_stop.late_fill_ids.length} late fills admitted</span></div>
          <div><strong>Emergency Stop</strong><span>{controls.emergency_stop.availability} · {controls.emergency_stop.idempotent ? "IDEMPOTENT" : "NON-IDEMPOTENT"} · {controls.emergency_stop.environment_bound ? "ENVIRONMENT-BOUND" : "UNSCOPED"}</span></div>
          <div><strong>Terminal trigger</strong><span>{controls.terminal.trigger} · {controls.terminal.state}</span></div>
          <div><strong>Terminal disposal waves</strong><span>{controls.terminal.waves.map((wave) => `W${wave.wave} ${wave.order_type} ${wave.outcome}`).join(" · ")}</span></div>
          <div><strong>Golden replay cases</strong><span>{controls.terminal.golden_replay_cases.map((item) => item.case_name).join(" · ")}</span></div>
        </div>
      </section>}
      <details className="technical-details">
        <summary>Contextual learning</summary>
        <div className="production-provenance">
          <div><strong>Base asset</strong><span>{controls ? controls.inventory_basis.base_asset : "—"}</span></div>
          <div><strong>Quote asset</strong><span>{presentation?.capital.capital_envelope.kind === "quote_quantity" ? "quote asset" : "—"}</span></div>
          <div><strong>Reconciliation</strong><span>{presentation?.lifecycle.reconciliation_state ?? "—"}</span></div>
          <div><strong>Allowed command classes</strong><span>{presentation?.safety.allowed_command_classes.join(" · ") ?? "—"}</span></div>
        </div>
      </details>
    </section>
    : view === "qualification"
      ? <section className="production-data" aria-labelledby="qualification-heading">
        <div className="result-heading">
          <div><p className="eyebrow">Operations · Qualification</p><h1 id="qualification-heading">Paper and Testnet qualification</h1></div>
          <span className="scope">{presentation?.lifecycle.runtime_lifecycle ?? "WAITING"}</span>
        </div>
        <p>Paper and Testnet stay separate even when they are reviewed side by side. This view summarizes the current paper runtime and fails closed for the Testnet path until a dedicated adapter is qualified.</p>
        <div className="summary-grid">
          <article>
            <span>Paper qualification</span>
            <strong>{presentation?.safety.posture ?? "UNKNOWN"}</strong>
            <p>{presentation ? `${presentation.lifecycle.grid_lifecycle} grid · ${presentation.lifecycle.reconciliation_state} inventory · ${presentation.safety.allowed_command_classes.join(" · ")}` : "Waiting for canonical safety facts."}</p>
          </article>
          <article>
            <span>Testnet qualification</span>
            <strong>BLOCKED</strong>
            <p>Ticket 27 has not yet admitted a separate Testnet runtime. The browser only shows the summary slot and does not invent venue authority.</p>
          </article>
        </div>
        {controls && <div className="production-provenance">
          <div><strong>Paper ledger</strong><span>{controls.inventory_basis.source} · {controls.inventory_basis.basis_id}</span></div>
          <div><strong>Paper clock</strong><span>{presentation ? `${presentation.safety.clock_offset.value}s offset · ${presentation.safety.round_trip_latency.value}s round trip` : "—"}</span></div>
          <div><strong>Paper controls</strong><span>{controls.projection.transition_state} · {controls.pause.availability} · {controls.resume.availability}</span></div>
          <div><strong>Testnet controls</strong><span>Not admitted; distinct control path required.</span></div>
        </div>}
      </section>
      : view === "reconciliation"
        ? <section className="production-data" aria-labelledby="reconciliation-heading">
          <div className="result-heading">
            <div><p className="eyebrow">Operations · Reconciliation</p><h1 id="reconciliation-heading">Reconciliation cases</h1></div>
            <span className="scope">{presentation?.lifecycle.reconciliation_state ?? "WAITING"}</span>
          </div>
          <p>Reconciliation stays evidence-first: each case shows the expected gate, the observed outcome, the repair reason, and the current authoritative inventory basis.</p>
          {controls && <div className="summary-grid">
            {controls.resume.gates.map((gate) => <article key={gate.name}><span>{gate.name}</span><strong>{gate.outcome}</strong><p>Expected: reconcile authority and evidence. Observed: {gate.reason}. Repair: retry through the canonical command path.</p></article>)}
          </div>}
          {controls && <div className="production-provenance">
            <div><strong>Authoritative inventory</strong><span>{controls.inventory_basis.quantity.value} {controls.inventory_basis.base_asset} · {controls.inventory_basis.source}</span></div>
            <div><strong>Reconciliation state</strong><span>{presentation?.lifecycle.reconciliation_state ?? "—"}</span></div>
            <div><strong>Admission order</strong><span>{controls.pause.admission_order_preserved ? "preserved" : "not preserved"}</span></div>
            <div><strong>Late fills</strong><span>{controls.operator_stop.late_fill_ids.length} admitted</span></div>
          </div>}
        </section>
        : view === "incidents"
          ? <section className="production-data" aria-labelledby="incidents-heading">
            <div className="result-heading">
              <div><p className="eyebrow">Operations · Incidents</p><h1 id="incidents-heading">Operational incidents</h1></div>
              <span className="scope">{presentation?.venue.condition ?? "WAITING"}</span>
            </div>
            <p>Incidents are written as evidence objects, not badges. The page keeps trigger, occurrences, expected facts, observed facts, repairs, deadlines, resolution, and review visible.</p>
            {presentation && controls && <div className="summary-grid">
              <article>
                <span>Venue trigger</span>
                <strong>{presentation.venue.condition}</strong>
                <p>Occurrences: {presentation.freshness.length} freshness classes. Deadline: {presentation.venue.wind_down_deadline ? new Date(presentation.venue.wind_down_deadline).toISOString() : "none"}. Resolution: {presentation.lifecycle.reconciliation_state}.</p>
              </article>
              <article>
                <span>Command-path incident</span>
                <strong>{controls.resume.gates.filter((gate) => gate.outcome === "FAILED").length} failed gates</strong>
                <p>Expected: authenticated command authority. Observed: {controls.resume.reason_codes.join(" · ")}. Repair: maintain read-only status until the command path is admitted.</p>
              </article>
            </div>}
            {presentation && <div className="production-provenance">
              <div><strong>Expected facts</strong><span>{presentation.safety.reason_codes.join(" · ")}</span></div>
              <div><strong>Observed facts</strong><span>{presentation.safety.posture} · {presentation.lifecycle.runtime_lifecycle}</span></div>
              <div><strong>Review</strong><span>Continue audit on the current canonical evidence only.</span></div>
            </div>}
          </section>
          : <section className="production-data" aria-labelledby="evidence-audit-heading">
            <div className="result-heading">
              <div><p className="eyebrow">Operations · Evidence & Audit</p><h1 id="evidence-audit-heading">Contextual explanations</h1></div>
              <span className="scope">LEARNING</span>
            </div>
            <p>Contextual explanations stay attached to the exact values already admitted into the runtime views. They explain the terms without changing authority.</p>
            <div className="summary-grid">
              <article><span>Base asset</span><strong>{controls?.inventory_basis.base_asset ?? "—"}</strong><p>The authoritative inventory is measured in the base asset held by the current runtime.</p></article>
              <article><span>Quote asset</span><strong>{presentation?.capital.capital_envelope.kind === "quote_quantity" ? "quote asset" : "—"}</strong><p>Capital, reserves, and commitments are expressed in the quote asset envelope.</p></article>
              <article><span>Inventory basis</span><strong>{controls?.inventory_basis.source ?? "—"}</strong><p>Reconciliation-ledger inventory is the operator-visible basis for command consequences.</p></article>
              <article><span>Allowed commands</span><strong>{presentation?.safety.allowed_command_classes.length ?? 0}</strong><p>Only the admitted command classes appear here; the browser never upgrades them into dispatch authority.</p></article>
            </div>
          </section>;

  return <main className="workspace empty">
    <p className="eyebrow">Operations · {view === "command-center" ? "Command Center" : view === "qualification" ? "Qualification" : view === "reconciliation" ? "Reconciliation" : view === "incidents" ? "Incidents" : "Evidence & Audit"}</p>
    {error && <p className="error" role="alert">{error}</p>}
    {page}
  </main>;
}


export function App({ research }: { research: ResearchPort }) {
  const initialRoute = routeFromHash(window.location.hash);
  const [operationsView, setOperationsView] = useState<OperationsView>(initialRoute.operationsView);
  useEffect(() => {
    if (initialRoute.researchRedirectTo) window.location.assign(initialRoute.researchRedirectTo);
    const onHashChange = () => {
      const route = routeFromHash(window.location.hash);
      if (route.researchRedirectTo) {
        window.location.assign(route.researchRedirectTo);
        return;
      }
      setOperationsView(route.operationsView);
    };
    window.addEventListener("hashchange", onHashChange);
    return () => window.removeEventListener("hashchange", onHashChange);
  }, []);
  return <div className="shell"><a className="skip-link" href="#main-content">Skip to content</a><aside><div className="brand"><span>GRIDLAB</span><strong>Operator Studio</strong></div><Navigation operationsView={operationsView} /></aside><div className="main" id="main-content" tabIndex={-1}><AuthorityHeader /><OperationsWorkspace research={research} view={operationsView} /></div></div>;
}
