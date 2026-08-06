# REGIMEGRID-11 — Typed regime-aware configuration contract

## Status

`resolved`

## Blocked by

`00-epic.md`

## Can run in parallel with

`10`, `19` documentation skeleton

## Objective

Define the versioned engine/backend/frontend configuration contract for regime-aware adaptive grids without changing legacy configuration semantics.

## Required configuration

- Adaptation mode: fixed, legacy price-drift, regime-aware.
- Range policy and separate range/spacing ATR multipliers.
- EMA, RSI, ADX, ATR, and volatility parameters.
- Persistence, minimum epoch age, cooldown, and material-change gates.
- Regime action policy.
- Configuration schema/version identity.

## Acceptance criteria

- Valid configurations round-trip through backend schemas and generated frontend types.
- Invalid combinations fail closed with actionable errors.
- Legacy payloads remain accepted with their existing meaning.
- Effective defaults are returned explicitly.
- Configuration identity is deterministic.
- No financial calculation is moved to the frontend.

## Required tests

- Pydantic/model validation tests.
- Cross-field constraint tests.
- Legacy compatibility tests.
- Configuration fingerprint determinism tests.

## Done when

All later tickets can depend on one typed, versioned configuration rather than passing unstructured dictionaries between layers.

## Answer

Added `gridlab/src/gridlab/config/regime.py` with frozen-dataclass
`RegimeIndicatorConfig`, `RegimeGateConfig`, `RegimeActionPolicyConfig`, and
`RegimeAdaptationConfig` (versioned `schema_version` on every block, plus a
deterministic `fingerprint` via `gridlab.canonical._identity.content_identity`).
`GridConfig` gained `adaptation_mode` (`fixed | legacy_price_drift |
regime_aware`) and an optional `regime` field, plus its own `fingerprint`
property. `_resolved_adaptation_mode()` maps legacy `adaptive=True`/`False`
payloads (no `adaptation_mode`) to the same `legacy_price_drift`/`fixed`
validation path as before — existing `GridConfig`/`GridSpec` semantics and
defaults are unchanged, proven by
`test_legacy_grid_config_payload_still_behaves_like_before`. Mirrored the
contract as new optional Pydantic blocks (`RegimeSpec` + nested
`RegimeIndicatorSpec`/`RegimeGateSpec`/`RegimeActionPolicySpec`) in
`gridlab-studio/backend/schemas.py` using the existing all-optional /
`exclude_none` convention, and exposed effective regime defaults through
`/api/studio/configuration` (`regime_defaults`, `adaptation_modes`).
`RegimeActionPolicyConfig` defaults `trend_down_allowed_actions` to
`(hold, reduce_only_sell)` (blocks exposure-increasing buys) and
`uncertain_allowed_actions` to `(hold,)` (fail-closed), asserted directly by
`test_regime_action_policy_defaults_are_fail_closed`.

Verified independently by the orchestrator (Sonnet 5): `git diff` reviewed in
full for `models.py`, `regime.py`, `__init__.py`, `app.py`, `schemas.py`;
focused suite `gridlab/tests -k "regime or ticket11"` (20 passed) and
`gridlab-studio/tests -k "regime or ticket11"` re-run clean; full
`gridlab/tests gridlab-studio/tests` suite re-run in full (all dots, 2 skips,
0 failures/errors) — confirms no Experiments regression. Fingerprint
determinism cross-checked via `test_configuration_fingerprint_is_deterministic_across_processes`
(spawns a fresh subprocess, compares hash). No frontend financial calculation
introduced; `openapi.json`/`schema.d.ts` were regenerated from the new backend
schemas only.

**Scope-creep correction:** the implementer's diff also included REGIMEGRID-13
scope (`gridlab/src/gridlab/indicators/regime.py`, its `__init__.py` export,
`gridlab/tests/test_ticket13_regime_snapshot.py`, and wiring into
`gridlab/src/gridlab/api/facade.py` / `gridlab/src/gridlab/data/source.py`),
plus unrequested documentation artifacts (`docs/learning/`,
`learning-records/`, `lessons/0007-regime-aware-reset-gates.html`,
`reference/regime-aware-reset-gates.html`, `assets/adaptive-gates.js`) not
required by this ticket or any AGENTS.md convention. The orchestrator reverted
all of these (verified no ticket-11 file referenced them) and re-ran the full
`gridlab/tests gridlab-studio/tests` suite twice more, confirming REGIMEGRID-11
stands independently with zero regressions. The classifier itself remains
unimplemented; REGIMEGRID-13 is still open and must be assigned and
implemented from a clean, correctly-scoped brief.
