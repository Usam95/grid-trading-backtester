# 190 — Keep Paper capture through freshness freezes

Type: runtime correctness / Paper evidence preservation
Status: resolved
Label: ready-for-agent
Blocked by: 186, 189

## Observed failure

The first local fix was deployed for Azure revalidation in `pilot-btc-22`.
That one-hour campaign froze after the public depth input became stale, then
the worker exited on a later market-ingress backpressure refusal instead of
keeping its raw capture open until the campaign deadline.

The persisted freshness report records a pause at
`2026-12-25T07:43:09.014771Z`: the latest depth event was
`2026-12-25T07:43:00.014Z` (8.900771 seconds old) and had been received at
`2026-12-25T07:43:00.230231Z` (8.646284 seconds old). The five-second depth
age gate correctly froze the runtime. The separate four-second policy is the
aggregate/depth event-time skew limit; it was not the receive-age bound or the
cause of this freeze. Both depth age limits and valuation remain five seconds.

At `07:47:06Z`, the worker raised
`Binance market-data ingress batch was refused by runtime backpressure`. The
durable runtime ingress ended at `07:43:11.279504Z`; raw capture ended at
`07:43:16.392051Z` with `complete=false`. The terminal journal watermark was
complete, but the campaign outcome was failed and did not satisfy its requested
one-hour duration. The refusal receipt was not persisted, so its specific
backpressure dimension is unavailable. The last accepted snapshot showed one
pending item and more than 58 GB disk headroom; disk exhaustion was not
indicated.

## Acceptance criteria

- [x] After a Paper run freezes, its raw source capture remains open until the
  campaign deadline or an explicit stop, subject to existing capture bounds.
- [x] Durable ingress remains fail-closed. A rejected normalized observation
  is not processed or dispatched; when the Paper runtime is already frozen,
  that refusal does not terminate raw source capture.
- [x] Fresh market observations never clear the frozen dispatch interlock, and
  no new Paper command is dispatched while the runtime is frozen.
- [x] The campaign deadline stops the worker and seals complete terminal
  capture and journal evidence. A freshness freeze remains visible in worker
  outcome and decision-ready coverage ends at the freeze boundary.
- [x] A focused regression uses the durable operating-boundary path, triggers
  a freeze, simulates a later ingress refusal, proves later source records are
  captured and admitted records are processed without dispatch, and proves the
  deadline still ends capture.
- [x] Non-Paper stop behavior and the five-second depth event, receive, and
  valuation limits remain unchanged; four-second cross-stream skew remains
  unchanged.

## Boundaries

- Preserve event ordering, generations, timestamps, admission identities, and
  all existing pilot evidence.
- Do not clear the frozen dispatch interlock automatically or authorize live
  orders.
- Do not change Azure resources, allocation, or memory-guard policy.

## Answer

Paper raw capture now continues through a frozen safety posture even if a later
normalized market observation is refused by durable ingress backpressure. Only
the admitted prefix is processed. A refusal outside an already frozen Paper
run still fails closed, and no new Paper dispatch is allowed after freeze.
Depth event, receive, and valuation bounds remain five seconds; the four-second
cross-stream event-time skew is unchanged.

Verification: `python -m pytest
gridlab/tests/test_ticket108_binance_runner.py -q` passed (29 tests), including
the regression that first reproduced the post-freeze refusal failure. Ruff
passed for the runner and focused test module. Azure revalidation remains
pending; pilot22 remains retained as an incomplete failed attempt.
