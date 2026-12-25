# 191 — Serialize Paper coverage with operating boundaries

Type: runtime correctness / Paper decision-ready coverage
Status: resolved
Label: ready-for-agent
Blocked by: None

## Observed failure

The local BTCUSDT Paper campaign failed after about five and a half minutes.
The durable operating-boundary watcher raised `ValueError: coverage clock
regressed` while applying a freeze boundary. The market-processing thread can
advance `PaperGridCoverage` from a later observation while the watcher applies
the boundary's earlier `observed_at` timestamp. The runner also updates coverage
without first applying a durable freeze that may already have committed during
the processed market batch.

The freeze itself must remain fail-closed and its durable timestamp remains the
authority for decision-ready coverage. This failure did not indicate an OOM;
the prior cgroup reading was mostly reclaimable file cache.

## Acceptance criteria

- [x] Every `PaperGridCoverage` mutation performed by the Binance Paper runner
  is serialized with durable operating-boundary handling.
- [x] Before applying a processed market observation to coverage, the runner
  handles any durable freeze boundary already committed for the runtime.
- [x] Decision-ready coverage ends at the authoritative freeze boundary, with
  exact active and paused totals; market capture continues under Ticket 190.
- [x] A focused regression forces a freeze boundary timestamp to precede a
  later market-processing observation, proves the runner does not raise a
  coverage-clock regression, and verifies coverage and capture outcomes.
- [x] Paper freshness limits, event ordering, trading state, and dispatch
  interlocks remain unchanged.

## Boundaries

- Do not clamp or relabel the authoritative boundary timestamp.
- Do not weaken freshness, admission, or dispatch safety behavior.
- Do not change Azure resources, allocation, or memory-guard policy.
- Keep failed local run data cleanup scoped to the exact failed run; preserve a
  compact failure summary for diagnosis.

## Answer

Ticket 191 serializes every runner-owned per-grid coverage update with durable
boundary handling. The runner now applies an already committed freeze before a
later processed observation can advance coverage. Timer-driven operation freezes
share the same lock, and boundary pause handling is idempotent after the
operating interval has ended. The authoritative boundary timestamp is preserved;
no freshness or dispatch limits changed.

The focused regression reproduces the former failure with a freeze timestamp
one second earlier than the later market observation. It verifies successful
campaign shutdown and exact coverage totals: 0 ms active, 3000 ms paused, and
1000 ms unready. Source capture and admitted-prefix behavior remain covered by
the same regression.

Verification: `python -m pytest gridlab/tests/test_ticket108_binance_runner.py
-q` passed (29 tests); `python -m ruff check
gridlab/src/gridlab/runtime/binance_runner.py
gridlab/tests/test_ticket108_binance_runner.py` passed; `git diff --check`
passed. This closes the local correctness defect. The one-hour and three-hour
Paper duration runs are separate operational validation and remain pending.
