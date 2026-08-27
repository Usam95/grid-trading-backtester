# 55 — Store and reuse identified benchmark results

**What to build:** Let a Research project declare comparable benchmarks and have
the backend reuse an existing immutable benchmark result when every identity
matches, or compute it through the durable execution path when it does not.

**Blocked by:** 54 — Deliver guided regime-aware configuration.

**Status:** ready-for-agent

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

- [ ] The project can select benchmarks without changing its primary
  regime-aware configuration.
- [ ] Exact repeated requests reuse one identified artifact and expose cache-hit
  provenance; one changed material assumption computes a distinct artifact.
- [ ] A missing benchmark runs durably and remains available after refresh.
- [ ] The legacy drift-adaptive result is accurately labelled and cannot be
  mistaken for a regime-aware result or promotion-eligible candidate.
- [ ] Comparability failures identify the mismatched allocation, data, cost,
  execution, or build dimension.
- [ ] Tests prove exact cache reuse, material cache invalidation, durable lifecycle,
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
