# 195 — Align Paper trade freshness with the five-second window

Type: runtime correctness / Paper safety
Status: resolved
Label: ready-for-agent
Blocked by: None

## Observed failure

Local Paper pilot23 froze at `2026-12-25T11:47:00.493549Z` with
`engineering_paper_current_safety_market_data_stale`. The latest reconciled
aggregate trade was 4.843 seconds old, the latest depth event was 0.480 seconds
old, the depth receipt was 0.222 seconds old, and aggregate/depth event-time
skew was 4.363 seconds. The Paper policy required a latest trade no older than
3 seconds and cross-stream skew no greater than 4 seconds. The freeze was
fail-closed and prevented further order dispatch.

## Acceptance criteria

- [ ] Engineering Paper permits a reconciled latest aggregate trade through
  exactly five seconds of age and remains stale beyond five seconds.
- [ ] Engineering Paper permits aggregate/depth event-time skew through five
  seconds when both observations satisfy their individual freshness bounds;
  larger skew remains stale.
- [ ] The captured pilot23 ages are accepted together by the production Paper
  policy; the REST reconciler and strategy-freshness regressions also prove the
  five-second boundary and rejection beyond it.
- [ ] No unrelated freshness bound changes; Testnet and live policies remain
  unchanged.

## Boundaries

- Change Engineering Paper only. Preserve source ordering, provenance,
  reconciliation, and fail-closed behavior beyond the declared limits.
- Do not alter Azure resources or authorize executable venue orders.
- Keep the five-second depth event, depth receipt, and valuation limits intact.

## Operational follow-up

Use a new run identity after the code change. Local one-hour and three-hour
duration validation remains separate from this policy implementation.

## Answer

Resolved on `codex/ticket-195-paper-freshness-window`. Engineering Paper now
allows latest reconciled trade age and aggregate/depth event-time skew up to
five seconds. The five-second depth event, depth receipt, and valuation bounds
remain unchanged; evidence beyond the new limits still fails closed. The change
is isolated to the Engineering Paper launch policy.

Focused verification passed:

```text
pytest gridlab/tests/test_ticket108_paper_strategy_freshness.py gridlab/tests/test_ticket108_binance_public.py gridlab/tests/test_ticket108_paper_launch.py gridlab/tests/test_ticket108_binance_runner.py -q
ruff check gridlab/src/gridlab/runtime/paper_launch.py gridlab/tests/test_ticket108_paper_strategy_freshness.py gridlab/tests/test_ticket108_binance_public.py gridlab/tests/test_ticket108_paper_launch.py
git diff --check
```

The regressions accept the captured 4.843-second trade age and 4.363-second
cross-stream skew, accept the exact five-second boundary, and reject age or
skew beyond five seconds. Pilot23 remains an incomplete run; a new local
one-hour and three-hour Paper run is required for operational validation.
