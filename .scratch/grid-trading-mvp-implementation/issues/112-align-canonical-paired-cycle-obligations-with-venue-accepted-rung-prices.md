# 112 — Align canonical paired-cycle obligations with venue-accepted rung prices

**Type:** correctness / venue quantization / paired-cycle provenance

**System topic:** One venue-valid grid-price representation shared by strategy
intents, accepted execution orders, and canonical paired-cycle accounting.

**What to build:** Fix the demonstrated gap in which the strategy and canonical
accounting retain an unquantized planned paired rung while accepted orders use
the venue-quantized price. Preserve exact identity and contract checks so the
corrected plan yields computed cycle evidence only when the accepted order
actually matches its paired obligation.

**Blocked by:** None. Ticket 59 remains resolved; the investigation and
three-candle reproduction are persisted in
analysis-reports/ticket-59-follow-up-paired-cycle-provenance.md and
analysis-reports/ticket-59-paired-cycle-price-binding-repro.py.

**Ticket 58 dependency:** the canonical paired-price correction is integrated
into `codex/regime-aware-research-studio-migration` at merge commit
`095d9c8f7108b1c950557599f0376d97901f5e64` and no longer blocks Ticket 58.
Ticket 58 owns truthful presentation of unavailable paired-cycle evidence,
including `unbound_paired_order_obligation` and
`partial_grid_fills_are_not_supported`.

**Status:** resolved

## Evidence and source boundary

Two real bounded Ticket 59 Search results had run-level computed provenance
while their paired_cycles sections were unavailable with
accepted_paired_order_contract_mismatch. Exact trial replays isolated
paired_price as the only mismatching field; rung, quantity, and epoch
identities matched. The comparison correctly excluded these results.

Relevant source paths:

- gridlab/src/gridlab/strategy/grid.py:429 attaches planned rung and paired
  prices to grid intents.
- gridlab/src/gridlab/engine/engine.py:315-325 applies enabled venue filters
  to the accepted order.
- gridlab/src/gridlab/execution/exchange_rules.py:49-80 owns the existing
  ExchangeQuantizer.
- gridlab/src/gridlab/engine/projection_accounting.py:123-125 compares the
  accepted order price with the exact canonical paired obligation.
- Ticket 11 plan admission and ExchangeQuantizer are the existing mechanisms
  to inspect and reuse.

The exact comparison is a safety and evidence contract. Do not replace it with
approximate equality, tolerance comparisons, or silent price substitution.

## Required implementation

- Establish one authoritative venue-valid rung representation consumed
  consistently by strategy order intents, execution, and canonical accounting.
- Reuse Ticket 11 plan-admission and ExchangeQuantizer behavior. Do not add a
  second independent price-rounding implementation.
- Preserve exact rung identity, grid-plan epoch identity, paired-obligation
  identity, and accepted order identity through normalization and execution.
- Preserve side-specific venue rounding semantics, Decimal and monetary
  precision, price and quantity filters, minimum-notional requirements, and
  positive grid economics after fees and applicable execution costs.
- Reject normalized plans that collapse distinct rung identities, invalidate
  price ordering, or fail venue/economic constraints. Do not silently remap
  identities after a collapse.
- Preserve the current fail-closed outcome for a deliberately incorrect
  accepted paired price or any other real contract mismatch.
- Keep unavailable cycle evidence distinct from a computed cycle count of zero.

## Acceptance criteria

- [x] A test-first regression uses the persisted three-candle case and fails
  before the correction with exchange rules enabled.
- [x] Tick-aligned and tick-unaligned plans are covered, with exchange rules
  both enabled and disabled.
- [x] The corrected representation is used by strategy intents, accepted
  orders, and canonical paired-cycle obligations.
- [x] Deliberately incorrect accepted paired prices still make cycle evidence
  unavailable with a specific mismatch reason.
- [x] Normalization that collapses adjacent rung identities, reverses price
  ordering, or invalidates price/quantity/minimum-notional constraints is
  rejected before execution.
- [x] The formerly failing three-candle case produces the correct canonical
  completed-cycle count and realized paired-cycle economics.
- [x] Tests cover native-asset fees, quote-asset accounting, and reconciliation
  between cycle evidence and the canonical fill/order ledger.
