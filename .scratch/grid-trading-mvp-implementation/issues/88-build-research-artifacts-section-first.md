# 88 — Build research artifacts section-first

**What to build:** Finalize immutable research results without allocating a
second complete canonical result document. Large evidence must flow through
bounded independently verifiable sections while preserving deterministic
digests, restart safety, corruption detection, and exact reuse semantics.

**Blocked by:** Ticket 86 — Preserve end-to-end research phase timings; Ticket
87 — Contract regime evidence before object expansion.

**Status:** ready-for-agent

- [ ] Encoding is independent of selected calendar duration and remains bounded
      across short, medium, and multi-year backend-admissible ranges.
- [ ] Normal artifact creation does not allocate a complete-result JSON byte
      string in memory before section construction.
- [ ] Each large section is encoded, hashed, and compressed once through a
      bounded-memory path.
- [ ] The manifest deterministically binds every section, result schema,
      evidence identity, source identity, and execution identity.
- [ ] Existing artifacts remain readable and exactly reusable, or are retained
      under an explicit legacy schema with fail-closed qualification semantics.
- [ ] Corrupt bytes, missing sections, partial staging, worker failure, retry,
      cancellation, and restart remain detectable and fail closed.
- [ ] A representative production-shaped 93,000-bar trial demonstrates at least a 50 percent
      reduction in artifact-finalization time and bounded peak-memory growth.
- [ ] Section navigation continues to load only requested evidence and never
      triggers a replay or complete-result reconstruction.

## Implementation contract

- Feature branch: `codex/ticket-88-section-native-artifacts`
- Commit message: `perf(studio): build research artifacts section-first`
- Evolve the existing immutable artifact boundary; do not add a second artifact
  store or weaken Ticket 82 evidence identity.
