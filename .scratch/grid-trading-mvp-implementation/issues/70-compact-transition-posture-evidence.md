# 70 — Compact repeated transition-posture evidence

**What to build:** Preserve complete, explainable regime-transition evidence
without emitting a nearly identical full record for every bar during a
persistent blocked or unchanged posture. Results must show when a posture began,
why it remained active, whether its reasons changed, and when it ended.

**Blocked by:** 69 — Evaluate regime transitions in linear time.

**Status:** resolved

## Why this ticket exists

A representative 93,000-bar result contained 46,268 epoch records and 45,680
transition-evidence records. Of those epochs, 45,093 were blocked records, most
representing the same persistent exposure restriction on adjacent bars. Epoch
and transition sections each consumed about 133 MiB of JSON and substantially
duplicated the same evidence.

## Required behaviour

- Treat an unchanged blocked posture as a time interval rather than a new
  transition event on every bar.
- Record posture entry, effective reason and gates, first and last bar/time,
  duration, occurrence count, material reason changes, and posture exit.
- Emit a new full decision record when the requested action, effective gate,
  candidate state, confirmed state, geometry, or safety-relevant reason changes.
- Preserve actual grid plan epoch transitions as immutable events.
- Present compacted posture evidence in Results as an understandable summary
  with optional detailed provenance.
- Keep old persisted results readable and clearly identify their evidence schema.

## Acceptance criteria

- [x] Repeated identical blocks are represented by one bounded interval with an
      exact count and duration.
- [x] A changed gate or decision closes or updates the interval deterministically
      and cannot be hidden by compaction.
- [x] Reconstructed posture-at-bar queries match the uncompacted reference
      sequence for characterization fixtures.
- [x] The selected result UI distinguishes grid plan epochs, blocked posture
      intervals, failed transitions, and successful transitions.
- [x] For the representative long replay, the combined epoch/transition payload
      is at least 80% smaller while economic metrics and transition outcomes are
      unchanged.
- [x] Evidence identities include the compaction schema and remain stable for
      identical inputs.

## Required verification

- Add golden expansion/compaction tests for unchanged, changing, nested, and
  terminal posture sequences.
- Compare compacted and reference evidence at every material transition point.
- Run focused engine evidence, backend result-contract, and affected Results UI
  tests.
- Report record counts and serialized byte sizes before and after.

## Non-goals

- Do not discard failed transitions or safety-gate evidence.
- Do not move artifacts out of job JSON; Tickets 72–74 own persistence migration.
- Do not change strategy behaviour to reduce evidence volume.

## Agent, branch, and completion

GPT-5.6 Luna may implement this bounded evidence slice after Ticket 69 is merged.
The main agent owns evidence semantics and compatibility review.

- Integration base: `codex/regime-aware-research-studio-migration` with Ticket 69 merged
- Feature branch: `codex/ticket-70-compact-transition-evidence`
- Required commit message: `perf(research): compact transition posture evidence`

Use the required personal Git identity. Append an evidence-backed `## Answer`
with equivalence results, byte/count reduction, tests, commit SHA, merge state,
warnings, and remaining risks.

## Answer

Implemented on branch `codex/ticket-70-compact-transition-evidence`.

- Added a versioned, identity-bearing compaction read model for repeated
  `BLOCK_EXPOSURE` posture records. It retains entry evidence, exact first/last
  bar and timestamp, duration, occurrence count, effective reason, every
  material gate/decision change, and the transition or replay-end exit. Full
  grid plan epochs, failed transitions, successful transitions, and safety
  evidence remain retained in separate result sections; strategy execution and
  economic calculations still consume the unchanged raw stream.
- Added backend schema v3 and generated typed contracts. Completed results now
  carry `gridlab-transition-posture-evidence/v1`; old v1/v2 persisted results
  remain readable because the new section is optional and the Results UI keeps
  its legacy fallback. Cache/job identities include both the result and
  compaction schema versions.
- Results now distinguish grid plan epochs, blocked posture intervals, failed
  transitions, and successful transitions, with compact summaries and retained
  detailed provenance.

Equivalence and reduction evidence:

- Unchanged, changing, nested/action-changing, and terminal fixtures compare
  compacted posture-at-bar output with the uncompacted reference at every bar
  in the active posture. Identical inputs produce the same evidence identity;
  changing a retained gate reason changes the identity.
- The Ticket 69 differential/economic parity suite remained green after this
  change. The representative 1,200-bar replay retained identical economic
  output, including final equity `11211.491060119115` and fees
  `1.8769452675125167`; full transition outcomes remained retained.
- The representative long characterization payload contained 45,094 source
  records and compacted to 2 logical records. Combined serialized
  `epochs`/`transition_evidence` bytes fell from `70,256,358` to `1,663`, a
  `100.0%` reduction (above the required 80%).

Verification:

- Ticket 69 plus Ticket 70 focused tests: 19 passed.
- Focused backend evidence/schema/provenance tests for Tickets 16, 48, and
  Phase 5 passed against the real archive-backed workflow.
- Affected Results UI tests: 14 passed; typed frontend `tsc --noEmit`
  passed; Ruff checks and `git diff --check` passed.
- Implementation commit SHA:
  `300258a1fa37e7583280ac8b70380cc6eef43eed`.
- Merge commit SHA:
  `f737fd054a18d149a56bea5db36a009226899e38`, created with `--no-ff` on
  `codex/regime-aware-research-studio-migration`. Ticket 69 merge commit
  `495d479` was confirmed as an ancestor before merging.

Known warnings and risks: pytest emitted pre-existing cache-directory
permission warnings; the shell profile also reports a missing Conda executable;
focused backend tests emitted existing Pydantic/FastAPI/httpx deprecation
warnings. The complete historical baseline gate and real-backend Playwright
workflow were not run because this ticket requested focused verification.
Material geometry is represented by the center/width gate outcomes and
candidate-level cardinality, while full numeric geometry remains on the entry
and retained material-change records; omitted bars are not treated as new
material decisions.
