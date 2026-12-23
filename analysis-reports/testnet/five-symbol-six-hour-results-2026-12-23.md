# Five-symbol Testnet observation

Campaign `24045bbcf720418a8f5f891f36603b30` on `73726e71ef47e938235b85de55b558657132980e`.

State **STOPPED**, reason **deadline**, reconciled **True**.
Observation began 2026-12-23T07:34:35.612500Z and ended 2026-12-23T13:35:24.648500Z.
Requested duration 21600 seconds. Recorded elapsed 21600.0 seconds.

## Financial evidence

Executions 0; unique symbol/trade IDs 0.
Unexplained differences 0; unsettled deltas 0.
Fees by asset {}.

| Symbol | BUY fills | SELL fills | Completed cycles | Open inventory lots | Epochs | Realized quote result |
|---|---:|---:|---:|---:|---:|---:|
| BNBUSDT | 0 | 0 | 0 | 0 | 3 | 0 USDT |
| BTCUSDT | 0 | 0 | 0 | 0 | 3 | 0 USDT |
| ETHUSDT | 0 | 0 | 0 | 0 | 3 | 0 USDT |
| SOLUSDT | 0 | 0 | 0 | 0 | 3 | 0 USDT |
| XRPUSDT | 0 | 0 | 0 | 0 | 3 | 0 USDT |

## Monitoring

Write failures 0; monitor error None.
Readiness intersection: `{"known_coverage_percent": 99.997394, "passes_first_hour_checkpoint": false, "passes_threshold": false, "ready": 21420.184, "ready_percent_of_campaign": 99.167519, "ready_percent_of_elapsed": 99.167519, "refused": 179.253, "unknown": 0.563, "unknown_observed_seconds": 0.563}`.
Adaptation events by phase: `{"ACTIVE": 10, "CANCELLING": 10, "RECONCILED": 12}`.

## Evidence identities

- `status.json` SHA-256 `078923e880e9531d6531332ef22ee19e8627b33c4e01da87cc6973a23f1d82eb`
- `financial-terminal.json` SHA-256 `12394d5b952f95b7f9998596b07288dd6171c3299ecc0e7f34376dc5dc99a8c7`
- `readiness.terminal.json` SHA-256 `9ae331d38520b1fac4c295df2f5909824d0b9d42004ce50c95cdf9eb77c944bf`
- `opening.json` SHA-256 `fa68dc6d5d19e1c382609d465a78c17471f2f83628d8802f82d382ed4904e38c`
- `retained-custody.json` SHA-256 `113a22337bd1884323e49cb2dfd25c55429e7771afc9640a4d0b9ab66bcbacee`

The 500 USDT budget per grid comprises 250 active and 250 protected reserve.
Reported fills and cycles are exchange observations. Retained inventory remains attributed.
