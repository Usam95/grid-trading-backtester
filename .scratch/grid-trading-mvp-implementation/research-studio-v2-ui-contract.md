# Research Studio V2 UI contract

This document records the approved Research Studio V2 direction so implementation
tickets do not depend on transient conversation sketches. It is the visual and
interaction baseline for Tickets 53–61 and 63. It refines, but does not replace,
the backend, evidence, identity, or authority rules in the domain documents.

## Product boundary

- Research Studio V2 is the Research-only frontend served at `/research-v2/`.
- The Shared Studio backend remains authoritative for projects, datasets,
  configurations, jobs, results, evidence, gates, and candidate decisions.
- Classic Studio remains available during additive migration. Research frontend
  cutover occurs only in Ticket 61 after parity is proven.
- The frontend has no Paper, Testnet, live-trading, or operating-system authority.
- Fixed grids and the legacy price-drift grid are benchmarks. Regime-aware grid
  execution is the only editable primary strategy family.

## Approved shell

Use a calm, light, high-contrast visual system with white primary surfaces, a
very light neutral page background, restrained blue emphasis, subtle borders,
and minimal shadow. Dark or high-chrome trading-terminal styling is not the
target. The implementation must remain responsive and accessible.

The persistent shell contains:

1. A compact product header with `GridLab Research Studio`, the explicit
   read-only Research authority statement, backend connection state, a compact
   durable-jobs affordance, and a clearly separate route to Classic Operations.
2. A compact current-project bar with project name, lifecycle state, project ID
   and revision affordance, `Manage project`, and `All projects`.
3. One ordered primary workflow:
   `Data -> Research -> Results -> Candidates`.
4. Per-step state text such as `Action required`, `Waiting for data`,
   `No experiments`, or the exact backend-owned readiness state. Colour is never
   the only carrier of state.
5. One clear page heading, one primary next action, and honest empty, blocked,
   loading, stale, disconnected, failed, and unavailable states.

Project renaming and lifecycle transitions are administrative actions. They
belong in a `Manage project` dialog or similarly subordinate surface, not in a
large always-visible form. Invalid or stale-revision updates remain fail-closed
and show the backend reason.

The durable-jobs affordance remains visible while navigating. It shows running,
queued, cancelling, failed, and completed work with reattachment links, but it
must not become a second job store or fabricate progress.

## Destination composition

### Data

Lead with a simple `Choose symbol` control. Selecting a backend-listed symbol
immediately shows its official availability, downloaded analysis ranges,
continuous strict replay ranges, and a qualified text state such as `Available
locally`, `Partially downloaded`, `Not downloaded`, or `Blocked`. If data is
missing or defective, place the contextual `Download available history` or
`Repair missing data` action beside the coverage and show backend estimates,
durable progress, cancellation, and reconnect behaviour.

Let the operator explicitly choose `Analyze data` or `Use for strict replay`,
then select a backend-reported range. Keep a stable selection/readiness summary
with exact blocking reasons at the decision point. Put row counts, gaps,
duplicates, exclusions, bytes, freshness, and archive/dataset/partition
identities under `Review data quality and provenance`; never hide a blocker only
inside that disclosure. The project-changing primary action is `Use in Research`
only for a backend-admitted strict range. Browsing or changing a selection never
auto-binds it. At narrow widths the summary follows the chooser in reading order
and controls remain in normal flow without horizontal page overflow.

### Research

Use one guided workflow within the destination: Strategy, Benchmarks, Search,
and Review/Run. Regime-aware configuration is organized into Core grid, Range
adaptation, Regime classifier, Transition policy, State action policy, Sizing
and bootstrap, Costs and execution, Risk and constraints, and Venue rules.
Guided and Advanced are two presentations over the same backend schema.

### Results

Lead with a project-scoped catalogue of jobs and immutable results. A selected
candidate opens an analysis workspace with Overview, Grid & trades, Performance,
Regimes & adaptation, Robustness, Evidence & audit, and Compare. Missing later-
ticket evidence is labelled unavailable and is never synthesized.

