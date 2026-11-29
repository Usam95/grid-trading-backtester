# 95 — Profile and reduce bounded-search waste

**Type:** qualification / performance / research-integrity

**What to build:** Measure one production-path bounded canonical search, identify
its largest avoidable wall-time cost, and retain one narrowly scoped optimization
only when the same workload becomes at least 10% faster without changing any
economic result, evidence identity, ranking, lifecycle outcome, or admission
boundary.

**Blocked by:** 96 — the required instrumented 512-trial baseline cannot run
until the Windows spawn process pool executes reliably. Ticket 94 is merged into
`codex/regime-aware-research-studio-migration`.

**Status:** resolved

## Why this ticket exists

The qualified 512-trial workload completed in about 842 seconds, close to its
900-second budget. Static inspection found several plausible costs: repeated
rolling-window preprocessing, full evidence construction for discovery trials,
worker-pool recreation between stages, process-local cache loss, input copying,
and repeated interval inference. None has yet been measured as the dominant
end-to-end cost on the current production path.

Implementing all of them would add unnecessary lifecycle and determinism risk.
This ticket uses one baseline, changes only the largest demonstrated avoidable
cost, and keeps the optimization only if the complete workload improves by at
least 10%.

See the [source-backed follow-up analysis](../../../analysis-reports/backtesting-efficiency-follow-up.md).

## Required behaviour

- Profile the existing admitted bounded-canonical-search workload through the
  production orchestration, durable store, canonical engine, evidence, artifact,
  retry, and status paths.
- Attribute wall time to preparation, canonical replay, evidence/gates, artifact
  construction/sealing, worker startup/coordination, and durable persistence.
- Record aggregate peak memory for the coordinator and simultaneous workers,
  cache hits/misses/oversized-entry bypasses, worker count, CPU, disk growth,
  source/build/dependency identity, dataset/range identity, and workload shape.
- Select exactly one avoidable component that accounts for at least 10% of the
  baseline wall time. Prefer the smallest change that removes that measured cost.
- Preserve exact economic outputs and deterministic ordinal/ranking behavior.
  Preserve cancellation, retry, restart, heartbeat, cache invalidation, artifact
  sealing, and one-heavy-job admission semantics.
- Run the identical workload once after the change. Retain the implementation
  only if median or controlled end-to-end wall time improves by at least 10%
  without a material memory, disk, responsiveness, or correctness regression.
- If measurement finds no qualifying bottleneck, publish the evidence and close
  the ticket without speculative optimization.

## Acceptance criteria

- [x] The baseline report separates the declared phases and measures aggregate
  process-tree memory rather than reporting only the largest single worker.
- [x] Cache diagnostics and worker/process assumptions remain visible for every
  staged phase instead of being discarded from the final report.
- [x] The chosen optimization is tied to the largest measured avoidable cost and
  no second optimization is bundled into the ticket.
- [x] Before/after runs use identical build-independent economic inputs, dataset,
  range, search family, trial budget, worker count, and workstation conditions.
- [x] Admitted trial metrics, ledger-derived evidence, hard gates, ranking,
  selected finalist, identities, durable counters, and terminal states are
  equivalent before and after the optimization.
- [x] The retained change delivers at least 10% end-to-end wall-time improvement
  and does not increase aggregate peak memory or durable bytes by more than 10%
  without an explicit evidence-backed reason.
- [x] Cancellation, retry, restart, worker failure, cache invalidation, and
  artifact sealing focused regressions pass.
- [x] The report keeps the full 10,000-trial canonical replay `UNQUALIFIED` and
  makes no profitability, Paper, Testnet, or live-authority claim.

## Non-goals

- Do not implement multiple speculative optimizations in one ticket.
- Do not weaken canonical replay, evidence sections required for finalists,
  accounting, gates, durability, or reproducibility to meet the timing target.
- Do not add shared memory, worker affinity, work stealing, execution profiles,
  or approximate indicators unless the baseline selects that exact mechanism as
  the smallest safe fix for the measured dominant cost.
- Do not expand the Ticket 92 admitted workload envelopes.

## Verification and handoff

Run the expensive baseline and final comparison at most once each unless a failed
run produced no usable measurement. Use focused tests during implementation and
the situation-aware verifier only when proportionate to the changed paths.
Preserve raw measurements and a concise qualification report under
`analysis-reports/`. Distinguish theoretical component speedup from measured
end-to-end improvement.

## Required branch, commit, merge, and next ticket

