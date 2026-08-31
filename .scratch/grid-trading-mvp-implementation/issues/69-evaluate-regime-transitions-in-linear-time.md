# 69 — Evaluate regime transitions in linear time

**What to build:** Make a regime-aware canonical replay process each new bar
from bounded transition state instead of repeatedly copying and rescanning the
complete prior history. An operator running the same admitted configuration
must receive the same transition decisions and economic evidence, but runtime
must grow approximately in proportion to the admitted bar count.

**Blocked by:** None — can start immediately.

**Status:** ready-for-agent

## Why this ticket exists

The current regime-aware policy passes a complete history prefix into transition
evaluation for every bar. Transition evaluation then rebuilds raw-state history
and resolves confirmation over that history more than once. A focused benchmark
measured about `0.20 s` for 1,000 bars and `2.31 s` for 4,000 bars: four times
the data required about 11.3 times the runtime. Profiling attributed roughly 81%
of replay CPU to this path.

This is an asymptotic defect in the canonical reference implementation. It must
be corrected before parallel search or a compiled kernel is introduced.

## Required behaviour

- Maintain the minimum past-only state needed to resolve the next transition,
  including the confirmed state, candidate state, candidate persistence count,
  prior confirmed state, and current raw-state tail.
- Process each new snapshot without slicing, copying, or scanning the complete
  history.
- Preserve warm-up, persistence, permission-gate, uncertain-state, no-chase,
  freeze, and transition-reason semantics.
- Preserve deterministic replay and prohibit future-bar access.
- Keep a pure reference decision seam available for differential
  characterization until equivalence has been proved.
- Report engine replay time separately from preparation, evidence construction,
  serialization, and persistence time.

## Acceptance criteria

- [ ] Every incremental transition decision matches the existing reference
      decision for fixed golden histories and randomized time-ordered histories.
- [ ] Boundary tests cover warm-up completion, persistence reset, alternating
      candidates, uncertain states, permission blocks, and repeated confirmed
      states.
- [ ] Instrumentation or a regression test proves that transition work per bar
      is independent of total prior-history length.
- [ ] On the declared benchmark fixture, increasing 1,000 bars to 4,000 bars
      costs no more than 5.5 times as much after warm-up; absolute timings remain
      diagnostic rather than portable release guarantees.
- [ ] Existing canonical accounting, fill, epoch, safety, terminal-disposal, and
      result-identity regression tests remain green.
- [ ] A representative long selected-configuration replay produces materially
      identical economic output and substantially lower engine time.

## Required verification

- Add differential property tests that feed identical snapshot histories to the
  reference and incremental implementations and compare every decision field.
- Add a deterministic scaling benchmark with a red threshold for materially
  worse-than-linear growth.
- Profile the benchmark after implementation and report the dominant remaining
  replay functions.
- Run the focused regime-transition, regime-aware strategy, and canonical engine
  regression suites once after the final code change.

## Non-goals

- Do not compact evidence records; Ticket 70 owns that change.
- Do not add multiprocessing, cache reuse, or a compiled execution path.
- Do not change classifier thresholds, persistence periods, financial metrics,
  or candidate eligibility.

## Agent, branch, and completion

GPT-5.6 Luna may implement this ticket. The main agent must review transition
semantics, no-lookahead behaviour, benchmark design, and the final diff.

- Integration base: `codex/regime-aware-research-studio-migration`
- Feature branch: `codex/ticket-69-linear-regime-transitions`
- Required commit message: `perf(gridlab): evaluate regime transitions incrementally`

Use only `usam.sersultanov@gmail.com` for author and committer identity. Preserve
unrelated work and archive data. Append an evidence-backed `## Answer` reporting
the benchmark before and after, equivalence tests, focused verification, commit
SHA, merge state, warnings, and remaining risks.
