# 135 — Decide symbol-specific qualification policy

**What to build:** An approved, versioned qualification policy distinguishing evidence about one symbol from claims of cross-symbol strategy-family generalization.
**Blocked by:** Tickets 133 and 134 (both resolved before implementation).
**Status:** resolved
**Source:** audit S4/P1; owner asked coordinator to evaluate recommendations, not automatically relax gates.

## Coordinator recommendation
Adopt two explicit claims: symbol-specific qualification and cross-symbol family generalization. Require own-symbol out-of-sample evidence, costs/stress, provenance, execution/accounting safety, and complete inspection/multiple-testing controls for both. Make panel breadth mandatory for generalization. Panel observations influencing selection must be recorded in the exposure ledger.
Do not implement this proposal until approved. Current panel calibration already changes non-proposed symbols' price bounds and may select different configurations: do not label it identical frozen-candidate transfer.

## Decisions required
- [x] Approve separate tracks and define their permitted claims.
- [x] Decide whether expanding sensitivity blocks, warns, or is descriptive; provide rationale.
- [x] Keep the current 24-cycle total over 12 test months and four calendar-v2 folds. No per-fold cycle minimum is added under this ticket; the exact per-fold rule remains separate policy work.
- [x] Document assumptions and statistical limitations; correlation alone is not proof gates are redundant or impossible to pass.
- [x] Define family-wide inspection ledger handling across symbols, panel looks, and tracks before optional panel evidence can influence selection.
- [x] Specify track identity in decisions, cache keys, API/UI and any future freeze; legacy evidence cannot be reinterpreted under a new track.
- [x] Confirm exposed reserved dates cannot support unseen-holdout claims; do not wire a promotion bypass.
- [x] Produce a bounded implementation specification for the approved decisions; cycle-threshold calibration or policy design remains separate and requires an explicit budget.

## Owner approval — 2026-12-05

The owner agreed with the coordinator recommendation and directed that the
lower calendar-v2 fold count be retained. Record the approved policy as follows:

- Keep two distinct claims: **symbol-specific qualification** and
  **cross-symbol strategy-family generalization**. Symbol-specific qualification
  does not require the optional cross-symbol claim. If the broader claim is
  made, panel breadth is mandatory for that claim.
- The cross-symbol panel evaluates the selection procedure's generalization.
  Because current panel calibration can change non-proposed symbols' price
  bounds and select different configurations, it does not prove that one frozen
  configuration transfers unchanged across symbols.
- Own-symbol rolling out-of-sample evidence, expanding sensitivity, costs and
  stress, provenance, execution/accounting safety, and complete inspection and
  multiple-testing controls remain mandatory. Expanding sensitivity stays a
  non-compensating gate; a panel result cannot rescue its failure.
- Keep four rolling folds under calendar v2; do not restore the historical
  eight-fold calendar. The owner has not specified how many of the four folds
  must meet a cycle minimum. Until that is decided, keep the current 24-cycle /
  12-test-month behavior as implementation, not as a newly approved per-fold
  requirement, and do not add or rescale a per-fold gate.
- Track family-wide exposure across related symbols, panel looks, reruns,
  manually inspected variants, and tracks. Evidence that can influence the same
  selection decision belongs to the declared family, regardless of track.
- Bind the selected claim scope and policy version through decision evidence,
  durable job/cache identity, API/UI, and any future freeze. Historical
  artifacts without the track identity stay historical and cannot be
  reinterpreted under the new track.
- The reserved dates are historically exposed and cannot support an
  unseen-holdout claim. No promotion bypass is authorized.

## Bounded implementation specification

After Tickets 133 and 134 were integrated, implement only the approved track
distinction and its identity. The current cycle breadth remains unchanged; do
not add a per-fold minimum under this ticket:

1. Make symbol-specific qualification the default claim. Evaluate it from the
   candidate's own-symbol rolling test evidence and the existing mandatory
   own-symbol, execution, provenance, accounting, risk, expanding-sensitivity,
   family-exposure, and multiple-testing gates. Do not require panel breadth for
   this claim.
2. Add an explicit opt-in cross-symbol strategy-family generalization claim.
   Require the declared panel breadth rule for this claim, and describe its
   result as procedure generalization rather than frozen-configuration
   transfer.
