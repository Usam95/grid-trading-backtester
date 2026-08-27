# 54 — Deliver guided regime-aware configuration

**What to build:** Make regime-aware adaptive grid configuration the primary
Research experience, with safe backend-owned starting values for a less
experienced operator and a complete advanced catalogue for every supported
strategy parameter.

**Blocked by:** 53 — Bind Data selections to Research projects.

**Status:** ready-for-agent

## Frontend target (Research Studio V2)

Implement the Research destination in `frontend-research-v2`, replacing its
honest prerequisite state after Ticket 53 binds an admitted dataset and range.
Follow `research-studio-v2-ui-contract.md`: preserve the shared shell and make
Strategy the first guided stage within Research. Do not add this workflow to
Classic Grid Lab or import Classic frontend components. Classic remains available
until Ticket 61 cutover.

## Current problem

The existing Grid Lab exposes part of the configuration, but the operator cannot
confidently choose values such as observation windows, confirmations, cooldowns,
or transition thresholds, and not every supported parameter is visible. The UI
must explain consequences without pretending that defaults are profitable.

## Required behaviour

- Organize the canonical configuration into these groups: Core grid, Range
  adaptation, Regime classifier, Transition policy, State action policy, Sizing
  and bootstrap, Costs and execution, Risk and constraints, and Venue rules.
- Provide Guided and Advanced presentations over one canonical schema, never two
  semantic models. Guided mode shows backend-recommended research defaults and
  essential choices; Advanced exposes the complete supported catalogue.
- Every field includes canonical name, plain-language purpose, unit, legal range
  or allowed values, default source/version, whether fixed or search-eligible,
  interactions, and the operational consequence of increasing/decreasing it
  where meaningful.
- Backend validation owns cross-field rules, warm-up requirements, derived
  values, venue constraints, and invalid combinations. The browser renders the
  returned effective configuration and reasons.
- Explicitly model observation, confirmation, hysteresis/persistence, cooldown,
  transition progress, and actions in each adaptation state. Keep adaptation
  states distinct from analytical market-regime cells.
- Only the regime-aware strategy is editable as the primary strategy. Fixed and
  legacy price-drift grids appear later as benchmark choices, not alternative
  primary configuration modes.
- Saving creates a versioned project configuration identity. Editing after a job
  starts creates a new draft/revision and never mutates submitted evidence.

## Acceptance criteria

- [ ] The catalogue is generated or validated against the backend schema so no
  supported regime-aware parameter is silently omitted.
- [ ] A novice can accept explained backend defaults and reach a valid effective
  configuration without knowing bar-level terminology in advance.
- [ ] An advanced operator can inspect and edit every supported parameter using
  correct units and constraints.
- [ ] Cross-field invalid combinations fail with field-linked, actionable
  backend messages.
- [ ] The review shows requested values, effective/derived values, dataset interval
  consequences, warm-up, estimated eligible replay start, and configuration
  identity before submission.
- [ ] Materially different valid configurations produce different canonical
  identities and reach the backend unchanged.
- [ ] Tests cover schema/catalogue completeness, defaults, cross-field failures,
  guided/advanced parity, revision immutability, accessibility, and responsive
  progressive disclosure.

## Non-goals

- Do not claim recommended defaults are optimal or profitable.
- Do not execute parameter search or add candidate ranking.
- Do not reintroduce the older drift-triggered teardown/rebuild behaviour as
  regime-aware execution.

## Verification and handoff

Run focused canonical configuration tests, backend route tests, catalogue parity
tests, affected frontend tests, and one browser flow through Guided review. In the
Answer, list any canonical parameters intentionally not exposed and justify why;
the expected list is empty unless the backend marks them internal-only.

The primary agent owns canonical parameter semantics, backend validation,
identity/revision rules, integration, review, and final acceptance. It may use
GPT-5.4 mini or another cheaper capable worker for bounded catalogue rendering,
copy, or focused tests, but must review the full diff and verify Guided/Advanced
parity and every acceptance criterion.

## Required branch, commit, merge, and next ticket

- Integration base: `codex/regime-aware-research-studio-migration`, with Ticket 53 merged
- Feature branch: `codex/ticket-54-regime-aware-configuration`
- Required commit message: `feat(studio): add guided regime-aware configuration`

```powershell
git switch codex/regime-aware-research-studio-migration
git status --short
git switch -c codex/ticket-54-regime-aware-configuration
```

After implementation and focused verification, resolve this ticket with its
evidence-backed `Answer`, stage only ticket-owned files, create the required
commit, and confirm a clean feature branch. The integrator then runs:

```powershell
git switch codex/regime-aware-research-studio-migration
git merge --no-ff codex/ticket-54-regime-aware-configuration
git status --short
```

Report `COMPLETE` or `BLOCKED`, branch, commit SHA, integration status, tests,
warnings, and risks. If complete and merged, Ticket 55 is the next ticket.