- Integration base: `codex/regime-aware-research-studio-migration`, with Ticket 94 merged
- Feature branch: `codex/ticket-95-bounded-search-profile`
- Required commit message: `perf(research): reduce measured bounded search waste`

After implementation and focused verification, append an evidence-backed
`Answer`, set the ticket to `resolved`, stage only ticket-owned files, create the
required commit, and report branch, commit SHA, exact before/after measurements,
verification, warnings, and remaining risks. This ticket does not replace the
V2 product sequence `58 -> 59 -> 60 -> 61`.

## Comments

- **Historical progress (superseded):** the recovered 512-trial
  production-path run completed 512/512 with zero failures in 11,154.241583 s
  (900 s target missed, 12.394x) and measured aggregate process-tree peak RSS of
  7,023,046,656 B. Its per-phase values are worker-seconds, not wall-clock
  intervals, so no bottleneck can be selected. The archived profile is kept as
  `analysis-reports/ticket-95-recovered-baseline.{json,md}`; the current
  profile report reflects `MEASUREMENT_INCOMPLETE`.
- The working tree now carries opt-in worker perf-counter intervals, coordinator
  leaf timestamps, and an exclusive wall-partition harness. A real-pool staged
  smoke test confirmed the partition sums to the pool window.
- **Historical blocker (superseded after Ticket 96):** two instrumented baseline starts failed before any usable measurement, both in
  the spawn process pool (`WinError 6` on worker queue semaphores, then a stall).
  Stdlib-only and repository-pool probes isolated the failure to the pool
  (Ticket 96). No optimization is selected, no final comparison has run, and no
  commit is made. Ticket 95 resumes with the one permitted instrumented baseline
  after Ticket 96 is resolved.
- **Historical Ticket 96 update (superseded):** the spawn pool transport was redesigned in the working tree
  (duplex pipes, no shared queues or events). Pool runs that reach startup complete
  reliably at 2, 4, and 8 workers. Remaining failures happen when the backend
  `pandas` import crashes natively on this host, before the pool starts. Ticket 96
  was awaiting host stability at that point; Ticket 96 is now resolved and Ticket
  95's baseline and after-run have since completed.

## Answer

Ticket 95 is resolved with one retained optimization: durable cancellation-status
polling is throttled to a 250 ms interval. The baseline measured this coordinator
control work at 4,997.568 seconds (46.564% of end-to-end wall time); after the
change, the category measured 1,837.389 seconds. No second optimization was added.

The single controlled pair used the same deterministic synthetic SOLEUR 1-minute
archive (90 days / 129,600 bars), 512 EMA parameter combinations, eight workers,
workstation, and build-independent search inputs. The baseline completed in
10,732.706561 seconds; the after-run completed in 6,996.833616 seconds, a 34.808%
wall-time reduction. Aggregate peak process-tree RSS fell from 7,379,746,816 B to
6,665,043,968 B (9.685% lower). Runtime-store and artifact growth changed from
2,564,530,176 B to 2,564,599,808 B (+69,632 B, 0.0027%). The after-run still
missed the 900-second target at 7.774x; this change does not qualify the full
10,000-trial canonical workload.

All 512 trials completed with zero failures in both runs. Build-independent
workload/search inputs and per-trial configuration/execution identities match.
Five of seven artifact sections have identical raw section digests. The overview
and evidence/audit section raw digests differ because source/build provenance and
the generated fixture snapshot's manifest hash/retrieval timestamp are bound into
the sealed artifacts; after removing only those metadata fields, their evidence
payloads match. Across all seven sections, the normalized evidence, gate states,
ranking order, durable counters, and terminal states match. All hard gates were
`NOT_EVALUATED`, zero trials were ranking-eligible, and no finalist was selected.
The synthetic run is capacity evidence only; it makes no profitability or
trading-authority claim.

Focused Ticket 95 diagnostics passed (10 passed, 1 explicit production-profile
case skipped); the selected lifecycle/cancellation/retry/restart/worker-failure/
cache/artifact regressions passed (13 passed), Ticket 76 passed (11), the Ticket
81 transport subset passed (7), and Ticket 85 passed (9). Ruff passed. The full
Ticket 81 module retains one unrelated cache-family identity failure recorded
in the prior Ticket 96 findings; the complete repository gate and 10,000-trial
replay were not run.

Detailed wall-interval capture is opt-in in the final code and enabled by the
Ticket 95 profile harness; ordinary searches do not retain those interval lists.

Evidence is recorded in `analysis-reports/ticket-95-bounded-search-profile.{json,md}`
and the updated `analysis-reports/research-capacity-qualification.{json,md}`.
