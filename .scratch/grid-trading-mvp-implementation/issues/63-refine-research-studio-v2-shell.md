# 63 — Refine the Research Studio V2 guided shell

**What to build:** Align the independently built Research Studio V2 foundation
with the approved light, guided shell so every subsequent destination starts from
one accessible, responsive, backend-connected interaction system.

**Blocked by:** 62 — Establish the Research Studio V2 frontend (resolved and
merged).

**Status:** resolved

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

- [x] Desktop and 390 px layouts implement the approved shell without clipped,
  overlapping, or horizontally stranded primary controls.
- [x] Project administration is subordinate to the workflow and rename/state
  changes retain Ticket 52 validation and stale-revision behaviour.
- [x] Data, Research, Results, and Candidates are keyboard-operable, URL-restored,
  ordered consistently, and expose an exact current/blocked state without colour
  alone.
- [x] Loading, empty, disconnected, stale, not-found, invalid-transition, and
  backend-failure states remain honest and actionable.
- [x] Classic Operations remains reachable and visually/semantically separate;
  no Paper, Testnet, live, or arbitrary-operation authority appears in V2.
- [x] The V2 architecture-isolation guard, typed project contracts, focused unit
  tests, accessibility checks, responsive browser flows, build, and affected
  verification routing pass.
- [x] No Data inventory, strategy editor, experiment result, metric, readiness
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


## Answer

COMPLETE. The Research Studio V2 shell was refined to the approved light, guided
direction. Only `gridlab-studio/frontend-research-v2` (plus its committed dist),
the shared verification routing, and this ticket were touched; Classic Studio
source and dist were not changed.

### What changed

- **Compact product header** (`ProductHeader.tsx`): Research-only authority
  statement, backend connection state, a compact reserved durable-jobs affordance
  (`No active jobs` — no second job store, no fabricated progress), and a
  distinct Classic Studio Operations link. No Paper/Testnet/live control.
- **Compact current-project bar** (`ProjectWorkspace.tsx`): name, lifecycle
  badge, project id + revision, and subordinate `Manage project` / `All
  projects` actions. The large always-visible admin form is gone.
- **Subordinate Manage project dialog** (`ManageProjectDialog.tsx`): a
  focus-trapped modal (initial focus, Escape, backdrop dismiss, Tab containment)
  hosting rename + lifecycle. Every Ticket 52 semantic is preserved:
  `expected_revision` on all mutations, fail-closed invalid transitions with
  the backend reason, and stale-revision resync without overwrite. It closes on
  success and stays open (showing the reason) on refusal.
- **Ordered workflow with honest per-step state** (`WorkflowNav.tsx` +
  `research/workflow.ts`): Data → Research → Results → Candidates, each showing
  an exact backend-derived state (`Action required`, `Waiting for data`,
  `No experiments`, `No candidates`) with a non-colour glyph. State is
  derived only from real `project.references` and `lifecycle_state` — no
  fabricated dataset/run/result/candidate.
- **Destination panel** (`DestinationPanel.tsx`): one heading, one status
  callout, and one primary next action — a real navigation to the prerequisite
  when blocked, or an explicit disabled `arrives in a later ticket` affordance
  for not-yet-built capabilities.
- **Refined light visual tokens** (`styles.css`): reusable surface/text/border/
  emphasis/status/spacing/typography/focus tokens, step cards, status callout,
  modal, and 390 px responsive rules. No dark trading-terminal chrome.
- **Affected-frontend verification routing**: `verify.py` `_is_frontend` now
  recognises `frontend-research-v2` and its dist, routing V2 changes to the
  `frontend` profile. `verify_frontend.py` now verifies every registered
  frontend (typed Studio + Research V2): per-app engines pin, frozen install,
  OpenAPI + generated-contract determinism, and the selected script sequence.
  Added `.gitattributes` `eol=lf` for the V2 generated contract, mirroring
  Classic, so the contract check is byte-deterministic across checkouts.

### Verification (vendored Node 24.14.0 / pnpm 11.9.0)

- V2 `typecheck` — pass (real tool).
- V2 `test` (Vitest) — **28 passed** (4 files), fake-backend + jsdom. New:
  per-step honest state, blocked→prerequisite navigation, Manage dialog
  subordination/rename-close, and `research/workflow.test.ts` derivation.
- V2 `build` — pass (real tool).
- V2 `test:browser` (Playwright, **real** Ticket 52 backend on 127.0.0.1:8014)
  — **4 passed**: create→open→navigate→refresh→reopen with visible per-step
  state and hidden admin; Manage dialog valid + invalid (fail-closed)
  transition; stale-revision refusal with no overwrite; 390 px reading order;
  both `/research-v2/` and unchanged `/studio/` served.
- Routed frontend profile `python tools/verify.py --profile frontend` — **exit
  0**: V2 28/28 + contract deterministic + build, then typed Studio 97/97 +
  build, `typed frontend verification accepted`.
- Baseline routing `tests/baseline/test_verification_profiles.py` +
  `test_verify_frontend_profiles.py` — **18 passed**, incl. new V2-routing
  assertions.

### Evidence provenance

Backend persistence, concurrency refusals, deep-link restore, and the
both-surfaces probe are **real-backend Playwright** results. Unit assertions use
a labelled deterministic in-memory fake mirroring Ticket 52 semantics. No
economic value, dataset, or evidence number is claimed anywhere in the shell.

### Warnings / risks

- Pre-existing, unrelated **Classic** `GridLabPanel.test.tsx` flake (divergence
  note `waitFor` timeout) recurs intermittently (~2/3 runs) and can fail the
  combined frontend profile even though V2 is fully green; confirmed present on
  a clean stashed tree. No Classic source was modified. `FRONTENDS` iterates
  V2 first so the newly-wired V2 verification is not gated behind that flake; a
  clean end-to-end run (exit 0) was captured above.
- The durable-jobs affordance is intentionally a reserved empty state until a
  job contract exists (later ticket); it is not a second job store.

### Branch / commit / merge

- Feature branch: `codex/ticket-63-refine-research-v2-shell` (see commit/merge
  SHAs in the integration report).
