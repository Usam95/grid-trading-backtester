# 176 — Version and verify historical replay assumptions

Type: correctness / execution identity / historical input integrity
Status: resolved
Label: ready-for-agent
Blocked by: None

## What to build

Let a researcher tell which simulation policy produced each result and detect when supposedly equivalent runs model different behavior. Close the direct chronological-input gap and verify that a failed grid plan replacement leaves truthful order, reservation and inventory evidence.

The audit observed reversed and duplicate timestamps admitted by the direct engine, opposite resting-order sequences selected by candle close, and a synthetic cancel-all followed by an unfunded replacement leaving the old BUY canceled. The funded and unfunded transitions must be checked through the actual supported strategy paths. D1 conservative matching and the strict canonical candle helper have distinct existing contracts.

## Acceptance criteria

- [ ] Reject reversed and duplicate timestamps at the shared direct replay boundary before strategy preparation or bootstrap. Any supported compatibility normalization is explicit and identity-bearing. Strict replay refuses known incomplete or unverified bars. A direct OHLC source that cannot prove closure is identified as such.
- [ ] Persist and display the effective next-bar policy, touch or penetration, gap reference, volume participation, ordering policy, fee asset and rates, slippage and active venue-rule identity. Use the same versioned contract in direct or Studio execution when their semantics are equivalent. Keep existing D1 defaults and distinguish the strict canonical helper unless a separate policy change is approved.
- [ ] Demonstrate decision and economic parity between supported reference and compiled paths on equivalent inputs. Compare strategy intents with the existing offline canonical/runtime adapters when configuration and inputs are equivalent. Record precise scope and reasons for any supported policy differences, including fill or STOP behavior.
- [ ] For an unfunded replacement, the historical strategy records an explicit refusal or safe transition state. Valid exposure-reducing recovery obligations and all allocations, reservations, fees and retained inventory reconcile. An unfunded grid plan epoch cannot be reported active.
- [ ] Changed effective assumptions or a revised admitted dataset/range cannot reuse a prior immutable artifact. Earlier artifacts remain readable with their original identity.

## Focused regression tests

- [ ] Extend Ticket 124's engine input regression with reversed and duplicate timestamps. Add one strict closed-bar fixture and one explicitly incomplete bar rejected by the source-facing replay route.
- [ ] Exercise the same small Spot trace through direct and Studio execution and the supported reference/compiled variants. Cover next-bar eligibility, touch versus penetration, resting-limit gap versus gap-through STOP, and both resting sides touched. Freeze which outputs must match and expose the chosen ordering.
- [ ] Reuse the venue-quantized paired-cycle and native fee fixtures to compare accepted quantity, fee asset, remaining reservation and marked inventory. Include a small partial fill and an untradeable residual without fabricating a cycle.
- [ ] Trigger an actual legacy drift replacement and an actual regime-aware transition with insufficient funds. Assert the rejection, zero superseding unfunded placements and reconciliation of old obligations and retained inventory.
- [ ] Alter one fee/fill field and one admitted dataset revision independently. Assert that artifact reuse misses for each change and succeeds for exact repeated inputs.

## Reuse and boundaries

Use the established contracts and regressions from Tickets 12, 13, 100, 112 and 119–128. This extends them to the audited research paths rather than reopening their resolved work. Ticket 100's separately gated economic-impact exercise is outside this scope. Use small offline fixtures and existing venue-rule examples. No online calls, holdout access or optimization campaign.

## Answer

Direct replay rejects reversed and duplicate timestamps before preparation or funding. The archive had an existing closed-minute check, now covered with a complete and incomplete candle in one source fixture. The shared effective execution contract distinguishes Spot and other market types, optimistic matching and D1, source closure, maker and taker rates, fee asset, slippage, effective venue rules and ordering. Studio persists it and the exact Performance partition exposes it. The standalone strict candle helper retains its own contract.

The legacy drift path validates a Spot replacement before cancelling the old ladder, against the owned allocation after its managed reservations release. Actual legacy and regime-aware refusal fixtures preserve the active epoch and recovery obligations. The venue-quantized reference/compiled and canonical native fee fixtures passed. Direct facade and Studio route parity was checked on identical synthetic input, with policy identity and metrics compared. Evidence identity tests cover changed settings and inputs. Parity is scoped to the exercised historical adapters and offline canonical fixtures. No live venue equivalence is inferred.