### Candidates

Show backend-ranked eligible survivors, rejected candidates, gate reasons,
alternatives, selection rationale, and immutable handoff preparation. Selection
is not qualification, package admission, runtime start, or permission to trade.

## Current readiness snapshot — 2026-12-02

Research Studio V2 is a real, project-scoped Research workspace through
`Data -> Research -> Results`. The project spine, backend-owned data selection,
regime-aware configuration, benchmark registry/comparison, durable search
lifecycle, persistent job visibility, immutable Results catalogue, exact result
loading, provenance, accounting, gates, and section-first artifact retrieval
are implemented capabilities. They are not browser fixtures, profitability
proof, or permission to trade.

The snapshot below is intentionally tiered. A tier is not implied by another
tier, and a documentation change cannot promote a lower tier.

| Readiness tier | Current status | What is proven | What is still required |
| --- | --- | --- | --- |
| Research workflow readiness | **READY WITH CAVEATS** | Project create/reopen, explicit strict-replay data binding, configuration review/save, benchmark selection, bounded research submission, durable job inspection/reattachment, and immutable Results review. | Keep the bounded backend admission and fail-closed identity rules; do not generalize capacity or evidence beyond declared inputs. |
| Complete evidence-product readiness | **IMPLEMENTED; CUTOVER UNPROVEN** | Tickets 58 and 59 provide grid/trade exploration, comparison, robustness, gates, audit navigation, and reconnect/reuse. | Ticket 61 must verify parity, historical access, and complete migration workflows before Classic Research retirement. |
| Candidate decision and promotion readiness | **DEVELOPMENT WORKFLOW IMPLEMENTED; PROMOTION NOT READY** | Ticket 60 implements backend-ranked decision, rejected alternatives, rationale, and preparation-only handoff. Its positive browser tests use synthetic upstream evidence. | Real incomplete evidence and the historically exposed reserved holdout remain ineligible. Promotion/qualification is a separate authority-bearing workflow. |
| Research frontend migration/cutover readiness | **NOT READY** | V2 and Classic are served side by side; V2 is not the default Research surface. | Ticket 61 parity, deep-link/error/accessibility/responsive evidence, and a reviewed retirement/compatibility plan. |
| Capacity qualification | **BOUNDED, NOT GENERAL** | Ticket 92 sealed bounded selected-replay and staged-search admission; Ticket 59 refreshed the exact-identity Ticket 79 raw measurements for the current workstation. The synthetic capacity workload is separate from Ticket 59's verified production archive. | The full 10,000-trial canonical workload remains explicitly **UNQUALIFIED**; the heartbeat target remains missed and unavailable cloud/venue dimensions remain limits. |

Research-only workflow readiness is not candidate/promotion readiness. Candidate
selection must consume backend-owned complete evidence, admissibility, hard
gates, provenance, and immutable identities. The browser must never infer
eligibility from an attractive result, a populated section, or a passing UI
state.

## Readiness matrix

This matrix is the concise handoff between capability, authority, destination,
verification, and the remaining claim/blocker. The linked tests are evidence of
the named seam; they do not turn fixture-backed or bounded evidence into a
promotion claim.

