# 196 — Resnapshot Paper depth after coverage exhaustion

Type: runtime correctness / Paper market-data recovery
Status: resolved
Label: ready-for-agent
Blocked by: None

## Observed failure

Local Engineering Paper pilot `pilot-btc-29` closed before its one-hour
deadline. Its worker trace contains
`DEPTH_DERIVED_BBO_INVALID: depth diff exhausted known levels on one side`.
At `2026-12-25T14:22:22.601502Z`, the runner also recorded a depth-admission
freshness pause: event age 9.666502 seconds and receive age 8.425640 seconds.
The campaign recorded one safety incident, stopped with `runtime_disabled`,
and had 28m38s of coverage. The complete raw capture was retained until the
failed-run summary was written; the 1.43 GB of pilot data was then removed.

The derived depth book installs one REST snapshot with fixed price-coverage
bounds. When a later diff exhausts the known levels on either side, the
observation pipeline emits a fatal connector incident. Paper requests zero
reconnects, and its launch budget currently requires that setting. The runtime
therefore has no bounded way to rebuild the depth book even when a fresh REST
snapshot and buffered depth diffs can prove a valid continuation. The retained
summary does not identify the offending update range, snapshot bounds, or
remaining levels, so it cannot distinguish price movement beyond the snapshot
coverage from inconsistent source data.

## Acceptance criteria

- [x] A depth-book invalidation records bounded diagnostic evidence containing
  the installed snapshot identity and update ID, coverage bounds, offending
  diff update range and source identity, affected side, and level counts. Raw
  payloads remain in the existing bounded capture path.
- [x] When snapshot coverage is exhausted, Paper can request a bounded fresh
  REST depth snapshot and prove a new snapshot bridge from buffered depth
  updates before emitting a new depth-derived BBO observation.
- [x] The replacement snapshot has a new snapshot and depth-derived identity
  and is retained in capture under the existing transport generation. Source
  event order, depth update continuity, duplicate handling, and replay
  provenance remain exact.
- [x] The invalidating diff and any unbridged or stale input are never admitted
  as decision inputs. Paper dispatch remains blocked until the replacement
  book is bridged and aggregate-trade/depth inputs both pass existing
  freshness and reconciliation checks.
- [x] A previously latched canonical dispatch interlock is never cleared merely
  because the depth book recovered. Existing explicit recovery authority stays
  in force.
- [x] Recovery attempts, depth REST request weight, response bytes, elapsed
  time, and buffering are bounded and included in launch preflight. Rate limit,
  stale snapshot, bridge gap, stop request, and retry exhaustion fail closed
  with a classified incident and preserve capture through the existing stop or
  deadline path.
- [x] Focused behavior tests prove successful snapshot replacement and
  sequence bridge, no dispatch while replacement evidence is incomplete,
  unchanged aggregate-trade cursor continuity, and fail-closed behavior on
  retry exhaustion or invalid bridging.
- [x] The durable campaign preview checkpoint round-trips the added recovery
  budget, so a service restart reads the exact preview it wrote.
- [x] An incompatible or invalid interrupted run is reported as
  `recovery_required` and cannot disable service startup for other authorized
  run IDs; its evidence remains untouched and its mutations stay blocked.
- [x] Engineering Paper retains the current five-second freshness bounds.
  Testnet and live policies, Azure resources, allocation, and trading authority
  do not change.
- [x] A reconciled REST page is emitted in bounded 24-record slices; the
  connector performs its post-receive freshness check without emitting another
  REST slice before handling the received WebSocket event. A pending page also
  prevents another REST poll from adding a second page to the handoff queue.

## Boundaries

- Do not infer missing depth levels, accept a stale or unbridged snapshot, or
  weaken sequence, coverage, or freshness checks.
- Preserve event, generation, timestamp, receipt, snapshot, and source-payload
  identities; preserve existing pilot evidence.
- A Paper run with a frozen dispatch interlock is incomplete even if raw
  capture reaches its wall-time deadline.

## Answer

Resolved on `codex/ticket-196-paper-depth-recovery`. When a Paper depth book
exhausts its initial snapshot coverage, the connector can make up to three
bounded REST resnapshot attempts in the same transport generation. It holds
depth-derived BBO admission until a sequence-valid diff bridges the replacement
snapshot, then derives a new BBO under a new snapshot/depth identity. The
invalidating diff remains in source capture but produces no strategy BBO. The
existing canonical interlock is not cleared by the refresh. If a replacement
snapshot is stale, cannot bridge, misses its bridge deadline, receives a REST
ban/rate limit, or the retry count is exhausted, the connector records a
classified fatal incident and preserves the failed snapshot evidence.

