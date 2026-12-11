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
