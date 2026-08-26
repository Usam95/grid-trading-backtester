# 52 — Establish the Research project spine

**What to build:** Give the operator one durable Research project that can be
created, listed, opened, and resumed through a consolidated Research shell. The
project is the stable container connecting a future dataset selection,
regime-aware configuration, benchmark policy, search work, results, and candidate
decision without moving financial or admissibility authority into the browser.

**Blocked by:** None — can start immediately.

**Status:** resolved

## Current problem

Research is currently presented as separate destinations for Experiments, Grid
Lab, Runs, Compare, Data, Research jobs, Evidence & audit, and Candidate
selection. State is passed between some views in browser memory, and the job
families have different entry points. The new workflow needs a shared identity
before those views can be consolidated safely.

## Required behaviour

- Add an additive Research shell with four primary destinations: Data, Research,
  Results, and Candidates. Operations navigation and authority context remain
  visibly separate.
- An operator can create a named Research project, open an existing project, see
  its lifecycle state, and resume at the last meaningful step.
- The backend owns the canonical project record and returns its identity,
  version/revision, timestamps, lifecycle state, and links to any associated
  immutable identities. Browser storage may remember the last opened project but
  is not authoritative.
- Use lifecycle states that distinguish at least draft, ready, running,
  completed, candidate selected, and handed off. Invalid transitions fail closed
  with actionable backend reasons.
- Project mutation uses explicit typed requests and concurrency protection so two
  stale browser views cannot silently overwrite newer project state.
- The project is an orchestration record, not a substitute for immutable jobs,
  runs, evidence artifacts, candidate records, or their identities.
- Existing Research routes continue to work during migration and can link to the
  corresponding project destination when an association exists.

## Acceptance criteria

- [x] A backend-connected operator flow creates, lists, opens, renames, and
  resumes a Research project after browser refresh.
- [x] The response exposes stable project identity, revision, lifecycle state,
  timestamps, and typed optional references for data, configuration, benchmark,
  search, results, and candidate records.
- [x] Stale concurrent updates are rejected rather than last-write-wins.
- [x] Reloading or opening a copied URL restores the same backend project rather
  than constructing a new browser-only draft.
- [x] The consolidated navigation is keyboard accessible, responsive, and keeps
  Research and Operations authority visibly distinct.
- [x] Current routes remain reachable and no existing research calculation or
  durable job is reimplemented.
- [x] Contract, service, frontend component, refresh/resume, invalid-transition,
  and browser-navigation tests cover the vertical slice.

## Non-goals

- Do not migrate Data, strategy configuration, search, results, or candidate
  content in this ticket.
- Do not create a second durable research-job store.
- Do not add Paper, Testnet, or live activation controls.

## Verification and handoff

Run focused backend contract/service tests, affected frontend unit tests, and one
browser workflow proving create -> refresh -> reopen. Record the chosen persistence
boundary and concurrency rule in the ticket Answer.

## Required branch, commit, merge, and next ticket

- Integration base: `codex/regime-aware-research-studio-migration`
- Feature branch: `codex/ticket-52-research-project-spine`
- Required commit message: `feat(studio): establish research project spine`

Start only from a clean integration branch:

```powershell
git switch codex/regime-aware-research-studio-migration
git status --short
git switch -c codex/ticket-52-research-project-spine
```

After implementation and focused verification, update this ticket to resolved,
append its evidence-backed `Answer`, stage only ticket-owned files, create the
required commit, and confirm the feature branch is clean. The integrator then
runs:

```powershell
git switch codex/regime-aware-research-studio-migration
git merge --no-ff codex/ticket-52-research-project-spine
git status --short
```

The final implementation report must state `COMPLETE` or `BLOCKED`, the feature
branch and commit SHA, whether integration succeeded, exact verification results,
known warnings, and remaining risks. If complete and merged, Tickets 53 and 54
are the next frontier and may start in parallel on separate worktrees.

## Answer

`COMPLETE`. The Research project spine is implemented as an additive backend
record plus an additive Research shell, with no existing route, calculation, or
durable job reimplemented.

### Persistence boundary (recorded per verification instruction)

