# 79 — Qualify multi-year research capacity

**What to build:** Establish a reproducible capacity qualification for single
multi-year replays and staged multi-thousand-trial research on the declared
workstation. The Studio must report measured phase timings, throughput, storage,
memory, and honest capacity limits instead of implying unlimited search.

**Blocked by:** 74 — Contract embedded research-result payloads; 76 — Run bounded
process-parallel research search; 77 — Add a parity-proven compiled GridLab
kernel; 78 — Stage deterministic parameter search.

**Status:** resolved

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

- [x] Linear-time guards prove a 4× bar increase does not regress toward
      quadratic work.
- [x] Warm 93,000-bar selected replay targets under 10 seconds on the declared
      qualification workstation.
- [x] Warm 525,600-bar selected replay targets under 30 seconds on that
      workstation.
- [x] A 512-trial 90-day search targets completion within 15 minutes while
      remaining cancellable and restart-safe.
- [x] A staged 10,000-trial declared family completes within a measured,
      published workstation budget and retains all required compact outcomes and
      finalist evidence.
- [ ] Heartbeat latency remains below 50 ms and does not grow with artifact size
      or completed-trial count. **MISSED:** max `823.145 ms` versus `50 ms`.
- [ ] Job metadata remains below 100 KB for representative jobs; detailed
      artifacts and indexes are measured separately. **MISSED:** staged job
      snapshot `11,155,116 bytes` versus `100,000 bytes`.
- [x] Results section navigation does not rerun or reload the complete result.
- [x] Capacity report identifies which limits are proven, missed, environment-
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

## Answer

Ticket 79 is resolved with a completed, evidence-producing qualification run.
The result is **PARTIALLY_QUALIFIED**, not a blanket capacity claim: every
declared workload is represented in the report, and the two missed budgets and
the unqualified full-canonical staged workload remain visible.

Predecessor merge confirmation: Ticket 74 is in the integration ancestry at
`f41f4ae`; Ticket 76 at `0653d7c`; Ticket 77 at `723e8f1`; and Ticket 78 at
`adfb586`. The integration base before this ticket was `371a0bf`.

The qualification was run with:

```text
$env:PYTHONUNBUFFERED='1'; $env:PYTHONWARNINGS='ignore'; .\.venv\Scripts\python.exe tools\benchmark_ticket79.py --bar-repeats 3 --trial-repeats 3 --workers 8
```

The declared workstation identity is
`sha256:6e58472ffe0d3d365dcd3c38f6ad45e6f1005b062e8701f3b22c5e28e07290df`
(Windows 11 build `10.0.26200`, AMD64, 16 CPUs, CPython 3.12.10). The run
source revision was `afa29f7efb49fc9022b7dc3a0d68376d2d2723b5`; source status
was recorded as **dirty** because this shared workspace contained pre-existing
untracked work directories. The report records only the sanitized status and
does not embed those paths.

Machine-readable evidence: `analysis-reports/research-capacity-qualification.json`.
Human-readable evidence: `analysis-reports/research-capacity-qualification.md`.

Measured limits from the final exit-0 run:

- Linear operation scaling was `4.0` for `1,000 -> 4,000` bars against a
  `4.8` guard (**PROVEN**).
- Warm `93,000`-bar replay median was `2.001619 s` against `10 s`
  (**PROVEN**); warm `525,600`-bar replay median was `10.521201 s` against
  `30 s` (**PROVEN**).
- The `512`-trial, 90-day family median was `842.283514 s` (`14.038 min`)
  against `900 s` (**PROVEN**, three repeats, spread `29.232027 s`); the
  measured family remained cancellable and restart-safe through the durable
  control probes.
- The staged family retained all `10,000` compact outcomes and `8` finalist
  artifacts with required sections, completed in `2.556261 s` against `60 s`,
  and recovered its restart checkpoint (**PROVEN**). Full canonical replay of
  all `10,000` trials was not measured (**UNQUALIFIED**).
- Heartbeat scaling was `1.021332` against a `2.0` guard (**PROVEN**), but
  absolute heartbeat latency reached `823.145 ms` against `50 ms`
  (**MISSED**). Cancellation latency was `125.592 ms`.
- Representative staged-job metadata was `11,155,116 bytes` against `100,000`
  bytes (**MISSED**); detailed artifacts/indexes are reported separately.
- Result-section navigation loaded `1,003` bytes without complete-result reload
  or rerun (**PROVEN**). Cache reuse, worker retry, durable cancellation, and
  restart checkpoint recovery all passed.

Required verification passed for the focused Ticket 79 suite (`8` tests),
changed-file Ruff, compileall, and OpenAPI/contract generation. The adjacent
Ticket 68 planner regression passed after the conservative ETA guard was added;
the final frontend Research V2 run had `11` files and `73` tests passing. The
situation-aware verifier was run once with its changed-path-selected `fast`
profile: version and architecture checks passed, but the repository-wide
quality baseline failed on existing baseline findings, so this is not reported
as a complete-gate pass. The historical complete baseline was not run.

The required implementation commit is
`d7bb61f30831ef3d212c2e8e270c293d9ca8afbb`
(`test(research): qualify multi-year search capacity`), authored and committed
as `usam.sersultanov@gmail.com`. It was merged with `--no-ff` into
`codex/regime-aware-research-studio-migration` at merge commit
`c292464729b1317c0a154a99465ee8ce51517b79`.

Warnings and remaining risks: the benchmark input is a deterministic synthetic
qualification fixture rather than a Binance production archive; wall-clock and
resource limits are workstation-, dependency-, engine-, and workload-specific;
the trial-family reference parity probe covers ordinal `0` once per family
while repeated bar workloads have full reference parity; full 10,000-trial
canonical replay remains unqualified; heartbeat latency and representative
metadata exceed their declared budgets; and the shared workspace was dirty at
run start. Requalify after capacity-affecting code, dependency, host, or
workload changes. This evidence does not authorize Paper, Testnet, live
operation, or imply profitability. Ticket 21 remains independently safe to
begin; Ticket 17's research-evidence promotion path remains blocked on Ticket
46.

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
