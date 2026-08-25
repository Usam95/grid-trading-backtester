# 10. Quality requirements

**Status:** accepted cross-cutting requirements

Safety and correctness dominate convenience. Quality labels require observable
scenarios and evidence rather than assertion.

| Quality | Required outcome | Representative evidence |
| --- | --- | --- |
| Correctness | Every admitted event has one invariant-checked consequence | Unit, property, state-machine, accounting, and replay tests |
| Reliability | Failure cannot duplicate exposure or resume unsafely | Restart, fault-injection, and reconciliation cases |
| Understandability | A maintainer can trace evidence through decision, command, fill, accounting, and display | Context map, architecture views, glossary, correlations |
| Reproducibility | Promoted results bind code, configuration, dataset, rules, costs, and seeds | Manifests, fingerprints, build provenance |
| Security | Compromise impact and secret exposure are bounded | Least privilege, redaction, authorization, rotation tests |
| Operability | Material actions and failures are attributable and recoverable | Journal, incidents, alerts, restore and recovery drills |
| Performance efficiency | Safety deadlines and research throughput fit declared budgets | Benchmarks and capacity qualification |
| Change safety | Releases cannot silently alter durable evidence or promoted decisions | Versioned contracts, migrations, replay diffs, rollback |

## Highest-priority scenarios

1. Unknown venue-command outcome cannot cause duplicate exposure.
2. Restart reaches a reconciled frozen posture and never automatically resumes.
3. Exact asset conservation remains explainable across partial fills and fees.
4. Materially different research configurations produce materially different
   evidence where the domain requires it.
5. The browser cannot turn stale or incomplete backend evidence into readiness
   or trading authority.

The complete quality contract remains in
`analysis/architecture-quality-requirements.md`.