- [x] Reference and compiled execution paths produce equivalent evidence with
  exchange rules enabled.
- [x] Existing epoch-transition, cancellation, and terminal-disposal behavior
  remains covered and unchanged where the venue-valid plan is already valid.
- [x] Tests distinguish a computed zero cycle count from unavailable cycle
  evidence.

## Bounded production verification

Run only after implementation tests pass, the implementation commit exists, and
the source tree is clean. The existing Search artifacts were blocked from
Compare both by unavailable paired-cycle evidence and dirty-source provenance.
The verification must address both causes.

- Use the same previously verified pre-holdout production data and effective
  candidate configurations where feasible. The historical Search was BTCEUR
  [2025-06-01, 2025-07-01) with grid.levels 8 and 10; its exact identities and
  result IDs are in the investigation report.
- Do not read, replay, or expose any holdout value. Produce new immutable
  execution and result identities under the corrected clean committed source.
  Leave historical artifacts unchanged.
- Demonstrate computed canonical paired-cycle evidence, clean-source
  provenance, exact result/artifact identities, and truthful Results
  presentation.
- Demonstrate at least one backend-declared compatible comparison group. Per
  operator acceptance, production-browser side-by-side presentation is not
  required for this engine/accounting ticket.
- Demonstrate correct exclusion of intentionally incompatible or unavailable
  evidence. Candidates need not pass profitability or promotion gates.
- If an independent paired-cycle limitation still blocks this workflow, record
  its precise cause and evidence rather than weakening the comparison contract.

## Historical artifact impact

Assess Search, Ticket 17 robustness, candidate, and cached artifacts that may
depend on the prior accounting semantics. Do not assume a historical computed
zero remains valid after this correction. Preserve historical artifacts and
record exact requalification needs. Avoid full-panel reruns unless required to
establish corrected behavior or separately authorized; document any deferred
requalification.

Partial grid fills remain explicitly unsupported by the projection bridge as
partial_grid_fills_are_not_supported. Ticket 08 owns canonical cumulative
partial-fill accounting and Ticket 48 owns the downstream evidence bridge.
Keep a broad partial-fill cycle redesign outside this ticket. Ticket 58 must
show actual partial fills and unavailable paired-cycle evidence without
browser-side reconstruction.

## Non-goals

- Do not weaken exact paired-order contract validation.
- Do not rewrite or mutate historical Search or Ticket 17 artifacts.
- Do not rerun the full five-symbol panel unless a bounded case cannot establish
  the corrected behavior or separate authorization is given.
- Do not evaluate or reveal the locked holdout.
- Do not add Paper, Testnet, live, or other trading authority.

## Branch, commit, and completion

- Integration base: codex/regime-aware-research-studio-migration
- Feature branch: codex/ticket-112-venue-quantized-paired-cycle-binding
- Required commit subject: fix(engine): align paired-cycle prices with venue orders

Resolve this ticket only after the focused engine regressions and the required
clean-source bounded production verification are complete. Record exact
identities, test commands, backend comparison evidence, historical
requalification findings, warnings, commit SHA, and integration status.

## Answer

### Implementation and focused verification

The engine now has one venue-valid rung price carried by strategy intents,
accepted execution orders, and canonical paired-cycle obligations. It reuses
Ticket 11 admission and `ExchangeQuantizer`, preserves exact rung/epoch/order
identities, and retains exact fail-closed checks. The regression rejects
collapsed or reordered rungs and venue-filter/minimum-notional/economics
failures; a deliberate accepted-price mismatch remains unavailable with a
specific reason. Computed zero remains distinct from unavailable evidence.
The persisted three-candle regression was red before the fix and green after
the integer-tick Decimal quantizer correction. No online-runtime behavior or
trading authority changed.

Focused engine, ledger, transition, and evidence regressions passed with this
command (exit 0; the isolated worktree does not contain the production archive,
so the archive-only test is excluded):

