# 187 — Align Paper cross-stream skew with freshness window

Type: runtime correctness / Paper safety
Status: resolved
Label: ready-for-agent
Blocked by: None

## Observed failure

Azure Paper pilot `pilot-btc-17` stopped after about 59 seconds even though it
was previewed for three hours. The sealed runtime journal records
`engineering_paper_current_safety_market_data_stale` at the first one-minute
adaptation observation. The latest REST aggregate trade event was
`2026-12-25T02:54:58.488Z`; the latest depth event was
`2026-12-25T02:55:00.014Z`, a 1.526-second difference. Each input was within
its own configured freshness limit, but the Paper policy also imposed a
separate one-second aggregate/depth event-time skew limit.

Pilot16 stopped after 236,357 ms of fresh operating coverage. Its current
safety refusal saw a depth event at `02:51:00.014Z` and processed the decision
at `02:51:04.017Z` (4.003 s event age), while that depth observation had been
received at `02:51:00.156Z` (3.861 s receive age). The four-second exchange
event-age limit rejected it even though the receive age remained within four
seconds and the existing valuation guard allowed five seconds.

The campaign outcome's `duration_ms` is the requested duration, not elapsed
operating time. A monitor that checked the configured duration instead of
sealed coverage and deadline evidence incorrectly accepted both runs.

## Acceptance criteria

- [x] The production Paper policy permits the observed 1.526-second
  aggregate/depth skew when both observations satisfy their individual
  freshness limits.
- [x] A depth event timestamp up to five seconds old may pass only while its
  receipt age remains at most four seconds; deeper stale observations remain
  fail-closed and the valuation guard stays at five seconds.
- [x] Aggregate/depth event-time skew above four seconds remains stale and
  fail-closed; aggregate and REST freshness limits do not change.
- [x] A focused regression uses the production Paper policy and proves both
  acceptance within four seconds and refusal beyond four seconds.

## Boundaries

- Preserve event ordering, evidence identity, and fail-closed safety behavior.
- Keep aggregate and REST limits and the four-second depth receive-age limit.
- Keep the depth event-age maximum at five seconds.
- Keep Paper only; do not send executable orders or alter Azure resources.
- Preserve sealed pilot16/17 evidence and existing user files.

## Answer

Resolved on `codex/ticket-187-paper-freshness-skew` after focused local
verification.

The policy now allows a four-second event-time skew between the independently
reconciled aggregate trade and depth observations. It preserves the four-second
depth receive-age bound and allows up to five seconds for exchange event age,
matching the existing valuation guard. Aggregate and REST age limits are
unchanged.

The freshness regression covers the captured 1.526-second cross-stream skew,
the 4.01-second depth event age with a 3.91-second receive age, the four-second
receive-age rejection, and event skew above four seconds. The directly affected
module passed: `pytest gridlab/tests/test_ticket108_paper_strategy_freshness.py
-q` (8 passed). Ruff and `git diff --check` passed.

Pilot16 and pilot17 were sealed early attempts, not completed duration tests.
Their requested duration fields were not accepted as elapsed-time evidence.
An operational monitor now requires the durable campaign deadline and sealed
coverage before accepting elapsed duration. Fresh one-hour and three-hour runs
remain the operational validation step.
