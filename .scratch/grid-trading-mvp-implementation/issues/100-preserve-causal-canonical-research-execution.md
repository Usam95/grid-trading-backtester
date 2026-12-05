# 100 — Preserve causal canonical research execution

**Type:** correctness / canonical replay / research integrity

**System topic:** Candle-level execution causality shared by walk-forward,
panel-robustness, adverse-execution, and sealed-holdout research runs.

**What to build:** Ensure conservative canonical replay never creates an order
from a candle and fills that order using information from the same candle, and
ensure every adverse-execution candle remains a valid OHLC observation whose
fill behavior is genuinely no more favorable than the declared baseline.

**Blocked by:** Owner approval for the CR-08 controlled economic-impact
comparison (AC7).

**Status:** ready-for-human

## Why this ticket exists

An external source review identified two causal-execution hypotheses that affect
every later evidence layer:

- the initial grid ladder may be derived from the first candle's close but marked
  old enough to fill against that same candle's high/low range in conservative
  mode; and
- the latency/combined adverse transform may compress high/low around close
  without constraining open, allowing gap handling to fill outside the transformed
  range at a more favorable price.

The review could not establish the configured default fill mode, compiled-matcher
eligibility rule, or exact indicator snapshot boundary. Those facts must be
resolved from the current code and captured in tests before selecting a repair.

## Required behaviour

- In conservative execution, a non-bootstrap order derived from candle `n` is
  first eligible on a later candle; initial grid construction does not receive a
  special same-candle exemption.
- Bootstrap acquisition remains explicitly separate and retains its declared
  open-price semantics.
- Optimistic execution remains intentionally distinguishable and cannot be used
  accidentally by an evidence path that declares conservative semantics.
- Reference and compiled execution enforce the same order-creation eligibility,
  fill ordering, and accounting boundary.
- Every transformed candle satisfies `low <= open, close <= high` and preserves a
  deterministic declared transformation identity.
- Latency and combined stresses cannot obtain a better fill merely because an
  unchanged open lies outside their transformed range.
- Indicator/classifier snapshots used for a decision contain only information
  permitted at that decision boundary.

## Acceptance criteria

- [x] A focused regression first proves or disproves that an initial seed order
      derived from candle zero can fill on candle zero in conservative mode.
- [x] A focused regression first proves or disproves that the latency transform
      can emit an open outside its transformed high/low range and obtain a more
      favorable gap fill.
- [x] The default and effective fill mode of every Ticket 16, 17, 18, and 20
      research entry point is explicit and recorded in evidence identity.
- [x] Reference and compiled matchers pass identical next-candle-eligibility
      cases for initial, ordinary, stop, cancel/replace, and terminal orders.
- [x] Conservative replay passes a property test that no non-bootstrap fill
      predates the first candle on which its order is eligible.
- [x] Adverse transforms pass deterministic and generated OHLC-invariant tests,
      including gap-up, gap-down, flat, and extreme-range candles.
- [ ] A controlled comparison records any change to fills, ledger fingerprints,
      accounting, and downstream evidence caused by the correction; changed
      economics are reported, not normalized away.
- [x] Existing inventory, fee, paired-rung, terminal-disposal, and deterministic
      replay invariants remain valid.

## Implementation constraints

- Reproduce both hypotheses before changing execution code.
- Establish one shared eligibility rule rather than patching each research caller.
- Do not redefine conservative mode to preserve historical outputs.
- If compiled and reference behavior differ, fail closed until parity is restored.
- Do not weaken stress settings or gate thresholds to recover a previous verdict.

## Required verification

- Run the smallest engine/fill/adverse-execution modules that exercise the two
  red tests, then the directly affected Ticket 16/17/19 parity tests.
- Include a reference-versus-compiled differential check for the corrected
  eligibility seam.
- Record whether historical Ticket 17 evidence is invalidated and requires a
  later full-scale re-run; do not perform that expensive run in this ticket
  unless its acceptance criteria explicitly require it after diagnosis.

## Non-goals

- Do not change search generation, gate constants, candidate ranking, or holdout
  consumption.
- Do not optimize execution performance.
- Do not add Paper, Testnet, live, or real-funds authority.

## Agent, branch, commit, and completion

- Integration base: `codex/regime-aware-research-studio-migration`
- Feature branch: `codex/ticket-100-causal-research-execution`
- Required commit message: `fix(engine): preserve causal research execution`

Use only `usam.sersultanov@gmail.com` for author and committer identity. Append an
evidence-backed `## Answer` with the red/green reproductions, parity evidence,
economic impact, exact tests, warnings, commit SHA, and merge status.

## Answer

Implemented on `codex/ticket-100-causal-research-execution`, branched from
`codex/regime-aware-research-studio-migration` at `7cb5718` (which contains
Ticket 99). The initial red regressions confirmed both defects: the conservative
seed fill occurred at bar 0, and latency/combined candles had `open=90` below
their transformed `low=95`, letting a buy limit fill at 90 outside the
transformed range. The compiled and reference eligibility predicates already
applied the same creation-bar gate only in conservative mode; optimistic mode
intentionally has no same-bar age gate. The defect was the seed's
`created_bar=-1` marker, which made the conservative matcher treat the
candle-zero order as old enough.

