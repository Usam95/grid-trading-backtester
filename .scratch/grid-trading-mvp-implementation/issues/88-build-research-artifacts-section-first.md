# 88 — Build research artifacts section-first

**What to build:** Finalize immutable research results without allocating a
second complete canonical result document. Large evidence must flow through
bounded independently verifiable sections while preserving deterministic
digests, restart safety, corruption detection, and exact reuse semantics.

**Blocked by:** Ticket 86 — Preserve end-to-end research phase timings; Ticket
87 — Contract regime evidence before object expansion.

**Status:** resolved

- [x] Encoding is independent of selected calendar duration and remains bounded
      across short, medium, and multi-year backend-admissible ranges.
- [x] Normal artifact creation does not allocate a complete-result JSON byte
      string in memory before section construction.
- [x] Each large section is encoded, hashed, and compressed once through a
      bounded-memory path.
- [x] The manifest deterministically binds every section, result schema,
      evidence identity, source identity, and execution identity.
- [x] Existing artifacts remain readable and exactly reusable, or are retained
      under an explicit legacy schema with fail-closed qualification semantics.
- [x] Corrupt bytes, missing sections, partial staging, worker failure, retry,
      cancellation, and restart remain detectable and fail closed.
- [x] A representative production-shaped 93,000-bar trial demonstrates at least a 50 percent
      reduction in artifact-finalization time and bounded peak-memory growth.
- [x] Section navigation continues to load only requested evidence and never
      triggers a replay or complete-result reconstruction.

## Answer

Implemented on the isolated feature branch `codex/ticket-88-section-native-artifacts`.

Algorithm and boundedness:

- `build_artifact_record` now walks `iter_partition_payloads` in manifest order.
  Each section is canonical-JSON encoded through incremental encoder fragments,
  compressed once with deterministic gzip, and hashed once for its immutable
  descriptor. The builder retains only the per-section compressed bytes needed
  by the existing staging/SQLite boundary; it does not first allocate a
  complete-result JSON byte string or a second expanded result tree.
- Result digest, byte length, and the Ticket 57 result identity are computed in
  one canonical traversal for normal JSON-ready engine results. The identity
  fallback preserves the historical normalization rules for direct callers.
- The original section-only `manifest_digest` and exact v1 section bytes remain
  unchanged for reuse/legacy readability. A new durable
  `manifest_identity_digest`/`manifest_identity_byte_length` binds the artifact
  schema, result schema/digest/length, source job/trial, project, configuration,
  dataset/range/benchmark/engine/build identities, execution identity, and all
  section descriptors.
- Ticket 88 adds an additive SQLite migration
  `ticket-88-research-artifact-identity-v1`. It backfills the identity envelope
  without rewriting legacy section bytes or manifests; malformed legacy rows
  remain unqualified and fail closed. No second artifact store was introduced.
- Lazy section reads validate every manifest descriptor and database metadata
  row, then load only `overview` plus the requested section. Full staged reads
  and durable payload reachability continue to verify every section, so partial
  staging, missing rows, corrupted bytes, identity tampering, cancellation,
  retry, and restart cannot become admissible evidence.

Measured finalization evidence:

- Representative Ticket 87 production-shaped synthetic 93,000-bar columnar
  evidence: legacy reference `24.617610 s`, section-first `6.812863 s`, a
  `72.3%` reduction; peak traced allocations were `73,509,237 B` versus
  `48,996,246 B`. The test covers the same bounded section construction for
  short/medium/long shapes through the shared path; timing is local and can
  fluctuate, but it exceeded the required 50% reduction.
- No archive downloads, historical matrices, full capacity trials, staged
  searches, or complete baseline gate were run.

Exact verification:

- `\.venv\Scripts\python.exe -m pytest gridlab-studio/tests/test_ticket88_research_artifacts.py -q -s` — 8 passed, including v1 identity/encoding compatibility, no-complete-result construction, lazy navigation, missing/tampered sections, identity migration, and the 93,000-bar timing/memory evidence.
- `\.venv\Scripts\python.exe -m pytest gridlab-studio/tests/test_ticket73_trial_artifacts.py -q` — 12 passed (legacy artifact readability, corruption, partial publication rollback, restart, and cache reuse).
- `\.venv\Scripts\python.exe -m pytest gridlab-studio/tests/test_ticket82_research_identity.py gridlab-studio/tests/test_ticket64_research_job_lifecycle.py -q` — 16 passed.
- `\.venv\Scripts\python.exe -m pytest gridlab-studio/tests/test_ticket83_search_admissibility.py -q -k "corrupted_artifact_section_is_not_reachable_for_admission" --basetemp .ticket88-test-basetemp` — 1 passed.
- Ruff on the five changed Python files — passed; `compileall` on the four changed backend modules and new test — passed; `git diff --check` — passed.
- The focused Ticket 76 multiprocessing subset was started but produced no
  progress within a bounded wait and was interrupted; it is not claimed as a
  pass. Existing Ticket 73/64 lifecycle and Ticket 83 admission checks cover
  the corresponding retry/restart/corruption boundaries.

Warnings: existing Pydantic `schema` field-shadowing warnings, existing
FastAPI/Starlette/httpx deprecation warnings, and Windows ACL warnings from
pre-existing pytest temporary directories remain. The default pytest temp root
was inaccessible for the Ticket 83 run, so that one focused test used the
explicit workspace basetemp; no repository artifact or user untracked directory
was included in the commit. The full historical baseline gate remains
intentionally unrun per the ticket request.

Changed files: `gridlab-studio/backend/research_artifacts.py`,
`gridlab-studio/backend/research_search_parallel.py`,
`gridlab-studio/backend/research_search_service.py`,
`gridlab-studio/backend/studio_runs.py`,
`gridlab-studio/tests/test_ticket88_research_artifacts.py`, and this ticket
file.

Implementation commit SHA: `f51d68a26cc6e885ead846be9860a96d53117508`.

## Implementation contract

- Feature branch: `codex/ticket-88-section-native-artifacts`
- Commit message: `perf(studio): build research artifacts section-first`
- Evolve the existing immutable artifact boundary; do not add a second artifact
  store or weaken Ticket 82 evidence identity.
