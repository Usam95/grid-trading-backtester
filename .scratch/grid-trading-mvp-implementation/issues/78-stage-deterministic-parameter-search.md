# 78 — Stage deterministic parameter search

**What to build:** Replace lexicographic-prefix parameter enumeration with a
declared, deterministic, bounded search procedure that explores broad legal
domains, refines distinct promising neighborhoods, and runs full evidence for
finalists without opening holdout data or hiding evaluated outcomes.

**Blocked by:** 71 — Reject statically infeasible trials before replay; 75 —
Reuse preprocessing and exact trial results; 76 — Run bounded process-parallel
research search; 77 — Add a parity-proven compiled GridLab kernel.

**Status:** resolved

## Required behaviour

- Define versioned deterministic stages: static admission, broad space-filling
  exploration, distinct-neighborhood selection, local refinement, and
  high-fidelity finalist replay.
- Declare seed, budgets, legal domains, mappings, stage boundaries, fidelity,
  ranking inputs, and deduplication policy before execution.
- Keep candidate hard gates ahead of return comparison and retain plateau
  evidence rather than selecting only an isolated maximum.
- Preserve an immutable compact outcome for every evaluated, reused, rejected,
  failed, duplicate, and cancelled trial.
- Preserve full canonical evidence for finalists and enough identified evidence
  to audit every earlier-stage decision.
- Keep holdout/future data sealed throughout generation, refinement, and ranking.
- Present stage progress, consumed/remaining budget, throughput, ETA confidence,
  and finalist rationale in Research Studio V2.
- Keep exact selected-configuration execution available.

## Acceptance criteria

- [x] Identical declared inputs and seed generate the same ordered staged family
      and identities across runs and worker counts.
- [x] Meaningful domain, budget, seed, data, configuration, engine, or stage-policy
      changes alter the appropriate family identity.
- [x] Broad exploration is space-filling rather than the first Cartesian prefix.
- [x] Refinement selects distinct neighborhoods and records why each neighborhood
      entered or failed to enter the next stage.
- [x] No holdout or future-derived metric influences generation or ranking.
- [x] Every evaluated trial remains inspectable through its compact immutable
      outcome; finalists expose complete canonical evidence.
- [x] The UI clearly distinguishes discovery evidence from final high-fidelity
      and later qualification evidence.

## Required verification

- Add deterministic-generation tests across seeds, budgets, domain orderings,
  worker counts, interruption, and resume.
- Add anti-leakage tests proving holdout data cannot enter the planner.
- Add synthetic objective tests showing broad coverage, neighborhood diversity,
  plateau retention, and stable finalist selection.
- Execute a bounded real-engine staged family and report trial counts, cache
  reuse, stage timings, finalist identities, and evidence levels.
- Run focused planner, durable-job, artifact, parallel-search, Results, and V2 UI
  tests.

## Non-goals

- Do not claim Bayesian optimality or profitability.
- Do not make the browser an optimizer.
- Do not silently downsample strict replay or reinterpret fidelity.
- Do not open candidate promotion holdout or Paper authority.

## Agent, branch, and completion

Luna may implement bounded planner, schemas, and UI mechanics. The main agent
must own anti-leakage, ranking/gate semantics, identity, and final acceptance.

- Integration base: `codex/regime-aware-research-studio-migration` with Tickets 71, 75, 76, and 77 merged
- Feature branch: `codex/ticket-78-staged-parameter-search`
- Required commit message: `feat(research): stage deterministic parameter search`

Use the required personal Git identity. Append an evidence-backed `## Answer`
with deterministic-family proof, anti-leakage results, real-family measurements,
tests, commit SHA, merge state, warnings, and remaining risks.

## Answer

Implemented the declared deterministic staged-search workflow on
`codex/ticket-78-staged-parameter-search`. The backend now declares and binds a
versioned static-admission, seeded scrambled-Sobol broad exploration,
hard-gated distinct-neighborhood selection, bounded local refinement, and
finalist-evidence freeze policy. It normalizes legal domains before generation,
includes seed/budget/domain/data/configuration/engine/stage-policy inputs in the
family identity, ranks only computed development evidence after hard gates, and
never reads holdout/future fields. Duplicate, rejected, failed, cancelled,
executed, and reused trials retain compact immutable ledger outcomes; complete
canonical artifact partitions remain addressable for finalist evidence and
earlier outcomes remain auditable.

- Deterministic proof: planner tests cover seed changes, budget/data changes,
  domain-order invariance, worker-count invariance, interruption/resume, and
  non-prefix broad coverage. Synthetic tests cover distinct neighborhoods,
  plateau support, stable hard-gated ranking, and correctness-failure
  disqualification. Holdout metrics are explicitly ignored by ranking.
- Real bounded family: a one-day SOLEUR fixture exercised 7 staged trial
  records, 5 canonical executions, 2 refinement/duplicate outcomes, and a
  second identical family reused 5 durable trial artifacts. The final stage
  was `FINALIST_REPLAY`; no finalist was fabricated because the bounded family
  did not meet the 24-neighbor plateau gate. Evidence levels were `discovery`
  and `refinement`; holdout remained sealed in both jobs.
- Verification: Ticket 78 tests passed (8); the focused Ticket 56/66/73/75/76
  /57 backend regression set passed; the focused Research Studio V2 component
  suite passed (17); V2 typecheck, OpenAPI export, contract generation, Ruff,
  and `git diff --check` passed. The requested predecessor merge history is
  present: Ticket 71 `fbb1c56`, Ticket 75 `4e5a672`, Ticket 76 `0653d7c`, and
  Ticket 77 `723e8f1` are merged into the declared integration base.
- Commit and merge state: the required implementation commit is
  `dca91d7814c6a6b0f3cfa7927c08283256d4cc77`
  (`feat(research): stage deterministic parameter search`), authored and
  committed as `usam.sersultanov@gmail.com`. The required `--no-ff` merge into
  `codex/regime-aware-research-studio-migration` is the final integration step;
  its SHA is recorded in the final handoff.
- Warning/risk: this is bounded development search evidence only. It does not
  open promotion holdout data, grant Paper/Testnet/live authority, or claim
  profitability/Bayesian optimality. The legacy typed frontend still has an
  unrelated pre-existing `GridLabBlockedPostureInterval` export error; the
  complete repository baseline was not rerun because the ticket required
  focused verification.