The shared engine now marks on-start resting orders as created on bar 0. In
conservative mode they first match on bar 1; optimistic matching is unchanged.
A direct on-start regression verifies the optimistic candle-zero fill, and a
compiled/reference parity case covers the same behavior. Bootstrap remains a
separate bar-0 open-price acquisition. Per conservative
candle, the engine matches eligible resting orders and checks liquidation, then
hands the strategy its post-fill account and fill snapshot, applies returned
orders and immediate actions, and records close equity after accounting. The
optimistic branch observes and acts before same-bar matching. `on_finish`
terminal flatten remains a direct close-price action after the candle loop.
Regime indicator snapshots remain causal: snapshot `t` is selected by bar index
and prefix-invariance/no-lookahead regressions passed; Ticket 17's monthly labels
use history strictly before the labelled month.

Latency and combined transforms now clamp the unchanged open into the compressed
range. For the controlled buy-gap example, baseline and the old invalid transform
filled at 90; the corrected transformed candle had open/low 95 and filled at 95.
The adverse transform identity records its schema, parameters, source-record
identity, transformed-record identity, and stressed execution configuration.
Tickets 16, 17, and 18 now resolve omitted mode explicitly to conservative,
reject optimistic mode, and bind the policy in their artifact/trial identity.
Ticket 18 fails closed when upstream fill-mode declarations are missing. Ticket
20 binds conservative mode in its freeze and bundle identity, requires each path
to declare its effective mode, and blocks mismatches.

The controlled old/new engine replay used a candle-zero-only touch at 95. Before
the fix it recorded one limit fill at bar 0, final equity 1005, fees 0, and final
base holdings 1.0, with economic fingerprint
`sha256:8f92f2e3b1105ec7282d4dd8d5e20fb148647ffbafff8b600e12831766be5954`.
After the fix it recorded no fills, final equity 1000, fees 0, and base holdings
0, with fingerprint
`sha256:eebb4d6cce7ac85661c2824d2ae136d0e3dd120aad62037920d0ac95877e7c56`.
These changed economics were retained. Historical Ticket 17 results depend on
the old fill eligibility and adverse candle transform, so they are invalidated
and need a later full-scale rerun before reuse; that replay was not performed in
this ticket.

Verification passed:

- Red-first focused regressions failed before the fix on candle-zero seed
  eligibility, invalid latency/combined gap fills, and missing/contradictory
  research fill-mode declarations.
- `pytest gridlab/tests/test_engine.py gridlab/tests/test_execution.py gridlab/tests/test_ticket16_walk_forward.py gridlab/tests/test_ticket18_candidate_selection.py gridlab/tests/test_ticket20_holdout_package.py -q` — 54 passed.
- `pytest gridlab/tests/test_ticket77_compiled_kernel.py -q` — 10 passed; the compiled kernel and reference matcher had identical fills, order eligibility, accounting, equity, and economic fingerprint for the initial, ordinary, stop, cancel/replace, immediate-market, bootstrap, and terminal cases.
- Final optimistic eligibility recheck: `python -m pytest gridlab/tests/test_engine.py gridlab/tests/test_ticket77_compiled_kernel.py --durations=5` — exit 0, 26 passed in 3.01 s, including on-start same-candle optimistic eligibility and reference/compiled parity. Slowest cases: Ticket 77 golden replay parity (2.17 s), generated differential corpus (0.15 s), regime decision ownership (0.04 s), grid accounting/fee asset parity (0.02 s), and order-lifecycle/terminal parity (0.01 s).
- `pytest gridlab/tests/test_ticket19_event_replay.py -q` — 23 passed.
- Focused Ticket 17 adverse/OHLC/identity/mode tests — 8 passed; Ticket 17 past-only label and Ticket 13 regime snapshot no-lookahead tests — 4 passed.
- `ruff check` on all changed Python files — all checks passed.

One exploratory test selection accidentally included the fixture-backed Ticket 17
stress-assumption assertion and was interrupted with Ctrl-C (runner exit code 1);
it is not counted as a clean full-panel verification. The later focused Ticket
17 regressions passed. No full-scale Ticket 17 replay is claimed.

Commit: `ea4925e` (`fix(engine): preserve causal research execution`). Both Git
author and committer identities were verified as `usam.sersultanov@gmail.com`.
The commit is not merged or pushed; the integration branch remains at `7cb5718`.
Ticket 101's only blocker is Ticket 100, so it is now unblocked by the issue
tracker convention. No holdout slicing or candidate binding was started.

## Follow-up update — 2026-12-05

The owner selected **D1**, retaining the engine's existing `conservative` fill
defaults: resting-order touch fills count, resting limits may receive a
favorable gap-open improvement, and participation is uncapped unless configured.
This remains distinct from `conservative_fill_assumptions()`, which requires
strict penetration, disallows favorable gap improvement, and applies its
declared 5% eligible-volume fraction. The mode names do not make those contracts
interchangeable.

Ticket 127 adds directional stop-market gap-open references and Ticket 128 adds
venue-step floor/residual behavior. Research execution identity now records the
combined policy as
`gridlab-engine-conservative-d1-t119-t127-t128/v1`. AC3 identity completion is
implemented: omitted/default fill settings normalize to the effective engine
configuration, and the declared semantics version and selected policy are part
of execution identity. Follow-up implementation commits are `873bf9b` and
`26e619e`; focused identity regressions are in
`gridlab/tests/test_ticket100_execution_identity.py`.

AC7 remains unchecked. Its controlled old/new economic-impact comparison is a
separate CR-08 campaign and awaits owner approval; no campaign or locked-holdout
evaluation is claimed here. Historical Ticket 17 evidence remains invalidated
as recorded in the historical Answer above. Ticket 100 is therefore ready for
human review, not wholly complete.
