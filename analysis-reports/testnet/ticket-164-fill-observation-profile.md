# Ticket 164 ETHUSDT fill-observation profile

## Preserved historical state

The feature worktree started clean at `df18e7f`. A read-only check of the
previous stopped journal returned `ok` and found a latched STOP interlock,
one placement intent, zero dispatch attempts and zero submitted notional.
The available allocation was 150 USDT with no reservations and no fills.
The historical intent and journal remain intact.

The earlier continuous hour's canonical preview used a reference of
1,462.25, a lower bound of 1,425.69375 and an actual selected BUY at
1,425.69 USDT for 0.0105 ETH, about 2.50% below the reference. Its
retained best bid remained at least 12.90 USDT above the order through
the recorded resting period. This is consistent with the zero-fill
outcome observed in the authenticated records. The record does not
reconstruct the exchange queue. [Prior hour analysis](ticket-164-post-hour-review.md)

## Candidate comparison

The comparison used a bounded Testnet acquisition and a common observation
for all candidates at 07:11:20.7765 CET on 11 December 2026. Bid and ask
were 1,441.36 and 1,441.37 USDT, a 0.0694 bp spread. The 120 completed
one-minute candles spanned 1,441.68 to 1,460.37, with median and maximum
absolute close-to-close moves of 3.246 and 22.192 bp. The last close was
1,441.72. These observations describe price movement. Only authenticated
order/trade records can establish this strategy's fills.

Each comparison used the actual seed builder and initial selector in a
disposable local journal, with no START or exchange order calls. The first
extractor looked up actual BUY prices in a ladder summary that covers
different adjacent pairs. A second bounded acquisition used the economics
of each **actual** selected BUY and its specific paired rung, including
BUY/BUY neighbors where the latter rung is reserved as a paired target.

| Candidate | Rungs | Normal / volatile half-width | Canonical result |
|---|---:|---|---|
| Baseline | 3 | ±2.5% / ±3.0% | One selected passive BUY |
| `five-150` | 5 | ±1.5% / ±2.0% | Refused by the canonical economic gate, with −0.062455046 USDT modeled pair margin |
| `five-100` | 5 | ±1.0% / ±1.5% | Refused, with −0.099817520 USDT |
| **`five-250`** | **5** | **±2.5% / ±3.0%** | **Passed with two selected passive BUYs** |
| `three-100` | 3 | ±1.0% / ±1.5% | Refused, with −0.025114298 USDT |

| Candidate | BUY / ETH | Below bid / ask (bp) | Paired SELL | Net base / sellable ETH | Rise (bp) | Net modeled margin (USDT) |
|---|---|---|---:|---|---:|---:|
| Baseline | 1,405.67 / 0.0106 | 247.613 / 247.681 | 1,441.27 | 0.0105894 / 0.0105 | 253.260 | 0.202884563 |
| `five-250` | 1,405.67 / 0.0106 | 247.613 / 247.681 | 1,423.37 | 0.0105894 / 0.0105 | 125.919 | 0.015122513 |
| `five-250` | 1,441.26 / 0.0104 | 0.694 / 0.763 | 1,459.41 | 0.0103896 / 0.0103 | 125.931 | 0.012488973 |

