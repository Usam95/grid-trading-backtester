# 95 — Profile and reduce bounded-search waste

**Type:** qualification / performance / research-integrity

**What to build:** Measure one production-path bounded canonical search, identify
its largest avoidable wall-time cost, and retain one narrowly scoped optimization
only when the same workload becomes at least 10% faster without changing any
economic result, evidence identity, ranking, lifecycle outcome, or admission
boundary.

**Blocked by:** None — Ticket 94 is merged into
`codex/regime-aware-research-studio-migration`.

**Status:** ready-for-agent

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

- [ ] The baseline report separates the declared phases and measures aggregate
  process-tree memory rather than reporting only the largest single worker.
- [ ] Cache diagnostics and worker/process assumptions remain visible for every
  staged phase instead of being discarded from the final report.
- [ ] The chosen optimization is tied to the largest measured avoidable cost and
  no second optimization is bundled into the ticket.
- [ ] Before/after runs use identical build-independent economic inputs, dataset,
  range, search family, trial budget, worker count, and workstation conditions.
- [ ] Admitted trial metrics, ledger-derived evidence, hard gates, ranking,
  selected finalist, identities, durable counters, and terminal states are
  equivalent before and after the optimization.
- [ ] The retained change delivers at least 10% end-to-end wall-time improvement
  and does not increase aggregate peak memory or durable bytes by more than 10%
  without an explicit evidence-backed reason.
- [ ] Cancellation, retry, restart, worker failure, cache invalidation, and
  artifact sealing focused regressions pass.
- [ ] The report keeps the full 10,000-trial canonical replay `UNQUALIFIED` and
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
