# 52 — Establish the Research project spine

**What to build:** Give the operator one durable Research project that can be
created, listed, opened, and resumed through a consolidated Research shell. The
project is the stable container connecting a future dataset selection,
regime-aware configuration, benchmark policy, search work, results, and candidate
decision without moving financial or admissibility authority into the browser.

**Blocked by:** None — can start immediately.

**Status:** ready-for-agent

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

- [ ] A backend-connected operator flow creates, lists, opens, renames, and
  resumes a Research project after browser refresh.
- [ ] The response exposes stable project identity, revision, lifecycle state,
  timestamps, and typed optional references for data, configuration, benchmark,
  search, results, and candidate records.
- [ ] Stale concurrent updates are rejected rather than last-write-wins.
- [ ] Reloading or opening a copied URL restores the same backend project rather
  than constructing a new browser-only draft.
- [ ] The consolidated navigation is keyboard accessible, responsive, and keeps
  Research and Operations authority visibly distinct.
- [ ] Current routes remain reachable and no existing research calculation or
  durable job is reimplemented.
- [ ] Contract, service, frontend component, refresh/resume, invalid-transition,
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
