# 189 — Bound Paper market processing slices

Type: runtime performance / Paper safety
Status: resolved
Label: ready-for-agent
Blocked by: None

## Observed failure

Azure Engineering Paper pilot19 and pilot20 were sealed before their one-hour
deadlines. Pilot20 stopped after 310,477 ms of decision-ready coverage. Its
final sampled market batch had 176 queued observations and 881,690 pending
bytes; receive-to-journal processing latency rose to 4.13 seconds and the
depth event age reached 4.83 seconds. The five-second stale-input safety
boundary then froze the runtime. The Binance source capture remained healthy
and closed with `STOP_REQUESTED`; memory and disk guards stayed healthy.

The runner currently allows a 192-observation Paper batch to be admitted and
processed in one SQLite transaction. That creates a long interval during
which no later market observation can enter the canonical runtime.

## Acceptance criteria

- [x] Paper market admission and canonical processing are sliced at no more
  than 48 observations per batch.
- [x] FIFO order and exactly-once admission/processing are preserved across
  slices; generic non-Paper batch bounds remain unchanged.
- [x] A deterministic runner regression advances time during an earlier slice
  and proves stale depth in a later slice is refused before durable admission.
- [x] The existing five-second depth event, receive, and valuation freshness
  limits remain fail-closed and unchanged.
- [x] Pilot19 and pilot20 evidence remains sealed and unmodified; no Azure
  resource, allocation, or memory-guard policy changes are made.

## Answer

Resolved on `codex/ticket-189-paper-market-batch-slices`. Paper market
observations now admit and process in slices of at most 48 while the generic
non-Paper batch bounds remain unchanged. The production five-second depth and
valuation safety limits were not changed. The runner regression proves a
95-observation burst is admitted and processed FIFO across two transactions,
then refuses a depth observation that aged beyond five seconds during the
earlier work before that quote enters the durable runtime.

The focused command passed (37 tests):

```text
python -m pytest gridlab/tests/test_ticket108_binance_runner.py gridlab/tests/test_ticket108_paper_strategy_freshness.py gridlab/tests/test_ticket108_process_next_canonical_orders.py::test_full_paper_market_batch_retains_every_trade_and_its_order -q
```

Ruff and `git diff --check` passed. Pilot19/20 records remain untouched.
Azure validation uses a new content-bound release and remains operationally
separate from this local ticket resolution.
