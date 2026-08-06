# REGIMEGRID-14 — Persistence, transition gates, and regime actions

## Status

`resolved`

## Blocked by

`13-indicator-snapshot-and-classifier.md`

## Objective

Convert raw classifier states into guarded adaptation decisions.

## Required behavior

- Enter-state persistence.
- Exit-state persistence.
- Minimum epoch age.
- Post-transition cooldown.
- Minimum center movement in ATR units.
- Minimum range-width change.
- Explicit action permissions per state.

Defaults must be fail-closed:

- `TREND_DOWN`: block exposure-increasing buys and downward bound shifts.
- `UNCERTAIN`: hold current plan and block new exposure.

## Acceptance criteria

- One-bar noise does not trigger a transition when persistence is greater than one.
- State oscillation does not cause repeated transitions.
- Small changes are recorded but do not create new epochs.
- Every rejected decision includes gate outcomes.
- Actions are represented as typed decisions, not implicit conditionals scattered through order placement.

## Required tests

- Persistence and hysteresis tests.
- Minimum-age and cooldown tests.
- Material-change threshold tests.
- Regime permission tests.
- Deterministic decision-evidence tests.

## Done when

The adaptation policy can decide `HOLD`, `BLOCK_EXPOSURE`, or `REQUEST_TRANSITION` with a complete explanation.

## Answer

Implemented in `gridlab/src/gridlab/strategy/regime_transition.py` (new,
pure function, no execution/order-placement/epoch-activation code
touched). `decide_regime_transition(snapshots, ...)` consumes a history of
ticket-13 `RegimeIndicatorSnapshot`s plus current epoch age/geometry and
ticket-11's `RegimeGateConfig`/`RegimeActionPolicyConfig`, and returns a
`RegimeTransitionDecision` with a typed `RegimeDecisionOutcome`
(`HOLD`/`BLOCK_EXPOSURE`/`REQUEST_TRANSITION`), a `RegimeAction` enum for
the requested action, and a tuple of `GateEvidence` entries (one per gate:
enter persistence, exit persistence, minimum epoch age, cooldown, center
material-change, width material-change, combined material-change,
state-permissions) each carrying `passed`/`observed`/`threshold`/`reason`
— every rejection is explained with structured evidence, not a bare
boolean. Enter/exit persistence uses a run-confirmation algorithm
(`_resolve_confirmed_state`) so isolated dissenting bars do not flip the
confirmed state and oscillating states never both confirm and reconfirm
repeatedly. `TREND_DOWN` blocks exposure-increasing buys and downward
bound/center shifts, and `UNCERTAIN` restricts to `hold` only — both by
reusing the existing ticket-11 `RegimeActionPolicyConfig` defaults, not
reinventing them. No changes were made to `gridlab/src/gridlab/config/regime.py`,
`indicators/regime.py`'s classification logic, ticket 15's (not yet
implemented) epoch-activation path, or any `gridlab-studio/` file.

New tests: `gridlab/tests/test_ticket14_regime_transition.py` (12 tests)
— one-bar-noise-does-not-confirm, exact-persistence-confirms, minimum-age
blocks a valid signal, cooldown blocks a second transition, center/width
material-change boundary tests (parametrized just-below/just-above the
threshold), `TREND_DOWN` blocking both an exposure-increasing buy and a
downward bound shift, `UNCERTAIN` restricting to `hold` only, determinism
(identical input twice → identical decision and evidence), and a 20-bar
alternating-state oscillation test asserting zero transitions across
every prefix.

### Independent verification (orchestrator)

- Diff review: confined to `gridlab/src/gridlab/strategy/regime_transition.py`
  (new) and the new test file — no repeat scope creep (no
  `config/regime.py`, `indicators/regime.py`, `facade.py`,
  `data/source.py`, or `gridlab-studio/` changes); `git status --short`
  confirmed clean.
- Cross-checked `RegimeGateConfig`/`RegimeActionPolicyConfig` field names
  used against the actual ticket-11 dataclass definitions — matched
  exactly, no invented/duplicate config shape.
- `pytest gridlab/tests/test_ticket14_regime_transition.py -v` — 12/12
  passed.
- `pytest gridlab/tests/ -k "ticket11 or ticket13 or ticket14" -q` —
  37/37 passed, no regression.
- Full suite `pytest gridlab/tests/ gridlab-studio/tests/ -q` — exit code
  0 (no failures); dot/skip tally consistent with prior full runs.
