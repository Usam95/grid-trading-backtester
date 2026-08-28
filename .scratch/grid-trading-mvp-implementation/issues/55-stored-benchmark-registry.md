# 55 — Store and reuse identified benchmark results

**What to build:** Let a Research project declare comparable benchmarks and have
the backend reuse an existing immutable benchmark result when every identity
matches, or compute it through the durable execution path when it does not.

**Blocked by:** 54 — Deliver guided regime-aware configuration.

**Status:** resolved

## Frontend target (Research Studio V2)

Implement Benchmarks as the second guided stage inside the Research destination
in `frontend-research-v2`. Follow `research-studio-v2-ui-contract.md`; preserve
the shared shell and keep benchmarks visibly subordinate to the editable
regime-aware strategy. Do not add this workflow to Classic or make fixed/legacy
grids selectable primary strategies.

## Current problem

Benchmarks are necessary for interpretation but should not dominate the new
regime-aware workflow. The previously audited drift-adaptive experiment also
needs a durable, accurately labelled place that records what data and parameters
produced its result, rather than surviving as prose or being confused with the
new regime-aware family.

## Required behaviour

- Provide benchmark choices for at least buy-and-hold, fixed grid, and legacy
  price-drift grid where the existing engine supports them. Label their purpose
  and limitations explicitly.
- Store benchmark artifacts with dataset and range identities, benchmark
  configuration identity, common grid allocation, starting base/quote holdings,
  costs, fill/execution assumptions, venue rules, engine/build/schema identity,
  seed where relevant, timestamps, status, metrics, and provenance.
- Cache lookup is exact and backend-owned. Any material identity difference is a
  cache miss. A cached result is never relabelled for a different project input.
- Cache miss execution uses the existing durable job/store boundary with
  progress, cancellation, restart safety, and reattachment.
- Preserve the audited legacy drift result as an additional benchmark artifact
  if its source inputs can be proven. Record its rolling Donchian-style range,
  drift-triggered teardown/rebuild semantics, transition count, return, data
  identity/coverage, costs, and all known limitations. If inputs cannot be
  proven, store it as historical/unverified evidence and keep it ineligible for
  quantitative comparison gates.
- Benchmark comparison uses the same declared allocation and comparable costs;
  incompatible results show the exact incompatibility instead of being ranked.

## Acceptance criteria

- [x] The project can select benchmarks without changing its primary
  regime-aware configuration.
- [x] Exact repeated requests reuse one identified artifact and expose cache-hit
  provenance; one changed material assumption computes a distinct artifact.
- [x] A missing benchmark runs durably and remains available after refresh.
- [x] The legacy drift-adaptive result is accurately labelled and cannot be
  mistaken for a regime-aware result or promotion-eligible candidate.
- [x] Comparability failures identify the mismatched allocation, data, cost,
  execution, or build dimension.
- [x] Tests prove exact cache reuse, material cache invalidation, durable lifecycle,
  historical/unverified treatment, and common-allocation comparison.

## Non-goals

- Do not make static or legacy drift grids searchable primary strategies.
- Do not recompute financial metrics in the browser.
- Do not weaken current allocation, accounting, or evidence gates to make old
  artifacts comparable.

## Verification and handoff

Run focused benchmark identity/cache tests, durable job tests, route tests, and
the affected benchmark-selection UI tests. Record the exact evidence available
for the audited drift artifact and distinguish computed, imported, and
unverified fields in the Answer.

The primary agent owns benchmark comparability, allocation/accounting semantics,
artifact identity, durable execution, integration, review, and final acceptance.
It may use GPT-5.4 mini or another cheaper capable worker for bounded UI or test
tasks, but must review all delegated changes and personally verify the complete
acceptance criteria.

## Required branch, commit, merge, and next ticket

- Integration base: `codex/regime-aware-research-studio-migration`, with Ticket 54 merged
- Feature branch: `codex/ticket-55-benchmark-registry`
- Required commit message: `feat(research): store identified benchmark results`

