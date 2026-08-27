# 62 — Establish the Research Studio V2 frontend

**What to build:** Create an independent, sketch-aligned Research Studio V2
frontend from scratch and connect it to Ticket 52's real backend-owned Research
project API. The operator must be able to enter the new surface, create or open a
durable project, refresh or deep-link back to it, and navigate the future Data,
Research, Results, and Candidates workflow without inheriting the Classic Studio
frontend's shell, components, or visual system.

**Blocked by:** 52 — Establish the Research project spine (resolved and merged).

**Status:** resolved

## Why this corrective ticket exists

Ticket 52 correctly established the shared Research project backend and proved it
through an additive page inside the Classic Studio frontend. That interim page
also exposed a product-direction mismatch: the target is not a restyled Classic
page. The target is a separately structured Research frontend based on the
approved sketches, while the Shared Studio backend remains authoritative.

This ticket establishes that clean frontend boundary before Data, regime-aware
configuration, search, results, visualization, evidence, or candidate work
continues. Do not extend Ticket 52's Classic `Projects` page into the target UI.

## Canonical boundaries

- **Classic Studio frontend:** the current `/studio/` application with the
  dark/gold shell, left sidebar, established Research destinations, and
  Operations workspace. It stays available and functional during migration.
- **Research Studio V2 frontend:** the new Research-only application created by
  this ticket. It owns presentation, routing, interaction state, and typed API
  orchestration for the new workflow, but no financial or admission authority.
- **Shared Studio backend:** the existing FastAPI services, durable stores,
  `gridlab` engine, dataset/archive contracts, jobs, evidence, metrics, gates,
  and candidate decisions. Both frontends use this same authority.
- **Research frontend cutover:** a later parity-gated ticket. This ticket does not
  replace `/studio/` or make V2 the default.

“From scratch” means new frontend structure and visual implementation. It does
not authorize reimplementation of the engine, research calculations, dataset
readiness, project persistence, jobs, evidence, or ranking in TypeScript.

## Required application boundary

- Create a sibling React/TypeScript/Vite application and build artifact dedicated
  to Research Studio V2. It must not be implemented as another view inside the
  Classic Studio `App` component.
- Serve the production build from the Shared Studio backend at `/research-v2/`,
  including client-side deep-link fallback. Keep `/studio/` unchanged.
- Use the repository's pinned Node, pnpm, React, TypeScript, Vite, Vitest, and
  Playwright versions unless an incompatibility is proven.
- Generate V2 API types from the same backend-exported OpenAPI contract used by
  Studio. Generated types may be separate output, but there must be no
  hand-maintained duplicate request/response model or browser-owned policy.
- Do not import Classic Studio React components, its application shell, page
  modules, global stylesheet, or compiled assets. A small explicit shared
  contract/tooling seam is allowed; copied Classic UI code is not.
- Add an executable architecture check that fails if V2 imports from Classic
  frontend source or assets outside the approved contract/tooling seam.
- Keep build, typecheck, unit-test, browser-test, and development-server commands
  independently runnable for V2.

## Required product shell

Research Studio V2 must provide:

1. A compact product header identifying `GridLab Research Studio`, the current
   Research authority context, local/backend connection state, and an explicit
   link to open Classic Studio Operations. It must not imply online trading
   authority.
2. A persistent project context area showing the selected project name,
   lifecycle state, project identity affordance, and a way to return to the
   project list.
3. Four primary workflow destinations in this exact order: Data, Research,
   Results, Candidates. They are the main navigation, not items appended below
   the Classic sidebar.
4. A Projects landing experience that creates, lists, opens, renames, and resumes
   Ticket 52 backend projects. The URL and backend record are authoritative;
   browser storage is only a last-project convenience.
5. Honest empty destination states explaining what each later ticket will add.
   Placeholder content must not fabricate datasets, jobs, results, gates, or
   eligibility.
