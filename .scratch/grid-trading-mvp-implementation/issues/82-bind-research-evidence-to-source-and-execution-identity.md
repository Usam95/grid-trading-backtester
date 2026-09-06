# 82 — Bind reusable research evidence to source and execution identity

**Type:** correctness / research
**Priority:** P1
**Status:** resolved
**Blocked by:** 75 — Reuse preprocessing and exact trial results; 77 — Add a parity-proven compiled GridLab kernel; 80 — Close staged-search evidence integrity gaps; 81 — Qualify capacity and Studio operational readiness. All are resolved on `codex/regime-aware-research-studio-migration`.
**Blocks:** 59 — Integrate comparison, robustness, and audit evidence.

## Why this ticket exists

Reusable research evidence is not bound to the exact source and execution
implementation that produced it. In `gridlab-studio/backend/research_search.py:63-64`,
`SEARCH_ENGINE_IDENTITY` and `SEARCH_BUILD_IDENTITY` contain only package version
strings. Both packages still report `1.0.0` while the canonical engine, compiled
kernel, orchestration, and artifact validation have changed across many commits.
The key built by `trial_cache_key_for` at lines 87–105 therefore cannot invalidate
reuse for a source change that does not bump that version. It also omits Ticket
77's selected compiled/reference `ExecutionProvenance.identity`, even though
those execution paths have distinct provenance.

## Current behavior

`trial_cache_identity` receives dataset, range, benchmark, configuration,
effective engine configuration, package-version engine/build strings, and the
evidence schema. The durable store can exactly reuse an artifact when all those
fields match. A changed source revision or a change between reference and
compiled execution can still produce the same reuse key. Ticket 81 proved real
cache hits and configured engine/build misses, but it did not prove automatic
invalidation from the actual admitted source/dependency/execution identity.

## Required behavior

Bind every planned family, trial cache key, executed artifact, and reuse
decision to a deterministic build identity derived from the admitted source
revision, dependency lock, evidence schema, and selected execution implementation/feature
matrix. Dirty or otherwise unreconstructible source must be recorded explicitly
and must not produce portable reusable evidence. Reuse must fail closed before
ranking when any identity differs.

## Scope

- Research search planning and cache identity construction.
- GridLab execution provenance admission and artifact manifests.
- Benchmark/search identity parity where they share reusable canonical results.
- Focused identity matrices and restart-safe durable reuse tests.

## Non-goals

- Do not change grid economics, compiled/reference parity tolerances, ranking,
  holdout policy, or candidate gates.
- Do not require a package version bump for every development commit.
- Do not treat workstation timing or cache counters as economic identity.

## Acceptance criteria

- [x] Two unchanged executions on the same admitted source, lock, schema, and
  execution implementation reuse one immutable result after store restart.
- [x] Changing only source revision, dependency lock, evidence schema, or
  compiled/reference implementation produces a cache miss and distinct
  provenance.
- [x] A reused artifact's manifest identity is checked against the requesting
  family before it can be ranked or displayed as admissible.
- [x] Dirty/unavailable source identity is explicit and cannot be published as
  portable capacity or candidate evidence.
- [x] Backend status and Results expose the admitted build/execution identity
  without deriving it in the browser.
- [x] Focused tests vary one identity dimension at a time and prove cached and
  uncached economic fingerprints remain equal only where parity is expected.

## Verification plan

Run the focused Ticket 75/77/80/81 cache, kernel-provenance, artifact-integrity,
and identity tests plus one small real-store restart/reuse matrix. Use at most a
handful of trials. Do not run the historical Ticket 69–81 matrix or a 10,000-trial
canonical replay.

## Risks and dependencies

Changing identity format intentionally invalidates prior weak cache keys. Preserve
the old immutable artifacts for audit; do not rewrite or delete them. Results and
capacity reports must label old evidence as legacy/unqualified when the stronger
identity cannot be reconstructed.

## Answer

Implemented on isolated branch `codex/ticket-82-research-evidence-identity`,
created from `codex/regime-aware-research-studio-migration` at the Ticket 81
tip (`ac1f26d...`). The branch was not merged.