```powershell
$env:PYTEST_DISABLE_PLUGIN_AUTOLOAD='1'; & 'C:\Users\W4TV5V8\PROJECTS\Codex\backtester\.venv\Scripts\python.exe' -m pytest gridlab/tests/test_ticket112_venue_quantized_paired_cycles.py gridlab/tests/test_engine_projection_accounting.py gridlab/tests/test_ticket15_guarded_epoch_transition.py gridlab/tests/test_ticket47_adaptive_grid.py gridlab/tests/test_spot_edition.py gridlab/tests/test_initial_epoch.py gridlab-studio/tests/test_ticket48_gridlab_evidence.py gridlab-studio/tests/test_ticket48_evidence_schema.py gridlab-studio/tests/test_ticket97_terminal_cancellation_consistency.py -q --tb=short -p no:cacheprovider -k "not real_archive"
```

`python -m ruff check gridlab/src/gridlab/execution/exchange_rules.py gridlab/tests/test_ticket112_venue_quantized_paired_cycles.py --no-cache`
passed. `git diff --check` passed with a benign LF-to-CRLF warning. The focused
test run reported existing Pydantic `schema` shadow and FastAPI/Starlette
deprecation warnings. No complete repository gate was run.

### Bounded clean-source production Search

The Search reused the approved BTCEUR strict-replay range
`[2025-06-01T00:00:00Z, 2025-07-01T00:00:00Z)`, dataset identity
`2dd4db84c82efc4c8ad51c918e9e98ad1a0e10190f5b675071ea057e93c30b2e`, and
range identity `998547e5b713743866b9d33f6e15f621fbf4c35e11669384327d32bb5c6c07f2`.
Search previews and sealed job summaries reported `holdout_exposed=false`.
The source was clean at revision
`5fd5367c12fcab224051d4e1336daae84bfa61fb`, with source tree
`sha256:be95b306f574ffc846903a45b133578d64501c56fa0ce878e3c7f89852a170a1`,
build `sha256:0ae4538f49b722daa229785271215f248f95371793a02555e21931cf835eb5e7`,
dependency lock `sha256:799b0222c9df8e14757ddacd8bf59da44adca8bf8d0c5402d3fda36970603be1`,
and execution identity
`sha256:0712696496bee26578189c86f2d6dfa4ba09471629585e7098e415fbe489aae8`.

- Search job `1a8ff6d8-fa58-43da-8bdd-4f98941854ff`, family
  `sha256:d54fce721a2b06303b2e62a4addcb59b841aeac1f9452f9466445943b492df31`:
  - `grid.levels=8`, result
    `research-result:sha256:0c9b91ff6bf4baa9ef96ffb906c3fa65cc3fadb364d2fc4b27786260546cdce8`,
    artifact
    `research-artifact:5ee25d67b08fd85b3edba59c6084248d9c0ebe076c052f3a44c1b5db5fbe7430`.
    Paired-cycle evidence remains unavailable with
    `unbound_paired_order_obligation`; Compare correctly excluded it with
    `provenance.unverified_sections: paired_cycles`.
  - `grid.levels=10`, result
    `research-result:sha256:83e6369ea2abb76ade9e2fee821db298c223ea297cb476955de2f8ba35ddf13a`,
    artifact
    `research-artifact:bc43e92a685ab387a637819af688767aa94c4a1039a386ddc78fbbcbcf322d70`,
    configuration `research-config/v1:sha256:197721c245b210846641315b96e6ffe74f0543ed163ce9ec2786cbd675d087c4`.
    Provenance is `canonical_search_trial`, computed, clean, and fully verified;
    it reports 3 completed paired cycles, fees `0.6590732798400001` EUR, net
    return about `-0.73%`, maximum drawdown about `-8.28%`, final equity
    `248.17822272016005` EUR, and explicit final base holdings `0.0024` BTC.
    Hard gates passed; eligibility was not evaluated because this was not a
    frozen finalist.
- A separate one-trial job
  `727740dd-7b4b-4cf9-92c0-6ac2f5386b43`, family
  `sha256:0a201f8e54ba2e4a6a672291c97de2af21b45b40be70b99f3c7bb05790b9309b`,
  used `grid.levels=12`. Its result is
  `research-result:sha256:19fbf48b1e0e9c775efae65a8e43449cb35bba19564457fc9616e8152a3ca021`,
  artifact `research-artifact:67333030a99f4f798cd60ceddc6ffa7da6c4cb30711832f8fbca1c84789dba2a`,
  configuration `research-config/v1:sha256:41bcee7216a4f7afffb5c751bcad43632dfe7d7b03822d7f63767841309b97ad`.
  It is computed, clean, and fully verified, with a computed zero paired-cycle
  count, zero fills, zero fees, and final equity `250` EUR. Hard gates passed;
  this is also not a frozen finalist.

