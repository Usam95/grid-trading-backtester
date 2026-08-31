# 79 — Qualify multi-year research capacity

**What to build:** Establish a reproducible capacity qualification for single
multi-year replays and staged multi-thousand-trial research on the declared
workstation. The Studio must report measured phase timings, throughput, storage,
memory, and honest capacity limits instead of implying unlimited search.

**Blocked by:** 74 — Contract embedded research-result payloads; 76 — Run bounded
process-parallel research search; 77 — Add a parity-proven compiled GridLab
kernel; 78 — Stage deterministic parameter search.

**Status:** ready-for-agent

## Required behaviour

- Define versioned representative workloads for 1,000, 4,000, 93,000, and
  525,600 bars and for 1, 32, 512, and staged multi-thousand-trial families.
- Record archive load, normalization, shared preprocessing, engine, evidence,
  artifact sealing, persistence, and result projection times separately.
- Record warm/cold compilation, worker count, CPU utilization, memory high-water
  mark, artifact bytes, database growth, cache reuse, failures, retries, and
  cancellation latency.
- Add stable CI performance guards based primarily on operation counts and
  scaling ratios; keep hardware-sensitive absolute budgets in workstation
  qualification.
- Surface calibrated capacity and ETA confidence in the reviewed execution plan.
- Publish unmet budgets and bottlenecks honestly; do not alter economic semantics
  or reduce evidence merely to pass qualification.

## Acceptance criteria

- [ ] Linear-time guards prove a 4× bar increase does not regress toward
      quadratic work.
- [ ] Warm 93,000-bar selected replay targets under 10 seconds on the declared
      qualification workstation.
- [ ] Warm 525,600-bar selected replay targets under 30 seconds on that
      workstation.
- [ ] A 512-trial 90-day search targets completion within 15 minutes while
      remaining cancellable and restart-safe.
- [ ] A staged 10,000-trial declared family completes within a measured,
      published workstation budget and retains all required compact outcomes and
      finalist evidence.
- [ ] Heartbeat latency remains below 50 ms and does not grow with artifact size
      or completed-trial count.
- [ ] Job metadata remains below 100 KB for representative jobs; detailed
      artifacts and indexes are measured separately.
- [ ] Results section navigation does not rerun or reload the complete result.
- [ ] Capacity report identifies which limits are proven, missed, environment-
      specific, or still unqualified.

## Required verification

- Run each workload from a clean declared environment and repeat enough times to
  report median, spread, and cold/warm distinction.
- Verify representative result fingerprints against canonical reference runs.
- Exercise cancellation, restart, cache reuse, and result navigation during the
  qualification.
- Run the situation-aware verifier once with the profile selected by changed
  paths; do not call it a complete baseline unless the complete historical gate
  is explicitly run.
- Save a machine-readable benchmark artifact and a concise human capacity report.

## Non-goals

- Do not promise cloud-scale or unlimited search from a local qualification.
- Do not treat speed or backtest results as evidence of future profitability.
- Do not relax strict replay, accounting, gates, provenance, or artifact
  integrity to meet a timing target.

## Agent, branch, and completion

Luna may implement benchmark harnesses and bounded UI reporting. The main agent
must run or review the qualification, interpret missed budgets, and accept the
final capacity claim.

- Integration base: `codex/regime-aware-research-studio-migration` with Tickets 74, 76, 77, and 78 merged
- Feature branch: `codex/ticket-79-research-capacity-qualification`
- Required commit message: `test(research): qualify multi-year search capacity`

Use the required personal Git identity. Append an evidence-backed `## Answer`
with environment identity, machine-readable artifact, capacity report, exact
tests, commit SHA, merge state, warnings, missed budgets, and remaining risks.
