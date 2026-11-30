# Ticket 104 — Research pipeline validation and readiness

**Date:** 2026-11-30

**Branch:** `codex/ticket-104-research-e2e-validation`

**Integration base:** `codex/regime-aware-research-studio-migration` at `c8ba39dfd985421bead655fae315dc2ff29f888a`
**Qualification:** `VALIDATION_ONLY`

Vocabulary follows the [Operator Studio glossary](../docs/domain/operator-studio/CONTEXT.md)
and [Trading Engine glossary](../docs/domain/trading-engine/CONTEXT.md).

## Verdict

Ticket 104's repeatable validation capability is implemented. The smoke and
integration profiles met their wall-time targets, and all five recovery groups
passed. The production research workflow is **not ready for candidate promotion**:
the current workstation/source capacity qualification rejects Search preview,
and the Studio project flow does not expose candidate-scoped holdout or package
routes. The validation records those blocks and leaves the production gate
unchanged.

No locked production holdout bytes were copied, opened, evaluated, or consumed.
No real candidate admission was allowed. Contract-level positive controls use
synthetic evidence and establish store/API contracts only; they do not establish
economic qualification. No Paper, Testnet, or live authority was created.

## Source and input identity

- Source commit at profile execution: `c8ba39dfd985421bead655fae315dc2ff29f888a`.
- Source status: dirty feature worktree; source tree identity:
  `20a038c7ce7959a02814648a3770640533593786553ef83d9fcb204a82b676a8`.
- Dependency identity: `4a50bf228d49e52a71ac0873399441fd51be6b512128871c2e4080bfe43df27e`.
- Dataset identity: `17fa25b593bf78e7d07a15b44ca9bd5e727557f09e09ca263fc60a8a3519d1f7`;
  verified `monthly_archive` SOLEUR partition for 2021-05, ending before the
  locked holdout start `2025-07-01`. The runner copied only that development
  partition to isolated run archives.
- Canonical engine identity: `sha256:0712696496bee26578189c86f2d6dfa4ba09471629585e7098e415fbe489aae8`.
- Execution kernel: `gridlab-numba-resting-order-match/v3`.
- The 60-marker Ticket 101 split contract is synthetic and labeled as such; its
  locked-holdout values are not stored or used.

## Profile results

The final profile runs were invoked with the read-only archive path shown below.
The local API uses a Windows socketpair; the run required the approved local
process access after an unprivileged attempt timed out at API startup. That failed
attempt and its worker log were preserved. Smoke and integration returned exit
code 1 because required stages were honestly `BLOCKED`; recovery returned 0.

Smoke and integration require a local verified SOLEUR monthly archive
partition. The runner needs no database preparation and emits a structured
`BLOCKED` dataset result if that input is absent. A fresh checkout without the
archive cannot exercise the data-to-run path until the archive is supplied.

| Profile | CLI wall | Worker wall | Cold Studio startup | First canonical job | Warm replay | Result |
| --- | ---: | ---: | ---: | ---: | --- | --- |
| smoke (target <60s) | 7.742s | 6.487s | 3.032s | 1.815s | Not measured | Search blocked; independent canonical run passed |
| integration (target <300s) | 119.059s | 117.484s | 3.546s | 1.820s | Not measured | Search and downstream Studio stages blocked; bounded controls passed |
| recovery (bound 1,200s) | 162.766s | 161.892s | Not applicable | Not applicable | Not measured | 5/5 recovery groups passed |

Warm execution is explicitly null because these profiles do not submit a second
same-worker replay. The 93.330s process-parallel contract suite is reported as a
separate control and is not labeled warm engine throughput.

### Workflow stage outcomes