3. Give each claim scope a versioned identity carried from the request through
   the producer artifact, job/cache key, candidate decision, API/UI, and future
   freeze contract. An artifact lacking the selected track identity is stale
   for that claim; preserve it unchanged as historical evidence.
4. Require the family exposure-ledger snapshot identity to cover all inspected
   symbols, panels, reruns, manual looks, and tracks that could affect the same
   decision. Do not let optional panel evidence influence symbol-specific
   selection without recording that exposure.
5. Keep the four-fold calendar and current 24-cycle/12-test-month implementation
   unchanged until the owner selects an exact per-fold cycle-breadth rule. Do
   not implement a guessed threshold or run threshold calibration under this
   ticket.
6. Preserve the exposed-reserved-date limitation and prohibit any promotion
   bypass. Add focused regressions proving symbol-specific eligibility is
   independent of optional panel breadth, the generalization claim requires
   panel breadth, expanding failure remains blocking, track changes invalidate
   stale evidence/cache identity, and family exposure is recorded before panel
   results influence selection.

**Proposed identity fields:** `qualification_track` with values
`symbol_specific` or `cross_symbol_generalization`, plus a versioned
`qualification_policy_id` such as `candidate-qualification-policy/v1`. Include
both in the producer request and artifact, durable job/cache identity, candidate
decision record, typed API/UI, and any later freeze. Treat missing or mismatched
identity as stale for the requested claim. Final field names can follow the
repository's generated-contract conventions during implementation.

**Expected implementation seams after blockers clear:** the Ticket 17 producer
and required-gate manifest; panel-job identity and cache; candidate evidence
projection/schema; candidate decision and DSR/exposure-ledger resolver and
registry; Research V2 candidate-evidence presentation; and future freeze
contract plumbing. The existing exposure ledger is intentionally incomplete
when historical/manual sources are not proven complete. Extend its trusted
inventory and durable snapshot identity to cover cross-symbol panel looks and
tracks; do not make a Search-local trial list stand in for the family-wide
inventory. Keep panel gate failures visible in the optional generalization
claim even when the symbol-specific claim is independently eligible.

Implementation was authorized after Tickets 133 and 134 were integrated. The
owner approved the two-track policy and retained the lower four-fold calendar;
no new per-fold cycle threshold was authorized.

## Verification
No null-model campaign, optimization, or holdout access is authorized by this
ticket.

## Answer

Implemented the versioned `candidate-qualification-policy/v1` with
`symbol_specific` as the default and `cross_symbol_generalization` as an
explicit opt-in. The selected claim is bound through Ticket 17 producer and
durable job/cache identity, Ticket 18 candidate decisions, the typed API and
Research V2 controls, the family exposure inventory, and the Ticket 20 freeze
identity. A selected-claim gate now requires the proposed symbol's rolling and
expanding economic claim on both tracks; panel breadth gates apply only to the
cross-symbol claim. The cross-symbol claim is labeled as selection-procedure
generalization, not frozen-configuration transfer.

The four-fold calendar and current 24-cycle/12-test-month behavior remain
unchanged. No per-fold threshold, economic threshold, fill behavior, promotion
bypass, or unseen-holdout claim was added.

Focused verification passed:

- `python -m py_compile` on the changed Python modules.
- Ticket 18 policy regressions: 3 passed.
- Ticket 20 qualification/freeze regressions: 7 passed.
- Ticket 46 durable job/cache identity: 1 passed.
- Ticket 59 candidate-evidence gate projection: 1 passed.
- Ticket 60 family exposure inventory: 2 passed.
- Research V2 typecheck passed; Candidates UI tests: 4 passed; research client
  tests: 16 passed.
- Both OpenAPI snapshots and generated TypeScript contracts were regenerated.
- `git diff --check` passed.

The registered candidate-selection route handler was invoked for both
qualification tracks with the downstream research service stubbed. The focused
handler test verified that it forwards the selected track and policy identity
and returns them in the artifact. A stubbed ASGI HTTP request stalled for more
than 30 seconds; the full engine-backed HTTP smoke had also stalled for more
than 40 seconds. Both were stopped under the owner's test-cost limit, so
end-to-end HTTP execution remains unverified. No full-suite or baseline
verification was run.