The exact-results comparison endpoint returned HTTP 200 for levels 8, 10, and
12. It declared one diagnostic-only compatible group containing levels 10 and
12, aligned on dataset, range, execution, allocation, fee, benchmark, and
evidence identities. The level-8 result was explicitly excluded for its
unverified paired-cycle section. The endpoint does not issue a separate
immutable identity for the comparison response.

### Verification limits and follow-up

- Per operator acceptance, a production-browser side-by-side Results
  presentation is not required for Ticket 112. The production backend
  comparison returned HTTP 200 and declared the compatible levels 10/12 group;
  no V2 files or browser tests were changed or added.
- Metadata-only holdout clarification: the bounded June Search request and its
  sealed job summaries report `holdout_exposed=false`, and no holdout replay
  was launched. A separate legacy `evidence_and_audit` response is recorded as
  archive-wide and returned summaries outside the requested June range. That
  record establishes an out-of-range summary response, but does not establish
  whether its summaries covered the locked-holdout period. The Search jobs'
  `holdout_exposed=false` attestations do not attest that separate response.
  The isolated worktree contains no persisted response metadata that further
  scopes it; this clarification did not access underlying or holdout values.
  Classify this as possible summary-output exposure, not evidence that holdout
  execution or holdout-driven selection occurred. Do not claim that exposure
  was ruled out.
- Two independent paired-cycle limitations remain visible in the bounded
  results and downstream contract: level 8 is unavailable with
  `unbound_paired_order_obligation`; partial-fill cycles remain unsupported as
  `partial_grid_fills_are_not_supported` (Ticket 08 owns cumulative accounting
  and Ticket 48 owns the evidence bridge). Neither is the corrected accepted
  price mismatch. Ticket 58 must retain both unavailable states without
  reconstructing cycles in the browser.
- Capacity remains `BOUNDED`: the refreshed report
  `analysis-reports/research-capacity-qualification.md` has identity
  `sha256:9cdf5405854a3c238672556873881b2990618a5d10f4f2db4b09346bcacbd45b`
  and scope identity
  `sha256:04055ccb2c7c3e063c77af27c99404ad0f2bac34f6b219d91e68d7346bf8b661`.
  Heartbeat latency missed its 50 ms target (one sample about 1077 ms); the
  full 10,000-trial canonical replay remains unqualified. Search results also
  carry thin-spacing margin warnings at some epochs. These are not profitability
  claims or qualification evidence.
- Historical Search, Ticket 17 robustness, candidate, and cached artifacts
  were not changed. Requalify any artifact relied upon after the accounting
  correction. No full-panel rerun was performed; broader requalification is
  deferred. Ticket 59 remains resolved. Tickets 58, 60, 107, 113, and 114 and
  online-runtime behavior remain outside this change.

### Ticket 108 integration contract

Ticket 112 owns side-preserving rung quantization, venue-rule plan admission,
and the exact paired-price contract. Ticket 108 should consume:

- `ExchangeQuantizer.quantize_price(price, side=...)` and
  `ExchangeQuantizer.apply(price, qty, side=...)` from
  `gridlab.execution.exchange_rules` for venue rule behavior.
- `GridOrderIntent` carried by `EngineAction.place_limit` from
  `gridlab.core.actions`; its epoch, rung, paired-rung, and `paired_price`
  fields are the strategy's exact normalized plan obligation.
- The venue's accepted order price, quantity, order ID, epoch, and rung as
  exact accepted facts. Bind a paired order through
  `bind_paired_order_batch(...)` and `PairedOrderBindingEvidence` in
  `gridlab.accounting.allocation`, including the exact `accepted_price`. The
  canonical projection checks accepted price, quantity, rung, epoch, and order
  identities; any mismatch remains unavailable and fail-closed.