| Capability | Backend authority | V2 destination | Verification evidence | Blocking ticket or claim |
| --- | --- | --- | --- | --- |
| Project and Data binding | [Shared Studio routes/client](../../gridlab-studio/backend/app.py) and [typed V2 client](../../gridlab-studio/frontend-research-v2/src/research/client.ts) own archive readiness, ranges, and project identity. | [Data](../../gridlab-studio/frontend-research-v2/src/components/DataWorkspace.tsx) | [Ticket 53 backend tests](../../gridlab-studio/tests/test_ticket53_data_project_binding.py), [Data tests](../../gridlab-studio/frontend-research-v2/src/components/DataWorkspace.test.tsx), real-backend browser flow in [V2 browser tests](../../gridlab-studio/frontend-research-v2/tests/browser/research-v2-shell.spec.ts). | No product blocker; strict replay still requires a backend-admitted verified range. |
| Regime-aware configuration | Backend catalogue, activation rules, preview, validation, and immutable project/data-bound save. | [Research / configuration](../../gridlab-studio/frontend-research-v2/src/components/ResearchConfiguration.tsx) | [Ticket 54](issues/54-guided-regime-aware-configuration.md), [Ticket 54A](issues/54a-conditional-configuration-disclosure.md), [configuration tests](../../gridlab-studio/frontend-research-v2/src/components/ResearchConfiguration.test.tsx). | No product blocker. |
| Benchmarks and comparison context | Backend benchmark catalogue, identity sealing, project-scoped jobs, cache/reuse, and compatibility comparison. | [Research / Benchmarks](../../gridlab-studio/frontend-research-v2/src/components/ResearchBenchmarks.tsx) | [Ticket 55](issues/55-stored-benchmark-registry.md), [Ticket 65](issues/65-restore-benchmark-comparability.md), and deterministic verification in [Ticket 90](issues/90-restore-deterministic-v2-verification-gates.md). | No product blocker; framework warnings and hard-coded historical label remain unresolved debt. |
| Search and durable job visibility | Backend search planning, domain/admission, durable lifecycle, cancellation, restart/reattach, artifact identity, and project-scoped summary. | [Research / Search](../../gridlab-studio/frontend-research-v2/src/components/ResearchExecution.tsx) plus the persistent header. | [Ticket 56](issues/56-durable-parameter-search.md), [Ticket 83](issues/83-preserve-search-failures-and-project-admissibility-consistently.md), [Ticket 91](issues/91-add-persistent-v2-durable-job-visibility.md), [Ticket 92](issues/92-complete-research-capacity-qualification.md). | Bounded admission only; full canonical 10,000-trial replay is **UNQUALIFIED**. |
| Results catalogue and immutable detail | Backend result catalogue, exact job/result/artifact identities, provenance, gates, accounting, and section-first retrieval. | [Results](../../gridlab-studio/frontend-research-v2/src/components/ResultsWorkspace.tsx) | [Ticket 57 backend tests](../../gridlab-studio/tests/test_ticket57_results_workspace.py), [artifact contract](../../gridlab-studio/tests/test_ticket88_research_artifacts.py), [Ticket 59](issues/59-comparison-robustness-evidence.md), and Results tests. | Catalogue and grid/trade evidence are implemented. Ticket 61 must prove historical job access and cutover parity. |
| Grid and trade evidence explorer | Backend exposes identity-bound candles plus exact grid plan epoch, order, fill, fee, paired rung sell, inventory, and terminal disposal evidence. | Results / **Grid & trades** | [Ticket 58](issues/58-grid-trade-evidence-explorer.md) acceptance and its canonical-engine/property/browser evidence. | Ticket 58 is resolved and integrated; historical unbound job families remain a separate Ticket 61 concern. |
| Comparison, robustness, and audit composition | Backend evidence artifacts and non-compensating gates own compatibility, walk-forward, panel/regime/adverse-execution, stress, concentration, and provenance. | Results / Performance, Regimes & adaptation, Robustness, Evidence & audit, Compare | [Ticket 59](issues/59-comparison-robustness-evidence.md), [Ticket 59 focused backend/browser tests](../../gridlab-studio/tests/test_ticket59_candidate_evidence.py), [real-backend browser scenario](../../gridlab-studio/frontend-research-v2/tests/browser/ticket-59-candidate-evidence.spec.ts), and [Ticket 46 producer tests](../../gridlab-studio/tests/test_ticket46_panel_robustness_jobs.py). | Tickets 58 and 59 are resolved. Two real candidates computed distinct stress evidence but failed economic gates; Search summaries with unverified paired-cycle provenance remain excluded. |
| Candidate decision and handoff | Backend-ranked admissibility, hard gates, identities, alternatives, rationale, and content-identified handoff manifest. | Candidates | [Ticket 60](issues/60-candidate-decision-handoff.md) acceptance and its decision/property/browser evidence. | Ticket 60 is resolved as a development-only workflow; promotion and runtime authority remain separate and current exposed holdout data stays ineligible. |
| Research frontend cutover | Shared backend seam plus a parity matrix over requests, identities, artifacts, errors, cancellation, reconnect, accessibility, and deep links. | V2 primary Research surface, with Classic compatibility paths as required. | [Ticket 61](issues/61-migration-parity-retirement.md) acceptance and its complete migrated Research browser workflow. | Ticket 61, after Tickets 53–60; Classic remains available and `/studio/` remains the default surface. |
| Operational qualification | Separate online-runtime/infrastructure authority and accepted production-data paper/Testnet/live qualification evidence. | Not a V2 Research destination. | Infrastructure/runtime qualification must be proven by its own canonical tickets and evidence; V2 documentation cannot substitute for it. | No V2 ticket grants Paper, Testnet, live, or operating-system authority. |

