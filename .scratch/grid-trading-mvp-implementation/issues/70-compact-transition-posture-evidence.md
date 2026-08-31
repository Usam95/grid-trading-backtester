# 70 — Compact repeated transition-posture evidence

**What to build:** Preserve complete, explainable regime-transition evidence
without emitting a nearly identical full record for every bar during a
persistent blocked or unchanged posture. Results must show when a posture began,
why it remained active, whether its reasons changed, and when it ended.

**Blocked by:** 69 — Evaluate regime transitions in linear time.

**Status:** ready-for-agent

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

- [ ] Repeated identical blocks are represented by one bounded interval with an
      exact count and duration.
- [ ] A changed gate or decision closes or updates the interval deterministically
      and cannot be hidden by compaction.
- [ ] Reconstructed posture-at-bar queries match the uncompacted reference
      sequence for characterization fixtures.
- [ ] The selected result UI distinguishes grid plan epochs, blocked posture
      intervals, failed transitions, and successful transitions.
- [ ] For the representative long replay, the combined epoch/transition payload
      is at least 80% smaller while economic metrics and transition outcomes are
      unchanged.
- [ ] Evidence identities include the compaction schema and remain stable for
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