| Stage | Smoke | Integration |
| --- | --- | --- |
| Project creation and reopening | PASSED | PASSED |
| Dataset resolution and binding | PASSED | PASSED |
| Development/holdout separation | PASSED | PASSED |
| Strategy configuration identity | PASSED | PASSED |
| Benchmark compatibility | PASSED | PASSED |
| Parameter-domain validation and planning | BLOCKED | BLOCKED |
| Static feasibility and deduplication | BLOCKED | BLOCKED |
| Durable search submission/admission | BLOCKED | BLOCKED |
| Canonical strategy execution | PASSED (independent durable GridLab run) | PASSED (independent durable GridLab run) |
| Progress and durable trial accounting | PASSED | PASSED |
| Immutable research artifact sealing/retrieval | BLOCKED | BLOCKED |
| Development walk-forward evaluation | NOT_APPLICABLE | BLOCKED (insufficient calendar) |
| Panel/regime/adverse robustness | NOT_APPLICABLE | BLOCKED (one-symbol archive) |
| Candidate-specific evidence binding | NOT_APPLICABLE | BLOCKED (no project handoff) |
| Hard gates, ranking, candidate selection | NOT_APPLICABLE | BLOCKED (`NO_ELIGIBLE_CANDIDATE` remains valid) |
| Candidate freeze | NOT_APPLICABLE | BLOCKED |
| Atomic holdout consumption | NOT_APPLICABLE | BLOCKED (Studio route absent) |
| Minute/event holdout replay | NOT_APPLICABLE | BLOCKED |
| Candidate package preparation/admission | NOT_APPLICABLE | NOT_IMPLEMENTED at Studio boundary |
| Research Studio integration | BLOCKED (search path not reached) | BLOCKED (search path not reached) |

The recovery profile marks these 20 workflow stages `NOT_APPLICABLE` and runs
five independent controls instead:

| Recovery/control group | Status | Wall time |
| --- | --- | ---: |
| Worker failure and recovery (Tickets 98/76) | PASSED | 93.358s |
| Cancellation and terminal consistency (Ticket 97) | PASSED | 10.439s |
| Backend restart and reattachment (Tickets 64/91) | PASSED | 16.033s |
| Artifact and holdout integrity (Tickets 88/103/20) | PASSED | 27.317s |
| Duplicate/lost trial prevention (Tickets 98/99) | PASSED | 14.690s |

### Candidate and execution controls

The integration profile's isolated controls passed:

- Ticket 76 process-parallel canonical worker contract: **PASSED**, 93.330s.
- Tickets 101/102/18 candidate evidence, identity, hard-gate, and ineligible
  handoff controls: **PASSED**, 12.837s.
- Tickets 103/20 atomic synthetic holdout and package lifecycle controls:
  **PASSED**, 4.753s. No production holdout was read.
- Studio route inventory: **BLOCKED** for
  `/api/studio/research/projects/{project_id}/holdout/evaluate` and
  `/api/studio/research/projects/{project_id}/packages`.

The successful GridLab run is not reported as a Search trial or Ticket 56
immutable search artifact. Search trial accounting is zero executed, planned,
completed, rejected, failed, and reused trials; requested budget was one for
smoke and two for integration. The measured result hashes and job IDs are in the
machine report.

### Resource measurements

| Profile | CPU time | Current RSS | Peak RSS | Run-local storage | Free disk |
| --- | ---: | ---: | ---: | ---: | ---: |
| smoke | 5.250s | 255,078,400 B | 276,819,968 B | 5,838,836 B | 22,724,780,032 B |
| integration | 5.641s | 254,533,632 B | 275,927,040 B | 5,843,825 B | 22,716,751,872 B |
| recovery | 0.516s | 39,907,328 B | 41,218,048 B | 23,523 B | 22,741,991,424 B |

These are observed process and isolated run-storage measurements on the current
machine, not capacity qualification. The large process-parallel test accounts
for most integration wall time while worker process CPU and RSS in the parent
report are lower than the aggregate child workload.

## Confirmed findings and remaining limits

1. **Capacity qualification is stale for this source/workstation identity.**
   Preview returned `capacity evidence is not valid for the current
   workstation/source identity`. Search was not submitted; the production
   capacity boundary was not bypassed. Ticket 105 owns requalification.
2. **The Search artifact path was not reached.** The standalone durable GridLab
   run stored and retrieved `GridLabRunEvidence` with stable result JSON hash
   `7845da882a1f76b69a38c87cb1ce5eb6bce4a46b013b78059de02ef90b19f2bc` in the
   integration profile. This is not a Ticket 56 artifact. Smoke's result hash is
   recorded in the machine report.
