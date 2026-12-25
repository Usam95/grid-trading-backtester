# 186 — Keep stale Paper market data from crashing the campaign

Type: runtime correctness / Paper safety
Status: resolved
Label: ready-for-agent
Blocked by: None

## Observed failure

Azure pilot `pilot-btc-14`, running release source `5726fa30`, failed at
2026-12-25 02:07:25 UTC with `ValueError: depth valuation observation is
stale` while processing a REST-reconciled aggregate trade. The Paper market
freshness policy permits at most four seconds for each depth timestamp; the
valuation path has a separate five-second maximum and raises a raw `ValueError`
when its selected depth observation exceeds that age. The canonical decision
path catches typed Paper safety refusals, but this raw exception escaped the
worker and failed the campaign.

The preserved source capture reported `HEALTHY`, zero anomalies, and a
1,403 ms maximum queue age. Its final derived BBO events continued through
02:06:53.885 UTC; the last depth BBO admitted to the runtime projection was
02:06:48.814 UTC. The source then closed as `STOP_REQUESTED`. This establishes
that the immediate exception was a stale runtime valuation input; it does not
identify why newer source BBO observations were not selected into the runtime
projection before that aggregate decision.

## Acceptance criteria

- [ ] Current Paper safety checks the bound aggregate/depth freshness result
  before attempting valuation. Stale or otherwise unusable market evidence
  becomes an explicit, durable safety refusal and activates the dispatch
  interlock.
- [ ] A stale valuation never authorizes or computes a new canonical order
  decision, and no new Paper command is emitted for the refused observation.
- [ ] The worker does not fail from this stale-data condition. It continues to
  admit and journal later market observations so an authorized campaign can
  finish its capture interval and seal the resulting evidence.
- [ ] Fresh market observations do not silently clear the frozen dispatch
  interlock. Existing explicit recovery and operator-control semantics remain
  authoritative.
- [ ] A focused behavior regression reproduces a delayed aggregate decision
  with stale depth after Paper has started, proves a durable typed refusal and
  interlock, and proves later ingress can still be processed without an
  unhandled exception.
- [ ] The change keeps the four-second depth freshness bound and never weakens
  the valuation guard to accept stale input.

## Boundaries

- Preserve event, generation, timestamp, and receipt identities.
- Do not change SQLite journal policy or Paper allocation/strategy behavior.
- Do not alter retained pilot evidence or Azure state.

## Answer

Resolved on `codex/ticket-186-paper-stale-depth-safety`.

Current safety now checks the receipt-bound strategy freshness evidence before
valuation. A stale input produces
`engineering_paper_current_safety_market_data_stale`; another unhealthy input
produces an unusable-market refusal. Both are recorded as canonical safety
refusals with `SafetyPosture.FROZEN` and an active dispatch interlock. No new
order commands are emitted. Market ingress can continue to be journaled, and
fresh depth does not silently clear the interlock. The four-second Paper depth
freshness bound and five-second valuation guard remain unchanged.

Added
`test_stale_current_safety_refuses_dispatch_without_stopping_market_processing`.
The test first reproduced the prior raw `ValueError`, then passed after the
change. It verifies the durable refusal, no command changes, active frozen
interlock, continued runtime phase, later depth processing, and no automatic
interlock clearing.

Verification:

- `python -m pytest gridlab/tests/test_ticket108_process_next_canonical_orders.py -q` — passed.
- `python -m ruff check gridlab/src/gridlab/runtime/isolated.py gridlab/tests/test_ticket108_process_next_canonical_orders.py .scratch/grid-trading-mvp-implementation/issues/186-keep-stale-paper-market-data-from-crashing-campaign.md` — passed.
- `git diff --check` — passed.

The one-hour and three-hour Azure runs remain separate operational validation;
this local test does not claim either field run completed.
