# 83 — Preserve search failures and project admissibility consistently

**Type:** correctness / operator-studio / research
**Priority:** P1
**Status:** resolved
**Blocked by:** 80 — Close staged-search evidence integrity gaps; 81 — Qualify capacity and Studio operational readiness. Both are resolved on `codex/regime-aware-research-studio-migration`.
**Blocks:** 59 — Integrate comparison, robustness, and audit evidence.

## Why this ticket exists

Two seams disagree with the fail-closed search contract. In the merged migration
branch, the serial staged executor raises an executed-configuration identity
mismatch at `research_search_service.py:904-910`, then re-raises it at lines
954–955 before sealing the claimed trial as failed. The trial can remain
`RUNNING` while the job aborts, losing the durable failure boundary required
by Ticket 66. Separately, `_candidate_summary` in `research_results.py:307-315`
labels a finalist `ELIGIBLE` from `finalist`, `hard_gate_state == PASSED`, and
a reachable result alone. It does not require the canonical `ranking_eligible`
decision or all provenance, gate, and execution conditions enforced by
`research_search._hard_gate_passes`.

## Current behavior

The process-parallel path preserves identity mismatch as a failed trial, while
the serial path exits before sealing. Ranking itself is fail-closed after Ticket
80, but the Results projection reconstructs a weaker eligibility decision and
can present contradictory authority for corrupted, stale, or inconsistent
persisted state.

## Required behavior

Use one backend-owned admissibility decision from execution sealing through
ranking and Results projection. Every attempted identity mismatch must be sealed
durably with expected and actual identities before the job becomes failed or
resumable. Results must never strengthen a trial's ranking or gate state;
malformed or contradictory persisted evidence must be unavailable/ineligible
with an exact reason.

## Scope

- Serial and process-parallel search failure sealing.
- Search trial lifecycle/finalization and restart behavior.
- Candidate summary/selected-result eligibility projection.
- Focused corruption, contradiction, and restart regression tests.

## Non-goals

- Do not relax any hard gate, provenance requirement, or artifact check.
- Do not change ranking order or economic calculations.
- Do not make the browser an eligibility authority or repair persisted evidence
  client-side.

## Acceptance criteria

- [x] A serial executed-identity mismatch seals exactly one failed attempted trial
      with expected/actual identities and a stable error before job finalization.
- [x] Restart cannot execute that failed attempt twice or leave it indefinitely
      `RUNNING`; cancellation that wins the race remains terminal.
- [x] Serial and process-parallel mismatch cases produce equivalent durable
      lifecycle and admissibility outcomes.
- [x] A finalist with `ranking_eligible = false`, uncomputed/unverified evidence,
      malformed gates, stale artifact identity, or non-executed/non-verified-reused
      state cannot be projected as `ELIGIBLE`.
- [x] A genuinely executed or verified-reused finalist with complete passing
      evidence remains eligible and links to the exact immutable artifact.
- [x] Route and V2 component tests prove Results renders the backend refusal
      reason and never recomputes eligibility.

## Verification plan

Run focused Ticket 66/80 search-service and Results tests with injected serial
and parallel identity mismatches, one restart, and a small table of contradictory
trial records. No production archive, broad panel run, capacity benchmark, or
historical matrix is required.

## Risks and dependencies

Legacy rows may contain contradictions that were previously displayed as
eligible. Preserve those bytes, surface them as legacy/ineligible or unavailable,
and avoid in-place evidence rewriting. Ticket 59 must consume the corrected
projection before composing its gate matrix.

## Answer

Implemented on the isolated feature branch `codex/ticket-83-search-admissibility`,
starting at integration commit `ac1f26d511e0f2a1d1f45787deae36221c4ff008`, which
contains merged Tickets 80 and 81.

- Serial staged executed-identity mismatch now seals the claimed trial before
  raising the job-level failure. The durable trial is `status=FAILED`,
  `execution_state=failed`, retains the actual
  `engine_configuration_identity`, and records the stable error
  `executed configuration identity mismatch: expected <planned>; got <actual>`.
  Exactly one serial attempt is counted; later pending trials remain pending and
  the job finalizes `FAILED` with `winner_eligible=false`.
