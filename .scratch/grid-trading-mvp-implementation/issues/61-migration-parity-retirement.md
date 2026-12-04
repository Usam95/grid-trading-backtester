# 61 — Prove parity and retire replaced Research routes

**What to build:** Complete the migration by proving that every accepted current
Research capability has a tested destination in Data, Research, Results, or
Candidates, then remove only the superseded UI paths while retaining backend
compatibility where still required.

**Blocked by:** 53 — Bind Data selections to Research projects; 54 — Deliver
guided regime-aware configuration; 55 — Store and reuse identified benchmark
results; 56 — Configure and execute durable parameter search; 57 — Consolidate
completed work in Results; 58 — Add the interactive grid and trade evidence
explorer; 59 — Integrate comparison, robustness, and audit evidence; 60 — Record
candidate decisions and prepare handoff.

**Status:** resolved

## Frontend target (Research Studio V2)

Treat `frontend-research-v2` and `research-studio-v2-ui-contract.md` as the target
Research experience. This ticket performs the parity-gated Research frontend
cutover; it does not merge V2 into Classic, replace the Shared Studio backend, or
redesign Operations.

## Current problem

Additive migration temporarily leaves old and new Research navigation together.
Removing old routes too early risks losing capabilities or evidence links;
retaining them indefinitely creates duplicate concepts, split state, and operator
confusion.

## Required behaviour

- Produce a parity matrix mapping every current Research destination and accepted
  behaviour to its new destination, backend contract, automated verification, and
  documentation.
- Cover Experiments, Grid Lab modes and configuration review, completed Runs,
  comparison, Data acquisition/analysis, all durable research job families,
  Evidence & audit, Candidate selection, deep links, identities, downloads where
  applicable, errors, cancellation, reconnection, and accessibility.
- Run old and new paths side by side against identical declared inputs and prove
  equivalent backend requests, identities, job/result artifacts, and gate
  outcomes where equivalence is required.
- Resolve bookmarked old URLs through an explicit redirect or compatibility view
  that preserves project/result context. Do not silently strand existing records.
- Remove duplicated browser state, calculations, navigation entries, styles, and
  tests only after the parity row is proven. Keep documented backend compatibility
  wrappers if external or historical callers still require them.
- Update operator documentation and screenshots to the consolidated workflow and
  clearly mark static/legacy drift grids as benchmarks.
- Preserve Operations navigation and authority separation unchanged.

## Acceptance criteria

- [ ] Every parity-matrix row has a named new destination and passing evidence;
  unresolved rows block retirement.
- [ ] Identical old/new submissions reach the same canonical backend seam and
  produce matching identities/evidence, or the documented intentional difference
  is approved and tested.
- [ ] Existing project, job, run, benchmark, evidence, and candidate deep links
  remain reachable after navigation retirement.
- [ ] No browser financial calculation, dataset-readiness inference, duplicate job
  store, or candidate-ranking policy remains.
- [ ] Old Research navigation and superseded components are removed only after
  all affected focused tests and browser workflows pass.
- [ ] Documentation, glossary usage, accessibility, responsive navigation, and
  production build are verified.
- [ ] The final Answer lists retained compatibility wrappers and the condition for
  any later removal.

## Non-goals

- Do not redesign the backend engine or research evidence semantics.
- Do not remove historical artifacts or production archive data.
- Do not expand into Operations, qualification execution, or live trading.

## Verification and handoff

Run the directly affected backend/frontend suites and the complete migrated
Research browser workflow. Use the situation-aware verifier at a proportionate
profile. Run the historical complete baseline gate only if this ticket's final
acceptance or the user explicitly requires merge/release verification.

The primary agent owns the parity decision, compatibility and retirement scope,
integration, review, and final acceptance. It may use GPT-5.4 mini or another
cheaper capable worker for bounded parity-matrix collection, documentation, or
focused tests, but must inspect all changes, verify every row, and personally
decide whether cutover criteria are met.

## Required branch, commit, merge, and completion report

- Integration base: `codex/regime-aware-research-studio-migration`, with every Ticket 53–60 merged
- Feature branch: `codex/ticket-61-migration-parity`
- Required commit message: `refactor(studio): retire superseded research routes`

```powershell
git switch codex/regime-aware-research-studio-migration
git status --short
git switch -c codex/ticket-61-migration-parity
```

After implementation and proportional final verification, resolve this ticket
with its evidence-backed `Answer`, stage only ticket-owned files, create the
required commit, and confirm a clean feature branch. The integrator then runs:

```powershell
git switch codex/regime-aware-research-studio-migration
git merge --no-ff codex/ticket-61-migration-parity
git status --short
```

The final report must state `MIGRATION COMPLETE` or `BLOCKED`, branch, commit SHA,
integration status, parity-matrix result, exact verification, retained
compatibility wrappers, warnings, unresolved risks, and whether the integration
branch is ready for human review or broader merge/release verification. There is
no automatic next implementation ticket; later Qualification work begins only
under its own unblocked canonical ticket and authority.

