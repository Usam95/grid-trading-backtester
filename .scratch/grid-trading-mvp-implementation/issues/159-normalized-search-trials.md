# 159 — Normalize durable Search trial status

Type: performance
Status: resolved
Label: ready-for-agent
Blocked by: None

## What to build

If a ticket-specific ledger-size measurement shows whole-summary rewrites are material, per-trial durable rows avoid them while preserving legacy resume, cancel and artifact reads.

## Acceptance criteria

- [x] If measured ledger cost warrants it, per-trial durable rows avoid whole-summary rewrites and preserve legacy resume, cancel and artifact reads.
- [x] Claiming and sealing a trial update bounded per-trial state instead of serializing the full trial ledger.
- [x] Legacy jobs remain readable; interruption, cancellation, reuse, and artifact identity behavior are covered.
- [x] Before changing production storage, measure claim/seal write cost at increasing synthetic ledger sizes and establish whether a single-trial update rewrites or serializes the whole job summary.
- [x] Add focused behavior or route tests for the changed seam and record exact results; do not infer economic qualification from fixture tests.

## Measurement gate

Ticket 136's temporary store probe measured one job and one trial; it did not
measure how claim/seal cost grows with ledger size or whether updates rewrite a
large summary. Before implementation, write
`analysis-reports/ticket-159-trial-ledger-write-evaluation.md` using bounded
synthetic ledgers at increasing sizes. Report serialization bytes, DML writes,
transaction count and duration for one-trial claim/seal, total database growth,
and the behavior of legacy read, resume, cancellation, reuse, and artifact
identity paths. If updates are already bounded or the measured cost is not
material, defer schema changes. Ticket 136's tracker status is not a dependency
for this diagnostic step.

## Boundaries

Findings: P4. Read both validation reports and the repository context/ADRs before implementation. Work only this ticket in its own feature worktree from current main after blockers resolve. Production Search capacity remains fail-closed; diagnostic Ticket 136 is separate.

## Completion

The main agent reviews the diff and focused verification, records limitations and an evidence-backed Answer, then integrates according to repository policy. Use only the repository-approved author/committer identity.

## Answer

Ticket 136's report does not measure ledger-size scaling, so it was insufficient
for this decision. Ticket 159's synthetic evaluation found that baseline
one-trial claims rewrote 4 KB, 66 KB, and 508 KB summaries at 1, 64, and 512
trials; embedded sealing rewrote up to 1.53 MB of DML SQL. After the change,
one-trial claim/seal DML stays bounded at 4.3–4.4 KB for claims and 6.7 KB for
embedded seals, with no full summary or job-payload write. Artifact sealing
retains its fixed artifact-publication writes. See [Ticket 159 evaluation](../../../analysis-reports/ticket-159-trial-ledger-write-evaluation.md).

Added the normalized per-job/per-ordinal trial ledger and retained summary and
payload fallback for legacy records. A durable expected trial count lets
status, bounded Results reads, and inventory readers reject missing or partial
normalized rows. Focused Ticket 159 regression tests passed (5); selected
lifecycle, cancellation, artifact, embedded migration, startup, progress, and
inventory compatibility tests exited successfully. Ruff passed. The Ticket 75
overlapping-plan fixture also fails on unchanged `main` because its generated
synthetic plan is invalid before ledger execution; the passing restart/cache-hit
artifact test covers reuse.
Measurements and tests are synthetic and do not qualify production Search
capacity or economic outcomes. Fresh Search remains fail-closed.