The venue tick, lot step and minimum notional for the sample were
0.01 USDT, 0.0001 ETH and 5 USDT. The conservative model applied the
0.001 maker rate to BUY quote cost, reduced acquired base before flooring
the paired SELL lot, deducted the SELL fee and charged three ticks of
combined execution allowance and safety margin. Actual commission assets
and amounts come from authenticated fills. [Binance Spot Testnet filters](https://developers.binance.com/en/docs/products/spot/testnet/filters)

`five-250` is the chosen variant of `ethusdt-fill-observation-6h`. The
five geometric rungs use a ±2.5% normal half-width, a ±3.0%
high-volatility and maximum half-width, and zero upward center shift.
The comparison keeps the existing classifier and BUY-only zero-inventory
bootstrap. The live preview must independently pass its fresh quote,
canonical economics, clock and account checks before START.

## Boundaries and verification

The selected profile uses 15 USDT principal per rung, an initial allocation
of 150 USDT and zero ETH, 5 USDT of fee headroom, a 160 USDT managed
capital ceiling, a 25 USDT per-order ceiling, four concurrent managed
orders and at most 60 admitted placement intents. The candidate is bound
into the run, preview and persisted limits. Before an additional BUY can
be admitted, the durable transaction must account for both its own paired
SELL and all outstanding uncovered BUY chains. An admitted SELL counts
once toward the cap. A reconciled unfilled terminal BUY releases its
future SELL obligation while its placement remains spent. A replacement
BUY refused for reserved SELL capacity receives a durable reason.

The recorded tests cover exact cap boundaries with multiple pending
chains, partial BUYs and an already admitted SELL, the six-hour runner
callback through startup and populated summaries, and the first-hour
continue/STOP decisions. The paired-cycle fixture exercises full and
partial authenticated BUY/SELL evidence with fee and allocation checks.

The full comparison file is
`ethusdt-fill-observation-6h-20261211.candidate-comparison-v2.json` in
the canonical checkout's local `.studio/testnet`. SHA-256
`376ec548653c7f62feadd04b1fc4175eb5c7d3375d2b60b99e0ae9815e4ab47e`.

## External preflight and STOP on 2026-12-11

The supervisor pinned implementation `403a8b08363a09cf151fbc19860d2b71b36a0497`.
The 07:16:09.5535 CET preview passed with two maker BUYs at 1,407.88 and
1,443.52 USDT. The saved executable ask was 1,443.69 USDT. Their paired
SELLs modeled margins of 0.015064672 and 0.010898506 USDT. The clock
reported placement ready, with −7 ms measured residual, 375 ms validation
RTT and 538 ms validation uncertainty. The supervisor erroneously read
the preview's selected-order count (two) as the configured ladder size
(five), then reconciled STOP before issuing START. The preserved preview
uses configuration `sha256:b48319ebf6df41b5b920ee950cf67ed97e749cf271ba194b4150d558104152b6`
and digest `sha256:4338c4c3a30359917a8de3bbdd5e897b719b5a45653c03ae316e1c9cd2902d89`.

The corrected supervisor used an unused journal and obtained a fresh
Testnet quote of 1,442.34 bid and 1,442.35 ask at 07:17:00.995 CET,
received at 07:17:01.417 CET. The unchanged canonical maker predicate
refused the 1,443.52 USDT BUY, which was 1.17 USDT above the ask. This
gate requires BUY price strictly below the executable ask. The live
traceback reached the maker refusal line, where an omitted reason-code
registration masked the refusal as `ValueError`. An offline replay of
the saved market evidence and canonical seed reproduced the exact values
and `FILL_PROFILE_BUY_NOT_PASSIVE` through the same planner. The replay
used a copied journal, supplied a historical safety decision time and
isolated account freshness from the later STOP overlap. It did not contact
the venue. Both profile refusal codes are now registered and the regression
asserts that the refusal payload retains its details and declares no order
actions. The maker predicate is unchanged.

Authenticated STOP and independent read-only SQLite checks verified both
journals had zero admitted placements, zero submitted USDT, zero bindings,
zero executions and zero open managed orders or unresolved commands. The
second journal records an applied STOP at 07:17:12.080 CET. Its managed
allocation ended with 150 USDT available, zero ETH, zero reservations, zero
fees, zero realized result and no inventory to value. All 60 placement
slots went unused. Order acknowledgment, fill timing, and working-order
price distance therefore have no samples. There was no active scoring window
or first-hour decision. Six-hour endurance and external fill/accounting
coverage remain pending. The recorded BUY/SELL integration results are
fixture-based and support no claim about strategy profitability.

The local machine-readable preflight artifacts use the
`ethusdt-fill-observation-6h-20261211-run` and
`ethusdt-fill-observation-6h-20261211-session` stems in `.studio/testnet`.
Both retain configuration, reconciled STOP evidence and isolated journals.
The first also retains the preview JSON. The second STOP JSON SHA-256 is
`6b47749b5f408ae5711d07310d92682aa90b600243bc9fb928465d6f598520b6`.

## Authorized external continuation from 3efa757

The fresh preview passed on December 11, 2026 at 07:32:25 CET. Its
configuration was `sha256:7b457186971dab588267ff6bb88b11f7d7d6d86ea8c9c3d9b35108cbf011dd8d`
and its digest was `sha256:af14eb2bd95774926b9309e506abe7a40e30c9ae0dc29dd3ae0b6160753044e7`.
The 15/150 USDT profile retained 5 USDT fee headroom, the 160 USDT
capital ceiling, the 25 USDT per-order ceiling, four concurrent orders
and 60 placement intents. Preview clock evidence was placement-ready
with 15.5 ms corrected residual, 407 ms validation RTT and 441 ms validation
uncertainty. The two previewed maker BUYs were 0.0106 ETH at 1,409.03 USDT
and 0.0103 ETH at 1,444.70 USDT. The respective modeled paired SELL margins
were 0.015030302 and 0.010960112 USDT.

START applied at 07:32:46.728 CET. The runner admitted two placement
intents. Binance accepted the first BUY, native order `2083201` and client
order `gl6814e774f61537c6f8e8f0d021d657a5`, for 14.935718 USDT. The
second intent had zero dispatch attempts and remains behind the STOP
interlock. The runner raised
`RuntimeError: Testnet public market pump emitted an unrecognized record`.
Its terminal monitor covered 3.312 seconds before STOP. It measured
0.204 seconds ready and 0.594 seconds known unavailable. The incomplete
window has no readiness percentage, five-minute milestone or first-hour
decision.

The first durable STOP applied at 07:32:50.072 CET and the venue
recorded the order canceled at 07:32:50.413 CET with zero executed
quantity. Authenticated recovery overlap completed at 07:33:04.9945 CET
with zero open managed orders, unresolved commands, unresolved bindings
or unmanaged balance changes. A separate read-only journal check passed
integrity and allocation invariants, found no executions, and confirmed
150 USDT available, zero ETH inventory, and a zero-quantity reconciled
terminal reservation. Fifty-eight placement slots remained. There were
no commissions, fills or completed cycles. External fill coverage and
endurance qualification remain pending.

The active Testnet connector emits an accepted
`BinanceDepthSnapshotRecord` when its depth bridge finishes. A book ticker
can satisfy startup before this marker reaches the active runner. The
active consumer previously treated this normal connector record as
unknown. Feeding an accepted snapshot through the six-hour runner fixture
reproduced the exact exception. The original traceback did not retain the
live record's type, so the snapshot attribution is inferred from the
enabled connector streams and the reproduced failure. The runner now
consumes that marker without publishing a quote or changing readiness.
An unrecognized type still causes STOP and appears by name in the error.
The focused runner, monitor, REST-fallback and STOP selection passed
22 tests and three subtests. The correction has only local verification.

The local evidence stem is `ethusdt-fill-observation-6h-20261211-3efa757`
in `.studio/testnet`. Terminal monitor JSON SHA-256 is
`e6077a12c16d080d8e0c0e1994e1099bb76ae5ab27f795b6372d5fd50003fd12`.
Authenticated STOP JSON SHA-256 is
`103752239bc57c622039cfb0fa8d38ce0c80c4344a03d67ca9203f4c5f3893ec`.
