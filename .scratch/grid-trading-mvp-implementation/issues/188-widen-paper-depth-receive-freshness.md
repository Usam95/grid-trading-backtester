# 188 — Widen Paper depth receive freshness

Type: runtime correctness / Paper safety
Status: claimed
Label: ready-for-agent
Blocked by: None

## Observed failure

After Ticket 187, Azure Paper run `pilot-btc-18` passed startup and operated for
about 8.6 minutes, then sealed before its one-hour deadline. The closed journal
records `engineering_paper_current_safety_market_data_stale` with missing fact
`strategy_input_freshness` at the first affected canonical order decision.

At `2026-12-25T03:41:04.194577Z`, the decision processed a fresh aggregate trade
and depth observation. The latest depth observation had event time
`03:41:00.014Z` and receipt time `03:41:00.192797Z`; its receipt age was
4.001780 seconds. Its event age was 4.180577 seconds, within the five-second
event-age limit. The strict four-second receive-age bound rejected the input
by 1.780 ms, frozen the runtime, and ended Paper coverage at 514,804 active ms.

## Acceptance criteria

- [x] Production Paper allows depth event and receive ages up to five seconds,
  matching the existing five-second valuation limit and the observed queue lag.
- [x] Depth evidence older than five seconds remains stale and fail-closed.
- [x] Aggregate, REST, cross-stream skew, clock, and safety-source policies do
  not change.
- [x] A focused regression uses the production Paper policy to prove the
  observed 4.001780-second receipt age is accepted and a depth event older than
  five seconds is refused.
- [x] Preserve pilot18's sealed records without rewriting or deleting prior
  evidence.

## Boundaries

- Preserve ordering, provenance, fail-closed safety behavior, and the five-
  second valuation guard.
- Keep Paper only; do not send executable orders or alter Azure resources.
- Retain the approved 128 MiB memory reserve and all existing user files.

## Operational follow-up

Deploy the content-bound release and verify its exact source/build identities
before using it for the next Azure Paper run. Azure duration validation is
separate from this local code resolution.

## Answer

Resolved on `codex/ticket-188-paper-depth-receive-age`. The production Paper
policy now permits five seconds for both depth event age and depth receive age,
matching the existing valuation guard. Aggregate, REST, cross-stream skew,
clock, and safety-source bounds are unchanged; inputs older than five seconds
remain fail-closed.

The focused regression reproduces the observed 4.001780-second receive age and
4.180577-second event age, then verifies rejection beyond five seconds. The
direct freshness module passed (8 tests); the affected production-policy
assertions passed (2 tests). Ruff and `git diff --check` passed. Pilot18 remains
sealed as an incomplete attempt; Azure revalidation is pending.
