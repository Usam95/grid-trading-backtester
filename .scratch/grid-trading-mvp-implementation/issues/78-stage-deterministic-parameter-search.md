# 78 — Stage deterministic parameter search

**What to build:** Replace lexicographic-prefix parameter enumeration with a
declared, deterministic, bounded search procedure that explores broad legal
domains, refines distinct promising neighborhoods, and runs full evidence for
finalists without opening holdout data or hiding evaluated outcomes.

**Blocked by:** 71 — Reject statically infeasible trials before replay; 75 —
Reuse preprocessing and exact trial results; 76 — Run bounded process-parallel
research search; 77 — Add a parity-proven compiled GridLab kernel.

**Status:** ready-for-agent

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

- [ ] Identical declared inputs and seed generate the same ordered staged family
      and identities across runs and worker counts.
- [ ] Meaningful domain, budget, seed, data, configuration, engine, or stage-policy
      changes alter the appropriate family identity.
- [ ] Broad exploration is space-filling rather than the first Cartesian prefix.
- [ ] Refinement selects distinct neighborhoods and records why each neighborhood
      entered or failed to enter the next stage.
- [ ] No holdout or future-derived metric influences generation or ranking.
- [ ] Every evaluated trial remains inspectable through its compact immutable
      outcome; finalists expose complete canonical evidence.
- [ ] The UI clearly distinguishes discovery evidence from final high-fidelity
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