- The existing canonical `AllocationProjection`, `PairObligation`, and
  `CompletedCycle` records for ledger/economic reconciliation.

Ticket 108 must not reproduce the quantizer, candidate-plan admission, accepted
price correction, or paired-cycle binding. It may continue accepted-order and
Paper economic design using the contract integrated at
`095d9c8f7108b1c950557599f0376d97901f5e64`. Synchronizing the canonical contract into
`codex/azure-infra` is a separate handoff step and is not performed by this
repository change. Ticket 108 does not depend on V2 presentation, Search
capacity, or the separate holdout-summary clarification.

There is no durable ledger or search-artifact schema migration in this branch.
`ExchangeQuantizer`'s side arguments and `GridPlan.activation_rung_index` are
additive and optional. Venue-enabled plans now carry normalized accepted rung
prices; new epoch/run identities and economics can consequently differ from
historical results. Existing historical artifacts remain unchanged and must be
requalified before reuse.

Implementation commit:
`6034848cf71a498d61013904753f1af1c4b8b571` (`fix(engine): align paired-cycle
prices with venue orders`). Exact-tick quantizer correction:
`823c1b99b463dcedbc9b82a364a86b9240b4c199`. The branch also contains focused
test and capacity-evidence commits `f77617631ef9f1e01775f97bed99c45d2df2f8b8`,
`ee18cee10d0ca9f070a732d687b5ef3a76dc4545`, and
`5fd5367c12fcab224051d4e1336daae84bfa61fb`. The prepared documentation
commit is `c8f9ac280956f79bb1dfb12ff817d89ac2f55232` with subject
`docs: record Ticket 112 implementation evidence`. All commits use
`usam.sersultanov@gmail.com`. The feature branch was merged into
`codex/regime-aware-research-studio-migration` at
`095d9c8f7108b1c950557599f0376d97901f5e64`, which is the verified local
integration HEAD. The integration worktree was clean before the merge; Git
reported a successful `ort` merge. No push was performed.

Ticket 112's engine/accounting correction and backend comparison acceptance are
complete. The possible archive-wide holdout-summary exposure remains a separate
integrity finding and is not represented as a proven holdout execution or use.
The operator has determined that the possible legacy audit summary exposure is
not a standalone Ticket 112 acceptance blocker if this branch did not introduce
or regress the behavior. The source diff confirms no Studio backend, research
data-access, or holdout-isolation code changed. The finding is transferred to
Ticket 114; it remains unverified there. Ticket 112's applicable acceptance
criteria are complete, and Ticket 112 is resolved following local integration.
Ticket 58 is unblocked from Ticket 112 and remains responsible for presenting
computed cycles and the two separate unavailable states.

### Integration regression checkpoint

At the pre-integration checkpoint, the local integration ref was
`b4924f67182740fa55485b4edc273db821c3b29c`, the feature branch's merge base.
On that prospective integration tree, the focused Ticket 112 engine/accounting,
Ticket 48 evidence, Ticket 15 epoch-transition, and Ticket 97 cancellation
regressions passed (exit 0). The Ticket 57 compare-contract tests
`test_incompatible_benchmark_evidence_is_not_compared` and
`test_exact_result_identity_mismatch_fails_instead_of_falling_back` passed.
The full Ticket 57 Results workspace module had one unrelated existing failure:
`test_result_identity_binds_the_persisted_evidence_payload` expected distinct
result identities for its fixture payloads, but produced the same identity.
Neither that test nor its backend implementation is changed by Ticket 112; its
four preceding module tests passed. No unrelated identity code was changed.

After those focused regressions passed, the feature branch was merged without
conflicts into the then-current integration HEAD
`b4924f67182740fa55485b4edc273db821c3b29c`. The merge commit and final local
integration HEAD are `095d9c8f7108b1c950557599f0376d97901f5e64`; the
integration worktree was clean before the merge. The merge contained only the
Ticket 112 feature, tests, capacity report, and its prepared documentation. No
later integration commit was present to require additional regression
execution. The possible legacy audit-summary exposure remains separately
recorded under Ticket 114, and the historical accounting limitations remain
fail-closed and outside Ticket 112.