The canonical project record is owned by the backend and persisted in the
existing `SqliteStudioRunStore` (`gridlab-studio/.studio/studio.sqlite3`) in a new
`studio_research_projects` table — no second durable store was created. The
browser only caches the last opened project id in `localStorage`
(`gridlab.studio.lastResearchProject`); that cache is a convenience and is never
authoritative. On refresh or a copied URL (`#/research/projects/<id>`), the shell
re-fetches the project from the backend rather than reconstructing a draft.

### Concurrency rule (recorded per verification instruction)

Mutation uses explicit typed requests (`ResearchProjectUpdateRequest`) carrying an
optimistic `expected_revision` token. The `PATCH` route compares it against the
stored revision under a process-level `_PROJECT_MUTATION_LOCK` (read-modify-write
serialized) and rejects a mismatch with HTTP 409 (`stale project revision`)
instead of last-write-wins. Every accepted mutation increments `revision` and
stamps `updated_at`. Invalid lifecycle transitions fail closed with HTTP 400 and
an actionable reason; neither rejection mutates the stored record.

Lifecycle states: `draft → ready → running → completed → candidate_selected →
handed_off`, with limited explicit rework edges (see
`backend/research_projects.ALLOWED_TRANSITIONS`). A project is an orchestration
record only: it holds typed optional references (`data`, `configuration`,
`benchmark`, `search`, `results`, `candidate`) to immutable identities and never
embeds or replaces jobs, runs, evidence, or candidate records. No Paper/Testnet/
live authority is introduced.

### Files changed

- `gridlab-studio/backend/schemas.py` — `ResearchProject`, `ResearchProjectReferences`,
  `ResearchProjectCreateRequest`, `ResearchProjectUpdateRequest`, lifecycle/step literals.
- `gridlab-studio/backend/research_projects.py` (new) — transition map, `new_project`,
  `apply_update`, `StaleProjectRevisionError`.
- `gridlab-studio/backend/studio_runs.py` — `studio_research_projects` table +
  `save_project`/`get_project`/`list_projects`.
- `gridlab-studio/backend/app.py` — `POST/GET/GET{id}/PATCH{id}` routes,
  `_PROJECT_MUTATION_LOCK`, 404/409/400 handling.
- `gridlab-studio/frontend-typed/src/research/ProjectShell.tsx` (new) — additive shell
  with the Data/Research/Results/Candidates destinations, create/list/open/rename,
  lifecycle control, and resume.
- `gridlab-studio/frontend-typed/src/App.tsx` — `projects` route parsing (id/step),
  `Projects` nav link, shell wiring; Research/Operations authority kept distinct.
- `gridlab-studio/frontend-typed/src/research/{port.ts,api.ts}` — typed project methods.
- `gridlab-studio/frontend-typed/src/styles.css` — project shell styles.
- Generated contract refreshed: `frontend-typed/openapi.json`,
  `frontend-typed/src/api/schema.d.ts`, and committed `frontend-typed-dist/` per repo convention.
- Tests: `gridlab-studio/tests/test_ticket52_research_projects.py`,
  `frontend-typed/src/ProjectShell.test.tsx`,
  `frontend-typed/tests/browser/ticket-52-research-projects.spec.ts`.

### Verification results

- Backend: `pytest gridlab-studio/tests/test_ticket52_research_projects.py -q` → 8 passed
  (create/list/open, 404, rename + partial-reference merge, stale-409, full valid
  lifecycle progression, invalid-transition fail-closed, durable reopen, empty-update 422).
- Frontend unit: `vitest run src/ProjectShell.test.tsx` → 4 passed (additive nav with
  distinct authority groups, create → refresh → reopen restores the backend project,
  resume at recorded step, invalid transition fails closed with backend reason).
- Frontend typecheck: `pnpm run typecheck` → clean. Build: `pnpm run build` → clean.
- Browser: `playwright test ticket-52-research-projects` → 1 passed (create → refresh
  → reopen from list, valid transition accepted, invalid transition fails closed).

### Known warnings / risks

- Pre-existing, unrelated flake: `src/GridLabPanel.test.tsx` "Durable job status" fails
  identically on the clean integration branch (verified by stash), independent of Ticket 52.
- Backend emits the pre-existing `schema` field-shadow `UserWarning`s from other models.
- The four destinations currently link to the existing legacy routes; migrating their
  content is deliberately out of scope (Tickets 53–60).

Next frontier: Tickets 53 and 54 may proceed in parallel.