6. A reserved, non-intrusive place for durable job progress and backend failure
   explanations so later tickets do not need to redesign the shell.

## Visual and interaction contract from the approved sketches

- Use a light, neutral workspace with white content surfaces, restrained borders,
  a blue primary accent, dark readable text, and muted secondary text. Do not
  inherit the Classic dark/gold palette.
- Prefer a calm desktop research-tool composition: compact header, horizontal
  workflow navigation, generous whitespace, bounded readable content width, and
  clear cards/sections. Do not reproduce the Classic full-height left navigation.
- Use modest corner radii, minimal shadow, consistent control heights, and
  tabular numerals for identities and quantitative values. Visual hierarchy must
  come primarily from grouping, spacing, and typography rather than decoration.
- Project creation and project history must be visually distinct. The primary
  action must have a clear enabled, disabled, busy, success, and failure state.
- At narrow widths, preserve the reading order and make workflow navigation
  horizontally scrollable or compact without hiding the current destination.
- Provide visible keyboard focus, semantic landmarks/headings, labelled form
  controls, accessible validation/status messaging, at least 44-by-44 CSS-pixel
  pointer targets where practical, non-colour status cues, reduced-motion
  compatibility, and no keyboard trap.
- Avoid dense financial-dashboard decoration on the shell. Detailed charts and
  analysis belong to later Results tickets.

## Backend-connected behaviour

- Use Ticket 52's project list/create/get/update API without introducing another
  project store or V2-only backend record.
- Preserve project identity, revision, lifecycle, resume step, timestamps, and
  typed optional references exactly as returned by the backend.
- Send `expected_revision` on mutation and surface stale-update conflicts with a
  resync/retry explanation; never silently overwrite.
- Invalid lifecycle transitions remain backend refusals. The V2 frontend explains
  them but does not duplicate the transition policy.
- A copied project/destination URL and a browser refresh must restore the same
  backend project. Missing, unavailable, stale, and disconnected states must be
  distinct.
- Browser state must not create synthetic project success, infer backend health,
  or silently fall back to a different project.

## Acceptance criteria

- [x] `/research-v2/` serves an independently built Research Studio V2 app while
  `/studio/` continues to serve the unchanged Classic Studio frontend.
- [x] The V2 source has its own entry point, shell, routes, components, styles,
  tests, and build; it does not import Classic UI source, styles, or compiled
  assets, and an automated architecture check enforces this.
- [x] The rendered shell visibly follows the approved light, horizontally
  structured sketches rather than the Classic dark/sidebar composition.
- [x] Data, Research, Results, and Candidates appear as the four ordered primary
  destinations at desktop and narrow widths.
- [x] Against a real Shared Studio backend, an operator can create, list, open,
  rename, and resume a Ticket 52 Research project.
- [x] Refresh and copied deep links restore the same project and destination from
  backend identity; local storage remains non-authoritative.
- [x] Stale revision and invalid transition responses are represented accurately
  with no last-write-wins or browser policy duplication.
- [x] Honest empty states contain no reconstructed metrics, fixture results,
  invented readiness, or promotion claims.
- [x] V2 exposes Research-only authority and a clearly separated link to Classic
  Operations; it contains no runtime command or live activation control.
- [x] Keyboard navigation, focus visibility, headings/landmarks, form labels,
  status announcements, non-colour state, reduced motion, and responsive layout
  are covered by focused tests.
- [x] V2 typecheck, unit tests, production build, and a real-backend browser flow
  pass independently; the Classic focused frontend tests and build still pass.
- [x] Browser verification covers project create -> open -> navigate -> refresh
  -> reopen, one stale-revision refusal, narrow viewport behaviour, and Classic
  `/studio/` availability.
- [x] Documentation names the two frontend generations, local development URLs,
  build/test commands, backend sharing boundary, and the fact that cutover has
  not occurred.

## Required tests and evidence