Changed files:

- Backend identity and execution binding: `gridlab-studio/backend/research_identity.py`,
  `research_cache.py`, `gridlab_runs.py`, `research_search.py`,
  `research_search_parallel.py`, `research_search_service.py`,
  `research_artifacts.py`, `research_results.py`, `studio_runs.py`, and
  `schemas.py`.
- Focused regression coverage: `gridlab-studio/tests/test_ticket82_research_identity.py`.
- Regenerated contracts: both Studio `openapi.json` files and both generated
  `src/api/schema.d.ts` files.
- This issue file was updated with the resolved status and evidence.

Identity matrix:

| Dimension | Binding and invalidation behavior |
|---|---|
| Source | Git revision, source-tree identity, and clean/dirty/unavailable status are part of the exact build provenance. Dirty or unavailable source is explicit and nonportable. |
| Dependencies | `uv.lock` and the typed/research frontend lockfiles are hashed into the build identity; a lock-only change produces a distinct family/cache identity. |
| Evidence schema | `gridlab-run-evidence/v3` is bound into the provenance and cache namespace; schema changes cannot reuse the prior exact identity. |
| Execution | The selected compiled/reference `ExecutionProvenance.identity`, implementation, kernel, and feature matrix are bound to planning, cache keys, manifests, and result admissibility. |

The exact trial cache namespace is `research-exact-trial/v2`; family identity
includes the full build provenance. Runtime revalidation checks source, locks,
schema, and actual execution identity before artifact publication. Legacy weak
artifacts remain immutable and are projected as legacy/unqualified rather than
rewritten or treated as portable evidence.

Verification:

- `C:\Users\W4TV5V8\PROJECTS\Codex\backtester\.venv\Scripts\python.exe -m pytest gridlab-studio/tests/test_ticket82_research_identity.py gridlab-studio/tests/test_ticket66_search_domain_identity.py gridlab-studio/tests/test_ticket73_trial_artifacts.py gridlab-studio/tests/test_ticket75_research_reuse.py gridlab-studio/tests/test_ticket76_parallel_search.py gridlab-studio/tests/test_ticket80_research_integrity.py gridlab-studio/tests/test_ticket81_capacity_studio_readiness.py gridlab/tests/test_ticket77_compiled_kernel.py -q` — 83 passed.
- `C:\Users\W4TV5V8\PROJECTS\Codex\backtester\.venv\Scripts\python.exe -m pytest gridlab-studio/tests/test_ticket82_research_identity.py gridlab-studio/tests/test_ticket66_search_domain_identity.py gridlab-studio/tests/test_ticket80_research_integrity.py gridlab-studio/tests/test_ticket81_capacity_studio_readiness.py -q` — 47 passed after the final planner-capacity portability guard.
- `ruff format --check` and `ruff check` passed for all changed Python files.
- Typed frontend and research-v2 frontend typechecks passed after OpenAPI
  regeneration.

Warnings: the focused runs retain existing Pydantic `schema` field warnings,
FastAPI/Starlette deprecation warnings, and NumPy timezone representation
warnings. A dirty working tree during development correctly produced
nonportable provenance. No historical Ticket 69–81 matrix or 10,000-trial
canonical replay was run.

Remaining risks: Ticket 17/46 production-panel resolution remains unresolved
as documented in `AGENTS.md`; this ticket preserves that fail-closed posture.
Compatibility/test executors without portable qualification remain available
for legacy lifecycle tests but cannot qualify Results candidates. Weak
top-level `build_identity` compatibility fields remain, while nested
`build_provenance.build_identity` is authoritative. The standalone legacy
capacity-report schema is not retrofitted; the planner withholds capacity when
the current build is nonportable.

Branch: `codex/ticket-82-research-evidence-identity`

Implementation commit SHA: `43ef611835d7ee98dd84598bab6921c1b950ede5`

Ready for integration: yes, pending integration review; the feature branch is
not merged.