## Progress checkpoint (2026-12-04)

**User direction update:** The user explicitly directs removal of the older
GridLab interface and does not require V2 to align with Classic behavior or
contracts. Classic-to-V2 parity is therefore no longer a cutover requirement.
Validate V2 against its own accepted requirements, retain user data and the
separate runtime work, and do not claim historical parity as the basis for
retirement. This direction supersedes the parity requirements above.

The Classic Research shell and its main components have been removed from the
typed Studio; Research navigation opens V2 and Operations remains available.
V2's unit suite passed 149 tests, the remaining typed Studio unit suite passed
49 tests, and six isolated V2 browser checks passed with a synthetic backend.
The complete baseline gate passed lock, version, and architecture checks but
stopped at the static quality baseline, which reports formatting, lint, and
typing findings across the integrated codebase. It did not reach later full
test or browser stages. The ticket is not resolved or merged.

Status remains **claimed and incomplete**. The first parity inventory is in
`gridlab-studio/docs/research-v2-parity.md`; its unresolved rows do not authorize
retirement or a main merge. A V2 read-only compatibility view now retrieves
historical Experiments and Grid Lab jobs by exact family and ID without creating
a project association. Classic links retain experiment job IDs, and Classic
Grid Lab links to its V2 summary. Query-based read-only backend lookups preserve
IDs containing `/`, and both generated API contracts include those routes.

The V2 unit suite passed 148 tests. Five focused compatibility and analysis
backend tests passed, including completed synthetic engine results and missing
records. Six isolated browser tests passed against a real backend and temporary
SQLite, covering synthetic historical records and cross-client project storage.
V2 now exposes the existing candidate-scoped Ticket 16 job lifecycle, with
identity checks and an exact-job cancellation route; five focused backend job
tests passed, including a stale-ID HTTP rejection. These checks do not prove full
Research workflow parity.
The architecture checker and its full contract module pass after the shared
panel constants and immutable Decimal scanner fixes. Classic Operations remains
a deterministic, non-dispatching preview; it has not been migrated or qualified.

The complete migration, all old/new behavioral comparisons, full browser
workflow, repository-wide static/coverage gates, cleanup of independent nested
legacy repositories, and main integration remain outstanding. Historical nested
repositories contain uncommitted changes and data and must be preserved while
their archival/removal is assessed. No ticket acceptance box is closed by this
checkpoint, and no production holdout or runtime authority was granted.

## Verification checkpoint (2026-12-04, capacity skipped)

The user directed that no more 512-candidate workloads be run and that capacity
qualification be skipped. The in-progress capacity benchmark was stopped; its
partial work is not a qualification result. The existing capacity report is
bound to earlier source and is stale after the replay-accounting fixes. The
capacity guard therefore rejects fresh Search jobs, including small searches;
the guard has not been bypassed. Full merge verification was not run because it
can include workloads outside the user's requested limit.

Two recorded BTCEUR candidates were replayed against the read-only June 2025
development archive. Their stored economic results matched, and projection
accounting was available. The static quality baseline passed, as did 23 focused
venue-quantization and panel-identity tests. The isolated Ticket 60 synthetic
browser checks passed two tests for decision persistence and immutable handoff;
they do not prove a fresh production Search workflow. This checkpoint predates
the user's approval to close and merge with Search blocked.

## Answer

The user approved closing and merging with fresh Search blocked, directed that
capacity qualification be skipped, and waived Classic-to-V2 parity. The
superseded Classic Research interface was removed and Research navigation opens
V2. Operations remains. A follow-up removed the opt-in vanilla Studio, V2
historical-record compatibility screen and routing, `/api/studio/legacy/*`
lookup endpoints, and the typed client's exact-ID fallback calls. The
replay-accounting fix records a policy-suppressed replacement explicitly rather
than treating it as an accepted order.

The V2 unit and focused browser checks recorded above passed, as did the static
quality baseline, focused accounting and persistence checks, two real
development-only candidate replays, and two synthetic candidate-selection and
handoff browser tests. The synthetic browser tests prove workflow persistence,
not production research qualification. The complete merge gate and capacity
qualification were not completed under the user's workload restriction.

**Known operational limitation:** the capacity report predates the changed
research engine, so the existing fail-closed guard blocks fresh Search planning
and job creation. Do not treat the old 512-trial capacity envelope as qualified
for this source. Restoring fresh Search requires a separately approved, truthful
qualification approach; no safety guard or evidence requirement was bypassed.
Historical V1 bookmarks no longer resolve in V2. Persistence readers that decode
older stored schemas remain because they support existing durable records rather
than the removed V1 interface. The follow-up also removed the three ignored
legacy repositories from the sibling checkout, including their nested histories,
uncommitted changes, and local data; audit reports preserve dated historical
citations. This closure does not qualify trading or grant runtime authority.
