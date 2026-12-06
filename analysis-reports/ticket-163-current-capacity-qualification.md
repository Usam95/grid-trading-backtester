# Ticket 163 — Capped current-source worker qualification

**Measured:** 2026-12-06T17:59:07.526592+00:00<br>
**Source revision:** `bac3c6d2407eeab2d097e290323ba66c45281bb0`<br>
**Worktree source status:** dirty because evaluation files were untracked; capacity implementation scope was clean.<br>
**Capacity source scope:** `clean` (`sha256:432897815d5632997f5fde11f1272f479fab19f7dd80273d9661bae7aaa09f0a`)

## Scope and decision

This is a report-only, workstation-specific measurement of the canonical Search worker. The current run executes the same 8 configurations once with one worker and once with two workers: 16 task attempts. A prior 16-task run consumed the other half of the authorized 32-attempt total before failing its source-identity check. Worker retries are disabled. The run does not create a durable Search job or SQLite store and does not change Search admission or worker defaults.

The workload uses Ticket 161's deterministic synthetic SOLEUR archive fixture at 1,000 one-minute bars. It measures current-source worker execution and staging cost only. It is not a production Search admission qualification, does not qualify larger ranges or trial counts, and does not establish profitability or trading authority. Fresh Search remains fail-closed.

## Measurements

| Workers | Completed trials | Wall (s) | Worker CPU (s) | Effective worker CPU cores | Conservative worker peak working set (MiB) | Staged bytes |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 2 | 8 | 49.083 | 80.609 | 1.642 | 460.1 | 649417 |
| 1 | 8 | 88.901 | 77.891 | 0.876 | 232.0 | 649417 |

The worker peak bound sums each distinct worker process's lifetime peak working set. Per-process peaks may occur at different times, so the sum is conservative; the coordinator is reported separately in JSON as an OS process high-water mark. The harness does not sample the whole process tree or background workstation activity.

Identity parity across worker counts: **passed** for 8 trials. These are fixture-bound diagnostic artifacts and are not admitted or reused as production research evidence.

## Qualification boundary

The measurement supports an observed worker-only envelope for this 16-execution fixture on the recorded workstation. It does not justify changing the worker default under the user's report-only authorization. Existing limits and the fail-closed capacity guard remain unchanged. A production Search qualification would need representative production data, durable lifecycle/storage, full process-tree headroom, and all currently declared capacity workloads.

## Verification

- The harness counts the prior 16 submitted tasks against the authorized 32-attempt maximum, allows at most 16 new tasks, and sets `max_retries=0`.
- Each completed artifact was re-read through `read_staged_artifact`; same-configuration identities were compared between one and two workers.
- The execution tool hash is recorded in JSON. Final review removed one unused import only; the reviewed harness hash is recorded separately and no trial was rerun beyond the cap.
- No economic gate, profitability, or Paper/Testnet/live authority is inferred from this fixture.