The Paper final report now keeps up to 32 depth-recovery diagnostics with the
snapshot identity/update ID, coverage bounds, invalidating source event and
range, affected side, level counts, request timing, response size, and outcome.
Campaign preflight includes each recovery's 50 request-weight charge, one
2 MiB response buffer per symbol, and the 15-second request-plus-bridge bound
per recovery (45 seconds per Paper symbol at the current three-attempt limit).
The existing frame/mailbox/runner queues remain bounded. Aggregate-trade
reconciliation and its cursor are unchanged; Testnet/live policy and Azure
resources are unchanged.

Focused checks passed:

```text
pytest gridlab/tests/test_ticket108_binance_public.py -q
pytest gridlab/tests/test_ticket181_preflight.py gridlab/tests/test_ticket181_plan.py gridlab/tests/test_ticket181_manifest.py gridlab/tests/test_ticket181_history.py -q
pytest gridlab/tests/test_ticket108_paper_launch.py gridlab/tests/test_ticket108_binance_runner.py gridlab/tests/test_ticket108_paper_market_buffer.py gridlab/tests/test_ticket180_paired_capture.py gridlab/tests/test_ticket180_campaign_capture.py -q
ruff check deploy/native-linux/paper_service.py gridlab/src/gridlab/runtime/binance_public.py gridlab/src/gridlab/runtime/paper_campaign_preflight.py gridlab/src/gridlab/runtime/paper_campaign_probe.py gridlab/src/gridlab/runtime/paper_launch.py gridlab/tests/test_ticket108_binance_public.py gridlab/tests/test_ticket181_preflight.py gridlab/tests/test_ticket181_history.py gridlab/tests/test_ticket108_paper_launch.py
git diff --check
```

These are local focused checks. The new one-hour Paper duration rerun and the
three-hour follow-up remain pending; Pilot 29 still did not pass its one-hour
goal.

The first WSL deployment exposed a restart-path regression before a valid
duration run could begin: the campaign preview writer persisted
`depth_recovery_seconds`, while the strict checkpoint reader's budget-key
allowlist did not accept it. The Ticket 181 checkpoint round-trip test went
red on that exact field; the reader now accepts and reconstructs the complete
budget. A second restart edge showed that an incompatible or malformed
interrupted run could fail the whole operator service at startup. The service
now isolates that run as `recovery_required`, refuses its mutations, and
continues serving other authorized run IDs without changing the blocked run.
Checkpoint, restart, Paper service, CLI, release, and unit tests pass. Pilot 31
is incomplete and its partial evidence is retained. The next one-hour attempt
must use a fresh run ID after installing this checkpoint and service fix.

### Pilot 33 freshness follow-up

Pilot 33's retained capture rules out an idle depth feed. It contains 69 depth
diffs during the interval leading to the stop, while runtime ingress admitted
only one depth-derived BBO and 144 REST-reconciled aggregate trades. The
connector applied a completed REST reconciliation page and yielded its rows as
one burst before servicing the queued WebSocket frames. The canonical dispatch
guard then refused the next decision when the latest depth event was 5.069
seconds old (receive age 4.636 seconds). This was queue starvation in the
connector path; the exchange feed was still producing depth updates.

The connector now stages reconciled rows in a page-bounded queue and emits at
most 24 per normal tick. After `receive()` returns a WebSocket market event, it
still checks source freshness but does not drain another REST slice before
processing that event. It also waits for the staged page to drain before
starting another REST poll. REST trade IDs and per-page order are preserved;
the 5-second safety boundary is unchanged.

Focused regression and verification passed:

```text
pytest gridlab/tests/test_ticket108_binance_public.py::test_observation_pipeline_slices_rest_bursts_around_market_events -q
pytest gridlab/tests/test_ticket108_binance_public.py gridlab/tests/test_ticket108_paper_market_buffer.py -q
ruff check gridlab/src/gridlab/runtime/binance_public.py gridlab/tests/test_ticket108_binance_public.py
git diff --check
```

These are local deterministic checks. They do not prove a one-hour Paper run;
pilot 33 remains failed, no replacement one-hour run has completed, and this
follow-up is not yet merged or deployed.
