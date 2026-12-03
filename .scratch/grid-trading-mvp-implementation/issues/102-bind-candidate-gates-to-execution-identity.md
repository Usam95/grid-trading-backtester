# 102 — Bind candidate gates to exact execution identity

**Type:** correctness / candidate selection / evidence provenance

**System topic:** Backend-owned binding of Ticket 16/17 hard-gate evidence to each
exact Ticket 18 candidate configuration before deterministic ranking or handoff.

**What to build:** Ensure every candidate trial is eligible only when all required
walk-forward and panel/regime/adverse gates were computed for that trial's exact
configuration, development dataset, execution semantics, and evidence identity.

**Blocked by:** 101 — Isolate development evidence from the locked holdout.

**Status:** resolved

## Why this ticket exists

The legacy candidate-selection seam receives one Ticket 16 artifact and one Ticket
17 artifact, then copies their gate results into every trial. The three layers use
different configuration-identity shapes, so the selector cannot prove that the
upstream evidence belongs to the evaluated trial. The selector also traverses only
the dedicated Ticket 17 `gates` block, while breadth, concentration, adaptation,
combined stress, and invariant decisions may live elsewhere.

Missing drawdown, calendar, or completed-cycle fields may additionally default to
passing values. If reproduced, a materially different configuration can become
eligible using evidence it never produced.

## Required behaviour

- Tickets 16, 17, and 18 share one canonical execution-configuration identity
  covering every decision-relevant strategy, dataset, interval, cost, fill,
  allocation, and evidence-policy input.
- Each candidate trial references only upstream evidence whose configuration and
  development-dataset identities exactly match that trial.
- Missing, stale, mismatched, partially computed, or fixture-backed evidence fails
  closed with an explicit reason and remains visible in trial accounting.
- The complete required Ticket 17 hard-gate set is declared by the evidence
  producer and consumed by the selector; required gates cannot disappear merely
  because their presentation location differs.
- Missing numeric inputs never become passing zeros, fabricated cycles, complete
  coverage, or successful invariants.
- Only candidates passing every exact bound gate enter deterministic ranking.
- Ranking remains lexicographic and cannot compensate for a failed hard gate.

## Acceptance criteria

- [x] A focused regression first demonstrates whether two materially different
      trial configurations can receive the same upstream Ticket 16/17 gate facts
      and both become eligible.
- [x] Two configurations with different decision-relevant inputs have different
      canonical execution identities; semantically identical normalized inputs
      have the same identity.
- [x] Evidence for configuration A cannot make configuration B eligible, even if
      all reported gates in A pass.
- [x] Every required Ticket 17 decision—including breadth, regime coverage,
      concentration, adaptation safety, adverse stress, invariants, realized
      paired-cycle evidence, and computed provenance—is either consumed or causes
      an explicit missing-gate failure.
- [x] Missing final equity, drawdown, cycle provenance, calendar completeness,
      total return, or DSR fails closed without crashing selection.
- [x] Trial failures, duplicates, invalid configurations, gate failures, and
      eligible outcomes remain separately and durably accounted.
- [x] Candidate ordering, finalist rationale, trial-family identity, and DSR
      multiple-testing semantics remain deterministic after evidence binding.
- [x] Route- and service-level tests prove the active Studio path uses the same
      identity-bound selector rather than a compatibility-only implementation.

## Implementation constraints

- Prefer an evidence map keyed by canonical execution identity over positional or
  globally shared artifacts.
- The producer owns the required-gate manifest; the selector must not maintain an
  independent incomplete list.
- Do not rerun expensive evidence silently inside ranking. Durable evidence
  production and deterministic selection remain distinct steps.
- Preserve historical artifact readability while refusing weak identities for new
  candidate decisions.

## Required verification

- Run focused Ticket 16/17/18 identity, candidate-selection, provenance, trial
  accounting, and API contract tests.
- Include two-configuration positive/negative controls, missing-field cases,
  identity normalization cases, and a real reduced-scale route execution where
  materially different configurations produce materially different evidence.