- Process-parallel identity mismatch uses the same expected/actual error and
  retains the worker's compact evidence summary. Any other coordinator-admitted
  `RUNNING` leases are sealed as failed with an explicit pool-abort reason, so a
  failed job cannot leave restart-unsafe running rows. A terminal failed job is
  not claimable on restart; cancellation winning the sealing race remains
  terminal and preserves the trial checkpoint.
- `evaluate_search_trial_admissibility` is the backend-owned fail-closed
  decision used by ranking, staged refresh/finalization, artifact reuse, Results
  candidate summaries, selected-result projections, and selected-result cache
  validation. It requires completed execution or verified reuse, computed
  provenance with no unverified sections, explicit passing hard-gate evidence,
  and identity-valid reachable artifacts where applicable.
- Results projects `ranking_eligible=false`, missing/uncomputed or unverified
  provenance, malformed or failed gates, stale artifact bindings/envelopes, and
  non-executed states as `INELIGIBLE` or stale/unavailable with the backend
  reason. It never upgrades persisted evidence. A complete executed or verified
  reused finalist with passing evidence remains `ELIGIBLE` and retains its exact
  artifact-scoped result link.
- `ResearchSelectedResult` now carries the backend eligibility state, refusal
  reason, and projected ranking flag. Research V2 renders those values verbatim
  for both the candidate card and selected result; it performs no eligibility
  calculation.

Focused verification:

- Ticket 83 regressions: 11 passed, covering serial and process-parallel
  mismatch sealing, restart behavior, contradiction cases, stale artifact
  identity, executed/reused positive cases, and the Results HTTP route.
- Ticket 80 integrity tests and Ticket 57 Results route/projection tests: passed.
- Affected Research V2 `ResultsWorkspace.test.tsx`: 10 passed; Research V2
  TypeScript typecheck: passed.
- Ruff on all changed Python files and `git diff --check`: passed.
- Both checked-in OpenAPI documents and both generated TypeScript contract files
  were regenerated from the isolated backend schema.

Warnings: the PowerShell profile reports a missing Anaconda executable; focused
tests emit existing Pydantic field-shadowing and FastAPI/httpx deprecation
warnings. Ticket 66 has one pre-existing malformed legacy-cache fixture that
fails during its existing fail-closed artifact migration (`economic`-only result
has no schema identity); it was not weakened or rewritten by this ticket. No
production panel work, capacity benchmark, or historical matrix was run.

Changed files:

- `.scratch/grid-trading-mvp-implementation/map.md`
- `gridlab-studio/backend/research_admissibility.py`
- `gridlab-studio/backend/research_results.py`
- `gridlab-studio/backend/research_search.py`
- `gridlab-studio/backend/research_search_service.py`
- `gridlab-studio/backend/schemas.py`
- `gridlab-studio/backend/studio_runs.py`
- `gridlab-studio/frontend-research-v2/openapi.json`
- `gridlab-studio/frontend-research-v2/src/api/schema.d.ts`
- `gridlab-studio/frontend-research-v2/src/components/ResultsWorkspace.test.tsx`
- `gridlab-studio/frontend-research-v2/src/components/ResultsWorkspace.tsx`
- `gridlab-studio/frontend-typed/openapi.json`
- `gridlab-studio/frontend-typed/src/api/schema.d.ts`
- `gridlab-studio/tests/test_ticket83_search_admissibility.py`
- `.scratch/grid-trading-mvp-implementation/issues/83-preserve-search-failures-and-project-admissibility-consistently.md`

Feature commit SHA: `e482180b1e3cc27a9f50d0d79ad8c32c878be3d1`
(`git commit --amend --no-edit` will update only this Answer metadata; the
final amended SHA is reported in the completion handoff).
Integration state: not merged; ready for integration after the final commit.