- Contract/API tests proving V2 uses the Ticket 52 endpoints and typed responses.
- Unit tests for route restoration, project-state rendering, disabled/busy/error
  actions, stale-update recovery, and honest empty states.
- An architecture test proving the V2-to-Classic import prohibition.
- Accessibility-oriented component/browser assertions for keyboard traversal,
  focus, semantic names, status/error announcement, and narrow layout.
- A Playwright workflow against the real backend for project persistence and deep
  links, plus a probe that both `/research-v2/` and `/studio/` are served.
- Desktop and narrow screenshots attached to the ticket Answer for visual review.
  Screenshots are review evidence, not substitutes for behavioural assertions.
- Report whether every result came from real backend execution, a deterministic
  fake, a fixture, or a shape-only contract check.

## Non-goals

- Do not implement real Data inventory/selection, regime-aware configuration,
  benchmarks, parameter search, Results dashboards, the grid/trade explorer,
  robustness evidence, candidate selection, Qualification, or Operations.
- Do not remove or restyle the Classic Studio frontend.
- Do not copy the Classic `App` or split it mechanically into V2.
- Do not introduce a second FastAPI application, project database, job store,
  dataset inventory, evidence producer, or candidate-ranking implementation.
- Do not perform Research frontend cutover or redirect existing `/studio/` links.
- Do not treat visual similarity alone as completion; the project flow must use
  the real backend and survive refresh.

## Required agent execution and quality-control policy

Use a two-role implementation workflow when the agent environment supports model
selection:

### Bounded implementation agent

- Prefer GPT-5.4 mini, if available, for clearly bounded work such as application
  scaffolding, individual components, isolated styles, generated-contract wiring,
  focused unit/browser tests, documentation mechanics, and build configuration.
- Give the implementation agent one explicit subtask and file-ownership boundary
  at a time. It must preserve unrelated work and return its diff, tests, warnings,
  assumptions, and unresolved questions to the coordinator.
- The implementation agent may mark its assigned subtask complete, but it must
  not declare the ticket resolved, approve architecture, weaken an acceptance
  criterion, merge the feature branch, or report `COMPLETE` for Ticket 62.
- It must stop and escalate rather than guess when work touches application
  boundaries, backend authority, persistence, concurrency, provenance, generated
  contract ownership, routing/cutover semantics, security, financial meaning,
  accessibility trade-offs, or a deviation from this ticket.

### Main/coordinator agent

- Use a stronger model for ticket-level coordination and retain ownership of the
  V2/Classic isolation architecture, Shared Studio backend boundary, public
  routes, project concurrency semantics, design interpretation, accessibility,
  integration, and final acceptance.
- Review every implementation-agent diff against `AGENTS.md`, this complete
  ticket, the canonical map, domain language, and the approved visual direction.
  Do not accept a result merely because its focused tests pass.
- Personally verify the absence of prohibited Classic imports, inspect desktop
  and narrow screenshots, validate real-backend behaviour, review generated
  contract changes, and confirm that no policy or calculation moved into the
  browser.
- Run or independently confirm the required focused verification after all
  delegated changes are integrated on the feature branch. Resolve conflicts and
  regressions without delegating the acceptance decision back to the cheaper
  implementation agent.
- Only the main/coordinator agent may change this ticket to `resolved`, write the
  final `Answer`, declare `COMPLETE`, approve the required commit, and authorize
  the `--no-ff` merge into the integration branch.

If GPT-5.4 mini is unavailable, use the cheapest capable implementation model
offered by the environment under the same bounded ownership and escalation rules.
Model cost never justifies skipping evidence, weakening scope, or accepting an
architecturally incorrect implementation.

## Required implementation report

The ticket `Answer` must lead with `COMPLETE` or `BLOCKED` and include:

- the application boundary chosen and proof that Classic UI imports are absent;
- what was built and what intentionally remains a placeholder;
- all source, configuration, backend-mount, contract, test, and documentation
  files changed;
- exact typecheck, unit, build, architecture, backend, and browser commands and
  results;
