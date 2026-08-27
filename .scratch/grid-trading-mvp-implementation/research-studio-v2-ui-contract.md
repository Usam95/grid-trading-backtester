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