```powershell
git switch codex/regime-aware-research-studio-migration
git status --short
git switch -c codex/ticket-55-benchmark-registry
```

After implementation and focused verification, resolve this ticket with its
evidence-backed `Answer`, stage only ticket-owned files, create the required
commit, and confirm a clean feature branch. The integrator then runs:

```powershell
git switch codex/regime-aware-research-studio-migration
git merge --no-ff codex/ticket-55-benchmark-registry
git status --short
```

Report `COMPLETE` or `BLOCKED`, branch, commit SHA, integration status, tests,
warnings, and risks. If complete and merged, Ticket 56 is the next ticket.

## Answer

Implemented a backend-owned benchmark registry and the subordinate Benchmarks
stage in Research Studio V2. Projects can choose buy-and-hold, fixed-grid, and
legacy price-drift diagnostics without changing the bound regime-aware primary
configuration. The public request contains only benchmark choices; data,
range, allocation, starting holdings, costs, execution/fill assumptions, venue,
engine/build/schema, seed, and project bindings are resolved by the backend and
sealed into immutable identities. Unknown browser-supplied identity or cost
fields are rejected.

All three computed benchmarks share an explicit past-only calibration boundary
and evaluation-window identity. Fixed-grid bounds use only calibration candles;
buy-and-hold and newly computed legacy drift begin at the same later evaluation
window. Exact cache hits reuse the existing artifact and identify its source;
material changes create a distinct cache key. Missing artifacts use the existing
SQLite Studio store and durable queued/running/resumable/cancelling/failed/
completed/cancelled lifecycle, including startup resume and browser reattachment.
Invalid inputs fail terminally, transient failures remain resumable, running
cancellation stays observable until the worker acknowledges it, and a missing
declared allocation fails closed. Comparability is
backend-owned and reports exact dataset, range/evaluation, allocation, starting
holdings, cost, execution, venue, engine, build, or schema mismatches.

The audited XRPEUR drift run is retained in the durable registry as
historical/unverified audit evidence: 1-minute XRPEUR candles from 2022-01-01
through 2023-02-28 (610,560 candles), rolling/Donchian-style range, 100-bar
lookback, 0.25 drift-triggered teardown/rebuild, 12 arithmetic levels, 2,297
transitions, -71.75% return, 2,825.21 final equity, -72.32% maximum drawdown,
67,198 trades, and 5,386.60 EUR fees. Its exact dataset/range, fee-rate,
venue-rule, and engine/build identities cannot be proven from the surviving
audit, so it remains ineligible for quantitative comparison and candidate
promotion and is explicitly not described as regime-aware. It is not injected
into active project benchmark catalogues; a project page contains only the
artifacts selected for that project's own bound dataset and revision. Explicit
audit/history tooling may retrieve the retained record when needed.

### Post-resolution cleanup (Ticket 55A)

Ticket 55A hardened the boundary that this ticket established. Active catalogue
responses no longer expose the global historical import, benchmark workers seal
the actual allocation/holdings/bootstrap/cost inputs used by execution, and
comparison stays unavailable until every selected artifact is present, complete,
eligible, and identity-compatible. Data/configuration references and benchmark
job routes are project-scoped at the backend boundary.

Evidence: focused backend identity/cache/route/durable/canonical-engine tests
`11 passed`; Ruff passed; Research V2 typecheck passed; Vitest `42 passed`;
production build passed; the repository fast frontend verifier passed; and the
mocked Ticket 55 Playwright workflow passed, including 390 px no-overflow. The
canonical-engine test uses a deliberately reduced synthetic candle set; no
multi-year production benchmark was executed. Known pre-existing warnings are
the two Pydantic `schema` shadow warnings, FastAPI `on_event` deprecation, the
short synthetic annualization overflow warning, and the local PowerShell profile's
missing Anaconda command. A broader Tickets 52–55 regression check passed 45 of
46 tests; its one failure is a pre-existing Ticket 52 test that still expects
direct project-reference mutation even though the integration base already
rejects that operation in favour of Ticket 53's verified binding endpoint.
