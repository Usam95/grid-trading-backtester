# Regime-aware Research Studio migration map

## Destination

Replace the fragmented Research navigation with one backend-connected workflow:

`Data -> Research -> Results -> Candidates -> later Qualification`

The primary strategy is the regime-aware adaptive grid. Fixed and legacy
price-drift grids remain available only as explicitly labelled benchmarks. The
browser renders typed backend facts; it does not calculate financial metrics,
infer dataset readiness, reconstruct fills, rank candidates, or grant online
authority.

## Product decisions carried into every ticket

- Keep `gridlab` and the FastAPI research services authoritative for strategy
  semantics, accounting, execution, data identity, validation, metrics,
  evidence, gates, and ranking.
- Reuse the existing durable Studio job/store boundaries. Do not introduce a
  second job store or a browser-owned long-running task.
- Preserve exact dataset, range, configuration, engine/build, cost, allocation,
  seed, search-family, job, run, and artifact identities wherever applicable.
- One research project connects data selection, regime-aware configuration,
  benchmark policy, search definition, jobs, results, and candidate decision.
- Recommended defaults and derived consequences come from the backend. The UI
  may explain them but may not invent or silently change them.
- Static and legacy price-drift configurations are diagnostic benchmarks, not
  primary candidate families. The previously audited drift-adaptive result is
  preserved as a benchmark artifact with its real inputs and outcome, never
  mislabelled as regime-aware.
- Research remains separate from Operations. Candidate handoff does not start a
  Production-Data Paper Run, Testnet Run, or live trading.
- Migrate by additive vertical slices. Keep the current routes usable until the
  final parity ticket proves their replacements.

## Execution guidance

- Start a fresh agent session for one ticket, read the repository `AGENTS.md`,
  this map, the complete ticket, the context map, and the relevant domain and
  operator documentation before editing.
- Claim only a ticket whose blockers are resolved. Preserve unrelated working
  tree changes.
- Use a focused red/green loop at the backend/frontend contract seam and run the
  narrowest proportional final verification.
- On completion, set the ticket to resolved and append an evidence-backed
  `Answer` with files changed, exact verification commands/results, warnings,
  and remaining risks.

## Dependency graph

```text
01 Research project spine
 |\
 | +--> 03 Regime-aware configuration --+
 +----> 02 Data binding -----------------+--> 04 Benchmarks --> 05 Search
                                                        \          |
                                                         \         v
                                                          +----> 06 Results
                                                                  |     \
                                                                  v      v
                                                           07 Explorer  08 Evidence
                                                                       |
                                                                       v
                                                               09 Candidate handoff

02 through 09 -------------------------------------------------> 10 Migration parity
```

## Tickets

- [01 — Establish the Research project spine](issues/01-establish-research-project-spine.md)
- [02 — Bind Data selections to Research projects](issues/02-bind-data-selection-to-project.md)
- [03 — Deliver guided regime-aware configuration](issues/03-guided-regime-aware-configuration.md)
- [04 — Store and reuse identified benchmark results](issues/04-stored-benchmark-registry.md)
- [05 — Configure and execute durable parameter search](issues/05-durable-parameter-search.md)
- [06 — Consolidate completed work in Results](issues/06-unified-results-workspace.md)
- [07 — Add the interactive grid and trade evidence explorer](issues/07-grid-trade-evidence-explorer.md)
- [08 — Integrate comparison, robustness, and audit evidence](issues/08-comparison-robustness-evidence.md)
- [09 — Record candidate decisions and prepare handoff](issues/09-candidate-decision-handoff.md)
- [10 — Prove parity and retire replaced Research routes](issues/10-migration-parity-retirement.md)

## Frontier

Ticket 01 can start immediately. After it resolves, Tickets 02 and 03 may run in
parallel in separate sessions. All later tickets must respect the blocking edges
declared in their files.

