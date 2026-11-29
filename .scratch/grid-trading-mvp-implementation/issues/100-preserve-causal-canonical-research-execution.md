# 100 — Preserve causal canonical research execution

**Type:** correctness / canonical replay / research integrity

**System topic:** Candle-level execution causality shared by walk-forward,
panel-robustness, adverse-execution, and sealed-holdout research runs.

**What to build:** Ensure conservative canonical replay never creates an order
from a candle and fills that order using information from the same candle, and
ensure every adverse-execution candle remains a valid OHLC observation whose
fill behavior is genuinely no more favorable than the declared baseline.

**Blocked by:** None — can start immediately.

**Status:** claimed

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

- [ ] A focused regression first proves or disproves that an initial seed order
      derived from candle zero can fill on candle zero in conservative mode.
- [ ] A focused regression first proves or disproves that the latency transform
      can emit an open outside its transformed high/low range and obtain a more
      favorable gap fill.
- [ ] The default and effective fill mode of every Ticket 16, 17, 18, and 20
      research entry point is explicit and recorded in evidence identity.
- [ ] Reference and compiled matchers pass identical next-candle-eligibility
      cases for initial, ordinary, stop, cancel/replace, and terminal orders.
- [ ] Conservative replay passes a property test that no non-bootstrap fill
      predates the first candle on which its order is eligible.
- [ ] Adverse transforms pass deterministic and generated OHLC-invariant tests,
      including gap-up, gap-down, flat, and extreme-range candles.
- [ ] A controlled comparison records any change to fills, ledger fingerprints,
      accounting, and downstream evidence caused by the correction; changed
      economics are reported, not normalized away.
- [ ] Existing inventory, fee, paired-rung, terminal-disposal, and deterministic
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