- real-backend versus fixture/mock/shape-only evidence;
- desktop and narrow screenshot locations;
- known warnings, performance/accessibility limitations, and remaining risks;
- confirmation that Classic `/studio/` still works and cutover did not occur;
- whether Ticket 53 is ready to be rewritten and started in V2.

Only the main/coordinator agent may mark this ticket resolved, and only when every
acceptance criterion is genuinely met. If blocked, leave it unresolved, preserve
evidence, do not merge, and state the exact missing authority, decision,
dependency, or failing verification.

## Required branch, commit, merge, and next ticket

- Integration base: `codex/regime-aware-research-studio-migration`, with Ticket 52 merged
- Feature branch: `codex/ticket-62-research-studio-v2-shell`
- Required commit message: `feat(studio): establish Research Studio V2 shell`

Start from a clean integration branch:

```powershell
git switch codex/regime-aware-research-studio-migration
git status --short
git switch -c codex/ticket-62-research-studio-v2-shell
```

Read `AGENTS.md`, the canonical implementation map, this complete ticket,
`CONTEXT-MAP.md`, and the Operator Studio domain language before editing. Rename
the agent task exactly `Ticket 62 — Establish the Research Studio V2 frontend`
and change this ticket from `ready-for-agent` to `claimed` before implementation.

After implementation and focused verification, the main/coordinator agent reviews
the complete feature branch. Only after acceptance may that coordinator update
this ticket to resolved, append its evidence-backed `Answer`, stage only
ticket-owned files, verify author and committer identity, create the required
commit, and confirm the feature branch is clean. The integrator then runs:

```powershell
git switch codex/regime-aware-research-studio-migration
git merge --no-ff codex/ticket-62-research-studio-v2-shell
git status --short
```

The final report must include the feature commit SHA, integration merge SHA or
`not merged`, verification, warnings, risks, and next step. If complete and
merged, revise Ticket 53 to implement the first real Data/project slice inside
Research Studio V2; Ticket 54 remains paused until its V2 dependencies and scope
are explicitly revised. Do not start either ticket automatically.

---

## Answer

**COMPLETE.**

### Application boundary and Classic-import proof

A new sibling app `gridlab-studio/frontend-research-v2/` (Vite + React 19 +
TypeScript, repo-pinned toolchain) builds to `frontend-research-v2-dist/` and is
served by the Shared Studio backend at `/research-v2/`. It is not a view inside
the Classic `App`. It uses hash routing, so deep links/refresh send only
`/research-v2/` to the server and still restore the exact project + destination
(no per-path fallback needed). Classic `/studio/` is unchanged and still the
default surface; cutover did not occur.

Classic-UI imports are absent and enforced by an executable check:
`src/architecture.test.ts` fails if any V2 source references the Classic
frontend directory/build output or imports outside its own `src` tree
(20 unit tests pass, including this guard). Types come only from the
backend-exported OpenAPI contract (`openapi.json` → `src/api/schema.d.ts`, via
`pnpm run contracts:generate`); no hand-maintained duplicate model and no
V2-only project store.

### Built vs. placeholder

Built: product header (identity, Research authority context, live backend
connection state, distinct Classic Operations link, no live/runtime control);
persistent project context (name, lifecycle badge, project-id affordance, back
to list); the four ordered destinations Data → Research → Results → Candidates
as the primary horizontal nav; Projects landing (create/list/open/rename/resume
against Ticket 52 endpoints with `expected_revision`); honest empty destination
states; reserved job/failure region; distinct missing/offline/stale/not-found
states; light sketch-aligned visual system. Placeholder (honest, no fabricated
data): real Data inventory/selection, regime-aware configuration, search,
Results dashboards, evidence, and candidate selection — each explicitly labelled
"not built here yet".

### Files changed

