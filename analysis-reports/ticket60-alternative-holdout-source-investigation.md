# Ticket 60 alternative holdout source investigation

## Finding

No alternative historical market-data source can currently be demonstrated as an untouched, valid Ticket 60 promotion holdout. This is a metadata/source-document finding only: no holdout values were read and no holdout was run. The operator delegated a better calendar choice on 2026-12-03. The planned choice is the future half-open UTC interval `[2027-01-01, 2028-01-01)` for the eventual exact Binance Spot symbol. This is a reservation, not an `UNSEEN` classification or qualification result.

The known exposure inventory records Tickets 49–51 using `[2021-07-01, 2026-07-01)` for five EUR Spot symbols, and Ticket 112's separate archive-wide `evidence_and_audit` response as `UNKNOWN` because its exact range cannot be established. Ticket 114 requires an exact source-lineage, symbol, interval, and derivation-policy review; absent/conflicting lineage is not `UNSEEN`. A different derived dataset identity cannot itself establish novelty. See [`holdout-exposure-inventory.md`](holdout-exposure-inventory.md) and [Ticket 114](../.scratch/grid-trading-mvp-implementation/issues/114-prevent-reuse-of-historically-exposed-range-as-unseen-holdout.md).

The production archive implementation admits official Binance Spot `1m` klines from Binance Vision, verifies official checksum sidecars, and binds source objects and normalized snapshots to identities ([`binance_archive.py`](../gridlab/src/gridlab/data/binance_archive.py), [`binance_panel.py`](../gridlab/src/gridlab/data/binance_panel.py)). Binance's own public-data repository documents that Spot klines come from `/api/v3/klines`, Spot aggTrades from `/api/v3/aggTrades`, archive files carry checksums, and archive files can be updated: [Binance Public Data README](https://github.com/binance/binance-public-data/blob/master/README.md). Those facts support source authenticity and acquisition integrity, not whether a historical date range escaped prior internal inspection. Changing from klines to aggTrades would also fail to establish the required official minute-tier holdout by itself, and would need its own derivation and exposure-lineage review.

## Planned prospective calendar

The planned `[2027-01-01, 2028-01-01)` interval avoids reusing the known Ticket 49–51 interval by calendar position. Its immediately preceding 48 complete development months would be `[2023-01-01, 2027-01-01)`, subject to quality approval and a freshly frozen candidate-selection procedure. The holdout is future data as of this investigation, so there are no source files, checksum manifests, completeness results, or event-sequenced replay evidence to review yet. It is not demonstrated `UNSEEN`, available, complete, or qualified. Before any evaluation, the exact symbol and official Binance Spot `1m` source lineage must be acquired and verified, the twelve complete UTC calendar months and event sequence must be established, and the Ticket 112 audit uncertainty must be resolved for that source lineage/range (or the exposure snapshot must otherwise provide a reviewed exact-range basis). The candidate and selection procedure must be frozen before any 2027 holdout evidence is inspected; if this embargo cannot be maintained, the planned calendar must be revisited rather than silently shifted.

## Missing evidence

- No documented second source has an auditable lineage, exact-symbol official Spot `1m` coverage, checksum/normalization identity, and event-sequenced holdout record shown to be untouched.
- The Ticket 112 archive-wide audit interval remains unknown in the current inventory; its Search-job `holdout_exposed=false` does not attest that separate response.
- The future interval has no data or quality/completeness evidence yet.

Therefore, the historical-source alternative cannot be demonstrated from current repository metadata. The planned future interval is a better calendar choice than selecting another historical range, but still requires source and exposure review before use.
