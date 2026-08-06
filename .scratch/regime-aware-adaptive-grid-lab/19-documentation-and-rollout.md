# REGIMEGRID-19 — Documentation, experiment protocol, and rollout checklist

## Status

`resolved`

## Blocked by

`00-epic.md`

## Final completion blocked by

`16-evidence-and-replay-contract.md`, `17-analysis-and-comparison.md`, `18-tests-fixtures-and-compatibility.md`

## Objective

Document the domain, Studio workflow, agent execution protocol, evidence interpretation, and controlled rollout.

## Required documentation

- Regime-state vocabulary.
- Past-only classifier rules.
- Configuration field reference.
- 1-minute bar interpretation.
- Transition safety and inventory invariants.
- Dataset selection/readiness behavior.
- Evidence field reference.
- Existing Experiments compatibility statement.
- Research-only limitation.
- Experiment matrix and comparison methodology.
- Known limitations and follow-up work.

## Rollout checklist

- New route behind explicit opt-in.
- Existing Experiments regression suite green.
- Clean verified production replay completed.
- Incomplete dataset readiness fails closed.
- Transition evidence reviewed manually.
- Economic spacing warnings visible.
- No Paper/Testnet/live claims introduced.

## Done when

Another agent can execute the epic from the ticket package and another user can interpret the resulting evidence without relying on undocumented implementation details.

## Answer

`docs/domain/trading-engine/regime-aware-adaptive-grid-lab.md` was expanded from a
skeleton into the full required documentation: regime-state vocabulary, past-only
classifier rules, 1-minute bar interpretation, complete configuration field reference
(`RegimeIndicatorConfig`/`RegimeGateConfig`/`RegimeActionPolicyConfig`/
`RegimeAdaptationConfig`), transition safety/inventory invariants, dataset
selection/readiness behavior, full evidence field reference (`GridLabRunEvidence` and all
nested schemas including the post-18 `tight_spacing_economic_risk`/`thin_spacing_margin`
warnings), an Experiments-compatibility statement, the fixed/legacy/regime-aware experiment
matrix and comparison methodology with an explicit "does not prove live-trading behavior"
caveat, and a known-limitations section (advisory-only spacing check, the still-unused
`gridlab/canonical/` model, private-facade-helper reuse, browser-timeout sensitivity on
larger ranges).

**Independent verification (performed by me):**
- Confirmed this was documentation-only: `git status --short` shows only the one doc file
  changed — no production code, schema, route, or test touched.
- Read the full document and spot-checked every configuration default table entry
  (`ema_period=21`, `persistence_epochs=3`, `minimum_epoch_age_epochs=1`,
  `cooldown_epochs=1`, `material_change_frac=0.05`, `range_atr_multiplier=2.0`,
  `spacing_atr_multiplier=1.0`, and all five action-policy default tuples) directly against
  `gridlab/src/gridlab/config/regime.py` — every value matches the actual source exactly.
- Confirmed the two safety-critical epic invariants are both documented accurately and
  match source defaults: `TREND_DOWN` excludes `exposure_increasing_buy` by default
  (`("hold", "reduce_only_sell")`), and `UNCERTAIN` restricts to `("hold",)` by default.
- Confirmed the doc does NOT overclaim: it correctly states
  `range_high_volatility_allowed_actions` is permissive by default (same tuple as
  `range_normal`), not restrictive, unless an operator explicitly configures it more
  tightly (as ticket 18's added test does) — an easy place to have gotten this wrong by
  implying more default safety than actually exists, and the agent got it right.
- Cross-checked the rollout-checklist evidence citations against the actual `## Answer`
  sections of tickets 10-18 and the post-18 addendum; all seven checklist items are
  satisfied with real, specific, checkable evidence — none were asserted without a
  citation, and the "transition evidence reviewed manually" item correctly attributes that
  review to the orchestrator/reviewer layer rather than falsely claiming the documentation
  agent itself performed it.

**Existing Experiments impact:** none (documentation-only ticket).

**This is the final ticket in the epic's numbered sequence (10-19).** All ten tickets are
now `resolved` with evidence-backed `## Answer` sections, plus the post-18 tight-spacing
addendum. See the orchestration session's final epic sign-off for the consolidated status.