3. **Production walk-forward/panel evidence was not computed.** The validation
   project binds one SOLEUR month, not the required walk-forward calendar or
   five-symbol panel. Ticket 101 split geometry was exercised separately using
   60 synthetic markers; this does not prove real-calendar evidence.
4. **Studio candidate holdout/package integration is incomplete.** Ticket 103's
   store contracts pass, but the project-scoped evaluation and package routes
   are absent. Ticket 106 follows Tickets 60 and 103.
5. **No production defect remains from the initial recovery rerun.** The first
   recovery attempt exposed two lifecycle tests coupled to workstation
   capacity and an outdated `PENDING` expectation after cancellation. Explicit
   test-only bounded admission and the existing terminal `CANCELLED` semantics
   corrected those regressions; the final lifecycle group passed. Production
   capacity behavior and financial rules were not changed.
6. **Timeout cleanup is now bounded and report-preserving.** An unprivileged
   sandbox attempt blocked Studio startup and exposed an unhandled cleanup wait.
   The runner now tries the OS-level kill fallback and writes a timeout report
   even when cleanup cannot be confirmed. Its regression tests passed after the
   three profile runs; normal profile paths are unchanged by this follow-up.

## Commands and preserved evidence

The linked worktree had no local `.venv`, so these exact commands used the base
checkout's interpreter and read-only archive. From another checkout, substitute
that checkout's virtual-environment interpreter and archive path.

```powershell
& 'C:\Users\W4TV5V8\PROJECTS\Codex\backtester\.venv\Scripts\python.exe' tools\verify_research_e2e.py --profile smoke --source-archive 'C:\Users\W4TV5V8\PROJECTS\Codex\backtester\gridlab-studio\.studio\production-archive' --report-dir .artifacts\research-e2e\final-smoke-elevated
& 'C:\Users\W4TV5V8\PROJECTS\Codex\backtester\.venv\Scripts\python.exe' tools\verify_research_e2e.py --profile integration --source-archive 'C:\Users\W4TV5V8\PROJECTS\Codex\backtester\gridlab-studio\.studio\production-archive' --report-dir .artifacts\research-e2e\final-integration-elevated
& 'C:\Users\W4TV5V8\PROJECTS\Codex\backtester\.venv\Scripts\python.exe' tools\verify_research_e2e.py --profile recovery --report-dir .artifacts\research-e2e\final-recovery-rerun
& 'C:\Users\W4TV5V8\PROJECTS\Codex\backtester\.venv\Scripts\python.exe' -m pytest gridlab-studio/tests/test_ticket104_research_e2e.py -q --basetemp .artifacts\pytest-ticket104-final
& 'C:\Users\W4TV5V8\PROJECTS\Codex\backtester\.venv\Scripts\ruff.exe' check tools/verify_research_e2e.py gridlab-studio/tests/test_ticket104_research_e2e.py gridlab-studio/tests/test_ticket64_research_job_lifecycle.py gridlab/tests/test_ticket101_development_holdout.py
```

The final focused runner tests passed (**6 passed**) and Ruff passed. The first
recovery report, failed sandbox-start attempt, and their logs remain under
`.artifacts/research-e2e/`; no run evidence was deleted. Machine-readable
summary: [ticket-104-research-e2e-readiness.json](ticket-104-research-e2e-readiness.json).

The three end-to-end profile reports bind source tree identity
`20a038c7ce7959a02814648a3770640533593786553ef83d9fcb204a82b676a8`. The
post-run timeout cleanup hardening is separately covered by the final six-test
focused run. No frontend or verification-baseline suite was changed or run.

## Recommended next work

- **Ticket 105** — Requalify bounded Search capacity against the current exact
  source/workstation identity. Do not change any admission limit.
- **Ticket 106** — After Tickets 60 and 103, connect exact candidate handoff to
  the existing atomic holdout/package store through project-scoped Studio APIs.
- A larger verified development calendar and the required panel archive are
  needed before real walk-forward/panel stages can be exercised. The one-month
  validation fixture is not a substitute.

Ticket 104 establishes validation and an honest readiness assessment; it does
not make the entire pipeline ready for candidate decisions. The feature branch
is not merged.