- Label any fixture-only or reduced-scale evidence honestly.

## Non-goals

- Do not change parameter domains, trial budgets, DSR thresholds, hard-gate
  constants, or ranking policy.
- Do not expose the holdout or implement package admission.
- Do not claim a candidate is profitable, promotable, or authorized for trading.

## Agent, branch, commit, and completion

- Integration base: `codex/regime-aware-research-studio-migration` with Ticket 101 merged
- Feature branch: `codex/ticket-102-candidate-evidence-binding`
- Required commit message: `fix(research): bind candidate gates to execution identity`

Use only `usam.sersultanov@gmail.com` for author and committer identity. Append an
evidence-backed `## Answer` with identity examples, red/green tests, exact gate
manifest, verification, warnings, commit SHA, and merge status.

## Answer

Ticket 101 was verified resolved and merged into the integration base before this
work began. Ticket 102 is implemented on
`codex/ticket-102-candidate-evidence-binding`, based on
`5c1c4e09992a12e82e255f736131a32ce785ddb2`. Implementation commit:
`2c62054be443a45dd8ffc58b70cc66b9fd252c22` (`fix(research): bind candidate
gates to execution identity`). The implementation and resolution commits were
fast-forwarded into `codex/regime-aware-research-studio-migration` on 2026-11-30;
no merge commit was created. The integration tip after that fast-forward was
`38e899e0afae46b8c867c623a99558f6537cb57a`.

### Identity and red/green evidence

Before the fix, a focused baseline reproduction showed that materially different
grid configurations (levels 8 and 24) both became `ELIGIBLE` when given the same
Ticket 16/17 gates. After the fix, evidence bound to levels 8 makes levels 8
eligible and levels 24 `GATE_FAILED`; an identity-keyed map can qualify each only
when that exact trial has its own matching Ticket 16 and 17 artifacts. These
selector controls use explicitly labeled contract fixtures and make no economic
claim.

For the deterministic monthly `TESTUSDT` identity test, the development dataset
identity is `sha256:21877a95710812e5071da77ca2923abee8634db4af0c5e41cd0b07bc57dc56e5`.
Grid levels 8 produce
`execution-configuration/v1:sha256:d64918981c28350e513aebfa6bf468de8070454642892316479ed92df612ffcc`;
levels 24 produce
`execution-configuration/v1:sha256:9d40a129639923b822185971aef5ba0e06fbf9b2116ee9330087e31120a194dc`.
An implicit conservative fill and the semantically identical explicit
`{"mode":"conservative"}` fill normalize to the same identity. Strategy,
maker-fee, allocation, interval, and development-dataset changes each produce a
different identity.

Ticket 17's entire panel is also bound: the selector requires the five canonical
panel symbols plus the proposed symbol, verifies every development contract is
ready and development-only, and matches each contract's dataset identity to the
producer's `provenance.dataset_identities` map. Missing, extra, stale, or
mismatched panel identities fail closed.

### Producer-owned hard-gate manifests

Ticket 16 declares and the selector consumes these nine entries:

- `rolling_positive_quarters` — `summary.gates.rolling_primary.positive_quarters`
- `rolling_median_quarterly_return` — `summary.gates.rolling_primary.median_quarterly_return`
- `rolling_linked_annualized_return` — `summary.gates.rolling_primary.linked_annualized_return`
- `rolling_completed_cycles` — `summary.gates.rolling_primary.completed_cycles`
- `expanding_positive_quarters` — `summary.gates.expanding_sensitivity.positive_quarters`
- `expanding_linked_annualized_return` — `summary.gates.expanding_sensitivity.linked_annualized_return`
- `expanding_completed_cycles` — `summary.gates.expanding_sensitivity.completed_cycles`
- `finalized_cycle_provenance` — `folds`
- `computed_provenance` — `provenance`

Ticket 17 declares and the selector consumes these 17 entries:

- `panel_breadth` — `panel.breadth_rule.passed`
- `positive_regime_cells` — `gates.positive_regime_cells.passed`
- `sideways_aggregate` — `gates.sideways_aggregate.passed`
- `adverse_cells_within_risk` — `gates.adverse_cells_within_risk.passed`
- `regime_coverage_gate` — `gates.regime_coverage_complete.passed`
- `regime_coverage_complete` — `regimes.coverage_complete`
- `calendar_coverage_complete` — `regimes.calendar_coverage_complete`
- `concentration` — `concentration.passed`
- `adaptation_state_coverage` — `adaptation.states` (all five producer-declared states)
- `downtrend_no_chase` — `adaptation.downtrend_no_chase.passed`
- `uncertain_evidence_freeze` — `adaptation.uncertain_evidence_freeze.passed`
- `adverse_stress_settings` — `stress.settings` (each setting changed the path and stays within risk)
- `every_stress_path_changed` — `stress.every_setting_changed_execution_path`
- `combined_stress` — `stress.combined` (positive, within risk, no terminal stop)
- `invariants` — `invariants` (all six producer-declared invariants)
- `realized_paired_cycle_evidence` — `economics.positive_realized_paired_cycle_evidence`
- `computed_provenance` — `provenance`

The selector also requires exact Ticket 16/17 execution identities and development
dataset identities, conservative fill policy, complete Ticket 17 sections, and
candidate final equity, finite drawdown, finite total return, integer trade count,
explicit development-calendar completeness, a development-only boundary,
canonical paired-cycle provenance, and DSR at the existing `0.95` threshold.
Missing values fail closed without numeric defaults or fabricated cycles. The
existing trial accounting, duplicate handling, DSR family count, deterministic
identity, lexicographic ranking, thresholds, search domains, and read-only Studio
authority are preserved.

### Verification

- `gridlab/tests/test_ticket102_execution_identity.py` plus the Ticket 17/18
  identity-binding controls — passed. The suite includes the two-configuration
  red/green control, normalized identity variants, missing/mismatched dataset
  controls, explicit fixture/stale-manifest controls, missing numeric and cycle
  evidence cases, and a negative control for every one of the 17 Ticket 17 gates.
- `gridlab/tests/test_ticket16_walk_forward.py` — passed (6 tests).
- `gridlab/tests/test_ticket17_panel_robustness.py` — passed (46 tests), including
  the actual producer-to-selector identity and panel-dataset binding check.
- `gridlab/tests/test_ticket18_candidate_selection.py` — passed (11 tests),
  including duplicate/failure accounting and deterministic selection behavior.
- `gridlab-studio/tests/test_ticket18_candidate_selection_api.py` — passed (2
  tests). The active route rejects legacy artifacts without exact identities.
- `gridlab-studio/tests/test_ticket46_panel_robustness_jobs.py::test_ticket102_reduced_scale_panel_route_binds_different_real_configurations`
  — passed. This is a real route execution over a **fixture archive** using a
  **two-month development window and one fold**. Configurations `(levels=10,
  quote_size=20)` and `(levels=16, quote_size=35)` returned distinct identities and
  different numeric per-symbol walk-forward returns. Both reported zero positive
  realized paired-cycle value, so this run does not pass that economic gate and is
  not full-scale production evidence.
- `git diff --check` — passed before commit.

The API route checks required the approved local loopback test execution because
the restricted Windows Proactor self-pipe stalled in the default sandbox. The
successful runs used only the in-process ASGI/loopback test transport. Test output
also included existing Starlette/httpx and FastAPI lifespan deprecations, Pydantic
`schema`-field shadowing warnings, and NumPy timezone-representation warnings from
the fixture archive; none failed a test.

### Candidate posture and remaining qualification

The selector now returns no eligible candidate for unbound/legacy evidence and
does not rank candidates unless every exact bound gate passes. The reduced-scale
fixture route does not establish positive paired-cycle economics, and no
full-scale production Ticket 16/17 artifact set bound to candidate configurations
was produced here. Therefore the current posture is
`NO_ELIGIBLE_CANDIDATE`; this implementation proves fail-closed eligibility
handling, not profitability, promotion, or trading authority.
