# 190 — Keep Paper capture through freshness freezes

Type: runtime correctness / Paper evidence preservation
Status: resolved
Label: ready-for-agent
Blocked by: 186, 189

## Observed failure

Azure pilot `pilot-btc-21` ran the Ticket 189 release and requested a 3,600
second BTCUSDT Engineering Paper campaign. At 2026-12-25 06:27:30 UTC, the
last depth observation was 4.605 seconds past receipt, beyond the unchanged
four-second Paper receive-age bound. The depth event had been received at
06:27:25.890 UTC and admitted at 06:27:29.283 UTC; the following REST aggregate
trade observations were admitted up to 4.451 seconds after receipt. The runtime
correctly latched its frozen dispatch interlock. The runner then returned
`runtime_disabled`, closed the market source with `STOP_REQUESTED`, and stopped
capturing before the campaign deadline.

The campaign stayed supervised until its one-hour deadline, but had only
2,669,332 ms of decision-ready coverage and one simulated Paper dispatch. Its
terminal journal watermark was complete, with no recorded incidents, and the
service had zero restarts. The source capture did not report an external
disconnect. The failure was the runner stopping the Paper worker when a safety
boundary disabled the runtime, despite the frozen posture still allowing
evidence gathering.

## Acceptance criteria

- [x] After a Paper run enters a frozen or interlocked posture, the worker keeps
  recording, admitting, and journaling later market observations until the
  campaign deadline or an explicit stop.
- [x] The freshness refusal and dispatch interlock remain fail-closed. Fresh
  market data does not silently clear the interlock, and no new Paper command
  is dispatched while the runtime is frozen.
- [x] The campaign deadline still stops the worker and produces complete
  terminal capture and journal evidence. A freshness freeze remains visible in
  the worker outcome and decision-ready coverage ends at the freeze boundary.
- [x] A focused regression uses the Paper runner's durable operating-boundary
  path, triggers a freeze, proves later market inputs are retained and
  processed, proves dispatch stays blocked, and proves an explicit deadline
  still ends the capture.
- [x] Non-Paper stop behavior and the four-second depth receive-age, five-second
  depth event-age, and five-second valuation limits remain unchanged.

## Boundaries

- Preserve event ordering, generations, timestamps, admission identities, and
  all existing pilot evidence.
- Do not clear the frozen dispatch interlock automatically or authorize live
  orders.
- Do not change Azure resources, allocation, or memory-guard policy.

## Answer

Paper runs now keep the connector, market admission, and journal processing
alive after a durable disabled boundary. The runtime remains frozen and the
outbox drain continues to reject dispatch. The campaign deadline still sets
the worker stop event; the worker outcome keeps `runtime_disabled` visible,
and the coverage accumulator pauses at the freeze boundary. Non-Paper stop
behavior and all freshness limits are unchanged.

Verification: `python -m pytest gridlab/tests/test_ticket108_binance_runner.py
-q` passed (29 tests); `ruff check` passed for the runner and focused test
module. The new regression exercises a durable-boundary freeze, continued
capture/admission/processing, blocked dispatch, paused decision-ready coverage,
and a campaign deadline. Azure revalidation remains pending; no Azure resource
was changed for this ticket.

