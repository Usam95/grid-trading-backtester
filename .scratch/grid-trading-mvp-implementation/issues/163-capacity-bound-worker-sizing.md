# 163 — Assess capacity-bound worker sizing

Type: performance
Status: open
Label: ready-for-human
Blocked by: representative Search workload/resource envelope beyond the authorized report-only synthetic probe (not yet qualified)

## What to build

Only after representative current Search capacity qualification, choose a bounded effective worker count and record it without bypassing admission.

## Acceptance criteria

- [ ] Only after separate current capacity qualification, choose a bounded effective worker count and record it without bypassing admission.
- [ ] A separate approved qualification measures a representative Search workload and coordinator/worker/staging CPU and memory envelope sufficient to support any worker-default decision. The capped synthetic worker probe in the Answer is diagnostic only.
- [x] Ticket 136's bounded synthetic diagnostic is not used as current Search capacity evidence or as authority to change worker defaults.
- [ ] Effective workers are backend-bounded and recorded; fail-closed admission and existing limits remain in force.
- [ ] Add focused behavior or route tests for the changed seam and record exact results; do not infer economic qualification from fixture tests.

## Boundaries

Findings: P8. Read both validation reports and the repository context/ADRs before implementation. Work only this ticket in its own feature worktree from current main after blockers resolve. Ticket 136's report is a synthetic execution diagnostic, not current capacity qualification. Production Search capacity remains fail-closed until representative current qualification defines the envelope; the capped synthetic worker probe in the Answer does not qualify production capacity.

## Completion

The main agent reviews the diff and focused verification, records limitations and an evidence-backed Answer, then integrates according to repository policy. Use only the repository-approved author/committer identity.

## Answer

The authorized report-only current-source worker qualification is recorded in [the Markdown report](../../../analysis-reports/ticket-163-current-capacity-qualification.md) and [the raw JSON measurements](../../../analysis-reports/ticket-163-current-capacity-qualification.json). It used the current `main` revision `bac3c6d2407eeab2d097e290323ba66c45281bb0`; the capacity implementation source scope was clean, while the overall worktree was dirty because the ticket, harness, and report were untracked evaluation artifacts. Ticket 136 was not used as capacity evidence.

The previous identity-mismatch run had submitted 16 tasks with retries disabled and produced no admitted artifacts. Those attempts were counted against the 32-task authorization. The corrected run kept the synthetic archive and staging outside the source tree, then completed the remaining 16 attempts: the same eight 1,000-bar SOLEUR fixture configurations at two worker counts. All 16 staged artifacts passed `read_staged_artifact` verification, and all eight same-configuration engine, execution, result, artifact, and manifest identities matched across worker counts.

- Two workers: 8/8 completed in 49.083 seconds; 80.609 worker CPU seconds; 1.642 effective worker CPU cores; 460.1 MiB conservative sum of per-worker peak working sets; 649,417 staged bytes.
- One worker: 8/8 completed in 88.901 seconds; 77.891 worker CPU seconds; 0.876 effective worker CPU cores; 232.0 MiB worker peak working set; 649,417 staged bytes.

The measurement shows a faster two-worker result for this fixture with about twice the conservative worker memory bound. It does not qualify production Search capacity: it omits durable Search lifecycle/storage and whole-process-tree sampling, and it covers only a synthetic 1,000-bar range. No production Search job was admitted, no worker default or admission guard changed, and fresh Search remains fail-closed. The result is insufficient to select a production worker default, so the ticket remains open for representative workload/resource evidence and the bounded worker decision. Any workload beyond the authorized 32 task attempts or the existing no-512-candidate direction requires separate authorization.

Focused verification: the plan-only harness reported 16 new task attempts, 16 prior attempts counted, 32 maximum total, zero retries, and no production job/default changes. A no-trial preflight built eight task definitions and confirmed the real Git source identity remained stable. The report-only execution completed 16/16 tasks with identity parity. No broader test suite or complete baseline gate was run.

At the post-integration main revision `ecc95b636f07b1d9932ffb12e9dd301d3aa6f716`, the authoritative `load_capacity_calibration()` check returned `UNQUALIFIED`: the checked-in `research-capacity-qualification.json` is measured at `1e3286e7476358e01c18317fa291c0c1c61b181d`. The canonical checkout has no local `.studio/production-archive`. The Ticket 163 report is a separate worker-only diagnostic and is not accepted by the current capacity loader. No admission change was made.
