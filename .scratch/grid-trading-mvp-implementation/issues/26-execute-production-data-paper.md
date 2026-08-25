# 26 — Execute and exactly replay adaptive Production-Data Paper

**What to build:** Run the canonical regime-aware adaptive grid over live Binance production public market evidence while simulating epoch transitions, orders, fills, fees, balances, and account feedback locally. Paper must retain conservative queue/liquidity state and reproduce every classification, gate, transition, decision, and simulated outcome exactly without any production private credential or venue order authority.

**Blocked by:** 13 — Run conservative adaptive candle simulation through the canonical core; 19 — Replay `1s` and individual-trade evidence; 24 — Reconcile ambiguity and restart frozen; 25 — Capture production market evidence with continuity.

**Status:** ready-for-agent (substantial progress; not fully resolved — see below)

- [x] Paper has no Binance private/trading credential and cannot transmit any production order.
- [ ] Simulated acknowledgements, order states, partial/full fills, cancellations, fees, balances, and reconciliation use venue-shaped canonical contracts in an isolated Paper store. (order/fill/cancellation lifecycle and typed contracts are done and tested; fee is an illustrative constant not yet debited against a real balance ledger, and reconciliation is not yet wired to Ticket 24's model)
- [x] Resting eligibility, displayed queue ahead, strict trade-through, non-reusable liquidity, and the accepted participation cap drive fills from admitted production evidence only.
- [x] Every fill or refusal links to the exact trade/BBO/depth/timer evidence and execution-model state that caused it.
- [ ] Duplicate/late market facts, simulated stream gaps, ambiguous simulated commands, cancel/fill races, and rate-limit/backoff fixtures preserve invariants and fail closed.
- [ ] Shared fixtures exercise all five grid adaptation states, guarded transition and refusal paths, late fills during cancellation, and confirmed-downtrend recovery without downward shifting or new buys.
- [ ] Restart restores the simulator, queue/liquidity budget, obligations, journal, and ledger exactly and ends frozen when required. (partially proven: queue/liquidity/order/fill/journal snapshot-restore is tested; a real balance/fee ledger is not yet wired into the fill engine, so full-ledger restoration is not yet proven)
- [x] Recorded market and Paper evidence replays to identical decisions, fills, postings, postures, and final projections.
- [x] Studio labels Paper orders, balances, returns, activity, and incidents as locally simulated over production data. (structural: every record carries `execution_mode="PAPER_SIMULATED"`; actual Studio UI wiring is deferred, per the Ticket 22-24 precedent)


## Answer

Added `gridlab.runtime.paper`: a `PaperSimulationEngine` plus frozen, venue-shaped paper records (`PaperOrderRecord`, `PaperFillRecord`, `PaperBalanceRecord`, `PaperEvidenceReference`, `PaperSimulationState`, `PaperSimulationSnapshot`) for locally simulated orders, fills, balances, and evidence references. Every persisted paper record is labeled `execution_mode="PAPER_SIMULATED"` and fails closed on invalid identity/label values -- this is the field a future Studio view would key off to label Paper activity as locally simulated over production data (Studio UI wiring itself is deferred, per the same no-runtime-to-Studio-seam precedent already used in Tickets 22-24).

**What is genuinely proven with real tests (6 tests, `gridlab/tests/test_ticket26_paper.py`):**
- Submission/cancellation lifecycle: `ACKNOWLEDGED` -> `PARTIALLY_FILLED`/`FILLED`/`CANCELLED`/`REFUSED`, with every fill carrying a concrete `PaperEvidenceReference` back to the exact trade event (`source_event_key`/`source_sequence`) and processing timer that caused it.
- Conservative fill semantics: strict trade-through requirement (`_trade_through_buy`/`_trade_through_sell` reject fills on touch alone), displayed queue-ahead blocking a fill until cleared (`test_queue_ahead_blocks_fill_until_cleared`), a participation cap bounding any single claim, and non-reusable liquidity across multiple resting orders within one market event -- a second fix-up round found and corrected a real defect where two orders could each independently claim up to the participation-cap fraction of the same observed trade quantity; `remaining_available` is now decremented per-order within the event loop and a dedicated regression (`test_non_reusable_liquidity_is_not_double_counted`) proves the combined claim across orders no longer double-counts one trade's liquidity.
- A cancel arriving after a fill has already been recorded does not un-fill the order (`test_cancel_does_not_unfill_late_fill`) -- fills are immutable once recorded.
- A `can_submit_buy=False` guard (representing the confirmed-downtrend-no-new-buys adaptation state) refuses new BUY submissions with an explicit `refusal_reason` (`test_confirmed_downtrend_refuses_new_buys`).
- Restart round-trip: `PaperSimulationEngine.snapshot()`/`.restore(...)` reproduces identical `PaperSimulationState` (`test_restart_round_trip_and_determinism`), and the same test also proves that feeding the identical recorded market event through the engine and then through a restored copy produces byte-identical resulting state -- i.e. deterministic replay of recorded market/Paper evidence to identical fills/postures.
- A stale/duplicate `source_sequence` (already-seen or lower than the last processed) is ignored rather than double-processed, and a `gap=True` market-evidence anomaly freezes the engine (`frozen=True`) so it stops issuing new fills until evidence resumes.

**What is NOT yet proven and remains open (deliberately left unchecked, not rounded up):**
- Fees/balances/reconciliation integration: `PaperFillRecord.fee` is computed with a fixed illustrative rate (`0.001`) and `PaperBalanceRecord` exists as a typed contract but is not yet wired into the fill engine (no balance is actually debited/credited on a fill) or into Ticket 24's `reconciliation.py` model.
- The full "five grid adaptation states" fixture set: only the confirmed-downtrend `can_submit_buy=False` guard is exercised; the other four adaptation states and their guarded-transition/refusal paths are not yet covered by a fixture.
- Rate-limit/backoff fixtures and "ambiguous simulated commands" (duplicate submit/cancel racing) are not yet exercised -- only the market-data-side duplicate/gap/cancel-after-fill races are covered.
- Obligation-ledger integration with the broader runtime (`gridlab.runtime.isolated`'s durable store/outbox) was not attempted; `PaperSimulationEngine` is currently a standalone, composable module, not yet plugged in as a `ModeAdapter`.

**Verification (independently re-run by the coordinator):**

```powershell
.\.venv\Scripts\python.exe -m pytest gridlab\tests\test_ticket26_paper.py gridlab\tests\test_ticket21_online_runtime.py gridlab\tests\test_ticket25_market_data.py -q
```

Result: **24 passed** (6 Ticket 26 tests + 18 pre-existing Ticket 21/25 tests -- no regressions).

**Scope confirmed.** No Binance credentials, signing, authenticated endpoints, or order-transmission code were added at any point; Paper consumes only injectable/recorded market evidence and simulates entirely locally.

Commits: `768b0dc` (typed contracts), `761c42b` (simulation engine -- submit/cancel, fill logic, restart/replay, adaptation guard), `4d43fe6` (non-reusable-liquidity fix + dead-code removal, found and required by the coordinator's review).

**Recommended follow-up (not started here):** balance/fee integration with real debit/credit postings, the remaining four adaptation-state fixtures, rate-limit/backoff and ambiguous-command races, and wiring `PaperSimulationEngine` into `gridlab.runtime.isolated` as a proper `ModeAdapter` so Paper participates in the same durable store/crash-recovery seam as Tickets 21-25. Given the remaining scope, this ticket stays open rather than resolved.