## Known unresolved documentation and verification debt

Ticket 93 does not silently close the audit findings. The repository still has
Pydantic field-shadow warnings for `schema`, Starlette/httpx TestClient and
FastAPI `on_event` deprecations, Node colour-environment warnings in browser
tooling, and the hard-coded `Audited XRPEUR legacy price-drift result` label in
the historical benchmark card. These remain maintenance debt until a code or
maintenance ticket fixes them. The referenced `docs/adr/` location is also
absent in this checkout; no ADR index or architectural decision is invented by
this ticket.

The persistent shell must accurately summarize durable work. Per-destination job
cards remain useful, but the compact durable-jobs affordance in the product
header must not claim `No active jobs` while project-scoped benchmark or search
work is running. Ticket 91 adds the backend-owned cross-navigation summary
without creating a second job store.

The V2 release baseline also requires deterministic verification. Mocked browser
routes must match the exact project-scoped request, durable-worker tests must
wait on durable lifecycle state, and typed capability guards must reject partial
ports before a detail request. Ticket 90 owns the verification baseline; Ticket
58 remains the owner of its selected-result cache and Results-port product
contract details.

The documentation baseline is part of readiness evidence. The README and
implementation map must distinguish implemented behavior, unavailable later
sections, partial capacity qualification, open Tickets 58–61, and the absence
of any Paper/Testnet/live authority. Ticket 93 owns this synchronization.

## Interaction and evidence rules

- URLs restore exact project and destination context; result URLs also restore
  search, run/candidate, and artifact identities.
- Browser navigation, filters, disclosure, and presentation state may be local.
  Financial calculations, readiness, compatibility, ranking, gates, and evidence
  identities remain backend-owned.
- Every action has a pending, success, refusal/failure, refresh, and reconnect
  behaviour appropriate to its backend lifecycle.
- Do not use placeholder facts, fake metrics, fabricated availability, or
  reconstructed trade markers. Honest placeholders state what dependency is
  missing and provide the safest next action.
- Use semantic controls, keyboard operation, visible focus, non-colour state
  distinctions, meaningful headings/landmarks, and layouts that remain usable at
  desktop and 390 px widths.
- Keep the shell visually consistent across tickets. A feature ticket may extend
  destination content but must not independently redesign global navigation,
  typography, spacing, colour semantics, or authority language.

## Agent execution policy

The primary implementation agent owns architecture, backend authority, financial
semantics, integration, review, and final acceptance. It may delegate bounded
mechanical work or focused tests to a cheaper capable model, such as GPT-5.4 mini
where available, but must inspect every delegated change, run the ticket's
focused verification, and take responsibility for the final diff. Model choice
never lowers acceptance criteria or evidence requirements.
