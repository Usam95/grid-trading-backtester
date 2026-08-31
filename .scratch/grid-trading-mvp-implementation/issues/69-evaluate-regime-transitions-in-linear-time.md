# 69 — Evaluate regime transitions in linear time

**What to build:** Make a regime-aware canonical replay process each new bar
from bounded transition state instead of repeatedly copying and rescanning the
complete prior history. An operator running the same admitted configuration
must receive the same transition decisions and economic evidence, but runtime
must grow approximately in proportion to the admitted bar count.

**Blocked by:** None — can start immediately.

**Status:** resolved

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

- [x] Every incremental transition decision matches the existing reference
      decision for fixed golden histories and randomized time-ordered histories.
- [x] Boundary tests cover warm-up completion, persistence reset, alternating
      candidates, uncertain states, permission blocks, and repeated confirmed
      states.
- [x] Instrumentation or a regression test proves that transition work per bar
      is independent of total prior-history length.
- [x] On the declared benchmark fixture, increasing 1,000 bars to 4,000 bars
      costs no more than 5.5 times as much after warm-up; absolute timings remain
      diagnostic rather than portable release guarantees.
- [x] Existing canonical accounting, fill, epoch, safety, terminal-disposal, and
      result-identity regression tests remain green.
- [x] A representative long selected-configuration replay produces materially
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

## Answer

Implemented on branch `codex/ticket-69-linear-regime-transitions`.

- Added bounded `RegimeTransitionState` for confirmed state, candidate state,
  candidate persistence, prior confirmation, and the raw-state tail. The
  regime-aware strategy observes each bar, including bars spent reconciling a
  pending transition, and no longer slices a snapshot history during replay.
- Preserved the original history-based `decide_regime_transition` behavior as
  a pure reference seam and added differential coverage for four fixed golden
  histories plus Hypothesis-generated time-ordered histories. Decision objects
  compare every field, including gate evidence and reason strings.
- Added warm-up/persistence reset, alternating candidate, uncertain,
  permission-block, repeated-confirmed, no-history-slice, and raw engine timing
  regression coverage. A 1,200-bar regime-aware replay compared the full
  equity series, fills, events, rejections, epochs, inventory, turnover, fees,
  PnL, and final equity against the reference seam.
- Added raw `EngineResult.timing` diagnostics for input materialization,
  strategy preparation, replay, and engine finalization. Evidence construction,
  serialization, and persistence remain outside these engine timings and are
  not added to identity-bearing facade payloads, preserving deterministic
  result fingerprints.

Performance evidence:

- The deterministic regression fixture processes 1,000 and 4,000 post-warm-up
  bars (128-bar warm-up), instruments exactly one bounded-state advance per
  bar, and applies the `5.5x` red threshold to those counts. A separate
  seven-run median wall-clock diagnostic measured `0.02143s`/`0.09246s`
  (`4.31x`) for 1,000/4,000 bars. The ticket's pre-change measurement was
  `0.20s`/`2.31s` (`11.3x`).
- `cProfile` on 4,000 incremental bars found the remaining work concentrated
  in `_build_transition_decision` (0.259s cumulative), `GateEvidence` object
  construction (0.137s total), `_permission_gate` (0.034s), and bounded
  `RegimeTransitionState.advance` (0.004s); no history traversal remains in
  the production path.
- On the representative 1,200-bar selected configuration, incremental replay
  measured `0.1124s` versus `0.2762s` through the reference seam, while the
  economic outputs were identical.

Verification:

- Ticket 69 tests: passed, including fixed/random differential tests,
  boundary tests, warm-up-aware scaling threshold, full economic parity, and
  raw timing diagnostics.
- Final focused suite: Ticket 69, Ticket 14, Ticket 15, regime range lookback,
  Ticket 47 adaptive grid, canonical engine, strategy, and canonical adaptive
  regressions all passed.
- Ruff checks passed for every changed Python file.
- The implementation commit SHA and the `--no-ff` merge SHA are reported in
  the final handoff. The merge is performed only after this reviewed commit is
  created; a commit cannot contain its own final SHA without changing it.

Known warnings and risks: benchmark wall-clock values are diagnostic and may
vary by host; pytest emitted pre-existing cache-directory permission warnings
in the worktree. The complete historical baseline gate was not run because
Ticket 69 requested focused verification rather than release verification.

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
