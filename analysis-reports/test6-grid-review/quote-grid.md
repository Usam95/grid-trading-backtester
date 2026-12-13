# Test6 BTCEUR · €250 quote-only comparison

## BUY-first follow-up

The same command now runs four cases. For all 525,600 minutes per case, replay matched the separate Testnet decision session supplied with identical market and execution evidence. The two default results below reproduced exactly.

| Variant | Bootstrap | Equity | Drawdown | Cycles | Fees | BTC | Average acquisition price before fees | Closing value |
|---|---|---:|---:|---:|---:|---:|---:|---:|
| C | Off | €248.13 | 9.08% | 306 | €11.75 | 0.0008 | €94,633.83 | €53.27 |
| C | On | €246.97 | 9.20% | 306 | €11.78 | 0.0008 | €94,881.57 | €53.27 |
| D | Off | €223.01 | 17.41% | 511 | €19.66 | 0.0016 | €93,573.27 | €106.53 |
| D | On | €218.01 | 17.74% | 372 | €14.70 | 0.0016 | €93,573.27 | €106.53 |

GridBudget defaults to bootstrap off. Opting in shifts the initial 12 levels up one rung so one of the three bids is at the anchor with a sell level above. This changes initial geometry as well as entry timing. A fill is never assumed. Order principal is capped at the target and the remaining unreserved quote asset divided by unused slots including fee headroom. Quantities round down to the venue step. Orders below minimum notional are skipped.

TestnetApplicationStartupSession.start_quote_grid_preview initializes the shared session from 60 admitted minutes and configured USDT limits. The preview test uses a fixture. The connected START and order submission path still uses its existing canonical plan. The four BTCEUR replays do not certify connected execution.

## Original baseline

Run `python tools/compare_test6_quote.py .tools/test6-review-58.sqlite3` from the repository environment. The script pins the original test6 artifact, dataset and range identities, verifies compressed and raw chunk digests and checks all 525,600 consecutive UTC minutes from February 1, 2025 to February 1, 2026 exclusive. No Studio job or trading connection is created.

| Variant | Ending equity | Net return | Maximum drawdown | Buys | Paired cycles | Fees | EUR left | BTC held |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| C | €248.13 | −0.75% | 9.08% | 310 | 306 | €11.75 | 194.8610 | 0.0008 |
| D | €223.01 | −10.80% | 17.41% | 519 | 511 | €19.66 | 116.4752 | 0.0016 |

Closing BTC mark €66,583.08. Remaining base holdings contributed €53.27 and €106.53 respectively. No terminal disposal. D trailed by €25.12 after fees, including €7.91 more fees. Adding back paid fees on the same fills still leaves D behind by €17.21. This arithmetic does not simulate a fee-free strategy. Prefer C as the research baseline. Neither recovered the full allocation on this sample.

## Decisions and assumptions

Start with EUR only. After 60 closed minutes, anchor 12 arithmetic levels at the close and below. Up to three resting buys target €25 each rounded down to 0.0001 BTC, minimum €5, tick €0.0001. Protect €50 including reservation for buy fees. Eight combined acquisition slots count resting buys and outstanding paired rung sells. A full buy schedules the next higher sell. Partial fills wait for completion. Filled sells release slots for the highest eligible unoccupied bids below the close. Refresh the anchor hourly when flat and price is more than one step above the grid, after acknowledged cancellations. Outstanding pairs retain their original terms.

C uses 0.5% spacing. D sets spacing when building a grid to the larger of 0.3% (two 0.1% fees plus 0.1% margin) and four times mean one-minute true range over 60 minutes divided by close. Hourly, pause bids on declines of at least two current widths, otherwise limit slots to four at widths of 1% or higher. Existing inventory can exceed a reduced cap. These are engineering defaults, without optimization.

This standalone replay assumes full resting fills on touch, opening price improvement on gaps, next-minute eligibility, immediate cancellation acknowledgements and 0.1% EUR commissions. No queue, latency, market orders or additional slippage. Drawdown uses minute-close equity. Every minute compares the entire decision state with a separate Testnet session consuming typed klines and synthetic execution reports for the same fills. The check covers decision consistency only. The connected USDT launcher, durable recovery, real venue terms and Studio strategy selection remain outside this offline path. Never dispatch these session keys directly. Reconcile non-EUR fees or unexpected execution states before resuming.