New app `gridlab-studio/frontend-research-v2/`: `package.json`, `pnpm-lock.yaml`,
`index.html`, `vite.config.ts` (+ generated `.js/.d.ts`), `tsconfig*.json`,
`playwright.config.ts`, `openapi.json`, `README.md`, `src/api/schema.d.ts`,
`src/main.tsx`, `src/App.tsx`, `src/styles.css`, `src/vite-env.d.ts`,
`src/routing.ts`, `src/research/{port,client,storage,destinations}.ts`,
`src/components/{ProductHeader,WorkflowNav,DestinationPanel,JobStatusRegion,ProjectsLanding,ProjectWorkspace}.tsx`,
tests `src/{App.test.tsx,routing.test.ts,architecture.test.ts}`,
`src/test/setup.ts`, `tests/global-setup.ts`,
`tests/browser/research-v2-shell.spec.ts`. Built output committed under
`gridlab-studio/frontend-research-v2-dist/` (mirrors the Classic dist
convention). Backend mount: `gridlab-studio/backend/app.py` (additive
`/research-v2` StaticFiles mount; `/studio` untouched). Docs:
`gridlab-studio/README.md` (frontend generations) and the new app README.

### Commands and results (real toolchain, vendored Node 24.14.0 / pnpm 11.9.0)

- V2 `pnpm run typecheck` — pass.
- V2 `pnpm run test` — 20 passed (routing, architecture-isolation guard, App
  behaviour: header/no-live-control, connection state, empty states,
  disabled/busy create, create→refresh restore, ordered destinations, resume
  step, invalid-transition fail-closed, stale-revision resync, not-found,
  a11y labels/landmarks, offline).
- V2 `pnpm run build` — pass (→ `frontend-research-v2-dist/`).
- V2 `pnpm run test:browser` — 4 passed against the real backend: create → open
  → navigate → refresh → reopen (+ valid/invalid transition); stale-revision
  refusal via a second context with no last-write-wins; narrow (390px) viewport
  keeping the current destination visible; and a probe that both `/research-v2/`
  and `/studio/` are served.
- Backend `pytest gridlab-studio/tests/test_ticket52_research_projects.py -q` —
  pass (the endpoints V2 consumes).
- Classic `pnpm run test` — 96/97 pass. The one failure,
  `GridLabPanel.test.tsx > does not show a divergence note when an active
  reattached job matches the current form`, is a pre-existing timer/polling
  flake: it fails identically on the base with all Ticket 62 changes stashed,
  and no Classic source was modified. Classic build succeeds (the V2 browser
  global-setup builds the Classic dist for the both-surfaces probe).

### Evidence provenance

Backend project persistence, refresh/deep-link restore, stale-revision refusal,
invalid-transition refusal, and the both-surfaces probe are **real-backend**
Playwright results. Unit tests use a **deterministic in-memory fake** mirroring
the Ticket 52 lifecycle/concurrency semantics (labelled as such). The
architecture guard is a real filesystem scan. No shape-only-only claims.

### Screenshots (review evidence)

`~/.copilot/session-state/d0eaad93-0318-480f-a306-2f635cf8101d/files/`:
`v2-desktop-projects.png`, `v2-desktop-workspace.png`, `v2-narrow-projects.png`,
`v2-narrow-workspace.png` (session-local, not committed).

### Warnings / risks

- Pre-existing Classic `GridLabPanel` flake noted above (unrelated).
- V2 is not yet wired into `tools/verify_frontend.py` / `verify_baseline.py`
  (those remain Classic-scoped); V2 has its own independently runnable
  `typecheck/test/build/test:browser`. Wiring V2 into the aggregate gate is a
  small follow-up, not required by this ticket.
- Built dist is committed to match the Classic convention; regenerate with
  `pnpm run build` if source changes.

### Confirmation

Classic `/studio/` still works (probed live) and Research frontend cutover did
not occur.

### Next step

Ticket 53 is ready to be rewritten to implement the first real Data/project
slice inside Research Studio V2. Ticket 54 remains paused. Do not start either
automatically.
