# 63 — Refine the Research Studio V2 guided shell

**What to build:** Align the independently built Research Studio V2 foundation
with the approved light, guided shell so every subsequent destination starts from
one accessible, responsive, backend-connected interaction system.

**Blocked by:** 62 — Establish the Research Studio V2 frontend (resolved and
merged).

**Status:** ready-for-agent

## Required context

Read `AGENTS.md`, the migration map, `CONTEXT-MAP.md`, the Operator Studio domain
context, the complete Ticket 62 including its Answer, and
`research-studio-v2-ui-contract.md`. The UI contract is the stable implementation
reference for the approved sketch.

## Current problem

Ticket 62 correctly proved the independent V2 application, routing, project API,
and Classic isolation, but its first-pass workspace gives project administration
too much visual weight and gives the operator too little workflow guidance. The
approved refinement uses a lighter system, compact persistent context, clear
step state, one next action, and honest readiness without implementing the later
Data or Research features.

## Required behaviour

- Refine only `frontend-research-v2`; do not extend or visually restyle Classic
  Studio and do not replace the Shared Studio backend.
- Implement the approved persistent product header, compact project context,
  ordered Data/Research/Results/Candidates workflow, compact jobs/failure
  affordance, and subordinate `Manage project` interaction described in the UI
  contract.
- Use the approved light visual direction with coherent reusable tokens for
  surfaces, text, borders, emphasis, status, spacing, typography, and focus.
  Avoid dark trading-terminal chrome, oversized project forms, and decorative
  dashboard filler.
- Preserve all Ticket 62 backend-connected project behaviour: create, list,
  open, resume, rename, lifecycle transition, expected-revision concurrency,
  refresh/deep-link restore, offline/stale/not-found handling, and the explicit
  Classic Operations route.
- Present accurate destination readiness. Until later tickets land, Data has one
  honest `No dataset selected` next step and Research, Results, and Candidates
  explain their real prerequisite. Do not invent dataset inventory, experiment
  results, or eligibility.
- Keep durable job state visible across destination navigation using existing
  backend facts where a contract already exists; otherwise retain a clearly
  empty reserved state. Do not create a second job store.
- Preserve the executable architecture guard against Classic frontend imports.
- Add Research Studio V2 to the repository's proportionate frontend verification
  routing so later V2 changes are not omitted from normal affected-frontend
  checks. Do not broaden every small edit into the historical complete gate.

## Acceptance criteria

- [ ] Desktop and 390 px layouts implement the approved shell without clipped,
  overlapping, or horizontally stranded primary controls.
- [ ] Project administration is subordinate to the workflow and rename/state
  changes retain Ticket 52 validation and stale-revision behaviour.
- [ ] Data, Research, Results, and Candidates are keyboard-operable, URL-restored,
  ordered consistently, and expose an exact current/blocked state without colour
  alone.
- [ ] Loading, empty, disconnected, stale, not-found, invalid-transition, and
  backend-failure states remain honest and actionable.
- [ ] Classic Operations remains reachable and visually/semantically separate;
  no Paper, Testnet, live, or arbitrary-operation authority appears in V2.
- [ ] The V2 architecture-isolation guard, typed project contracts, focused unit
  tests, accessibility checks, responsive browser flows, build, and affected
  verification routing pass.
- [ ] No Data inventory, strategy editor, experiment result, metric, readiness
  decision, or candidate eligibility is fabricated to fill the refined shell.

## Non-goals

- Do not implement Ticket 53 Data selection or any Ticket 54–60 feature.
- Do not change engine, archive, project, job, result, evidence, or candidate
  semantics merely to simplify the frontend.
- Do not cut over from Classic Research or remove Classic routes.
- Do not add a general-purpose component library unless a demonstrated V2 need
  justifies it within this ticket.

## Verification and handoff

Use a focused red/green loop for affected V2 components and routing, then run V2
typecheck, focused unit tests, production build, and the real-backend shell browser
flow at desktop and 390 px. Run the narrow situation-aware verifier selected for
the changed paths after V2 verification routing is updated. Record whether each
claim is unit/fake-backed or real-backend browser evidence.

The primary agent owns visual consistency, architecture, backend semantics,
integration, review, and final acceptance. It may use GPT-5.4 mini or another
cheaper capable worker for bounded styling, mechanical component extraction, or
focused test work, but must review the complete diff and personally verify the
acceptance criteria.

## Required branch, commit, merge, and next ticket

- Integration base: `codex/regime-aware-research-studio-migration`, with Tickets
  52 and 62 merged
- Feature branch: `codex/ticket-63-refine-research-v2-shell`
- Required commit message: `feat(studio): refine Research Studio V2 guided shell`

```powershell
git switch codex/regime-aware-research-studio-migration
git status --short
git switch -c codex/ticket-63-refine-research-v2-shell
```

After implementation and focused verification, resolve this ticket with an
evidence-backed `Answer`, stage only ticket-owned files, create the required
commit, and confirm a clean feature branch. The integrator then runs:

```powershell
git switch codex/regime-aware-research-studio-migration
git merge --no-ff codex/ticket-63-refine-research-v2-shell
git status --short
```

Report `COMPLETE` or `BLOCKED`, branch, commit SHA, integration status, exact
tests, visual/browser evidence, warnings, and risks. If complete and merged,
Ticket 53 is the next ticket.

