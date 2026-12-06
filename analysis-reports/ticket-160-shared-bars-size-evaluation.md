# Ticket 160 — Shared market bars size evaluation

## Decision

This bounded format prototype used market bars, equity curves, and grid evidence from 16 canonical engine replays with grid levels 4 through 19 over one verified 1,440-bar manifested range. The surrounding `_completed_trial()` fixtures retain fixture-derived parameters, configuration identities, and some summary sections that do not describe those configurations. Therefore byte totals are not representative production Search artifact-family totals. Inline artifacts retained **1,494,424 payload bytes**; the versioned shared-market representation retained **961,065 bytes**, saving **533,359 bytes (35.6899%)**. SQLite database size fell from 2,154,496 to 1,667,072 bytes (−487,424 bytes, −22.6236%).

## Input and limits

- Manifest dataset ID: `093cb74b8567f0530d782c5de791778ec8f2783fb8e2567402355e15eb98721d`.
- Canonical range identity: `0dae451062e9076774d740defda83953e602f8713df23198f03431b9eba51eb7` (matches Ticket 156 evidence).
- Ordered OHLCV content SHA-256: `a45837f787e330c1c2d1942c752ac57e3eb8b36b08c743c195288bf970f548cc`.
- The canonical manifested loader verified the manifest, archive source, checksum evidence, Parquet checksum/schema, row count, and ordered candle sequence before replay.
- The 16 grid-level configurations ran through the canonical engine and evidence builder. Both storage forms preserved result IDs and artifact IDs. The exact-bar reader expanded all 16 trial artifacts to the same OHLCV rows and preserved each performance close curve.
- This is a bounded artifact representation and SQLite payload measurement. It does not measure production Search, broad economic robustness, profitability, strict replay readiness, capacity, or trading authority.

## Retained bytes

| Storage measure | Existing inline chunks | Shared market chunks |
|---|---:|---:|
| Compressed sections | 930,728 | 866,072 |
| Exact-bar payloads | 563,696 | 94,993 |
| Shared OHLCV chunk | 0 | 33,633 |
| Per-trial equity/anchor chunks | 0 | 61,360 |
| Total retained payload bytes | 1,494,424 | 961,065 |
| SQLite database file | 2,154,496 | 1,667,072 |

Canonical raw OHLCV JSON content is **199,342 bytes per artifact**. For 16 inline trials, the 15 repeated copies represent **2,990,130 duplicated logical bytes** after the first copy. Per-trial retained payload, excluding the one family-level shared OHLCV chunk: inline section/exact-bar min/median/max **93,395 / 93,402 / 93,409 bytes**; shared section/trial-value min/median/max **57,958 / 57,965 / 57,972 bytes**. The family-level shared OHLCV chunk is counted once at **33,633 bytes**.

The shared representation retains common OHLCV once and keeps trial-specific values per artifact. The close curve is represented by an identity-bound reference to shared OHLCV. Result and artifact identities were unchanged; the section manifest is versioned by design.

## Encoding and verification

Encoding plus hashing for one full family over three repetitions: baseline median **3.148698s** (3.207359, 2.983037, 3.148698); shared median **4.563058s** (4.543069, 4.563058, 4.720446). This run does not show an encoding speed improvement.

Exact result-ID equality: `True`; artifact-ID equality: `True`. Exact-bar expansions: `16/16`. The repository report write remains denied to Python (`PermissionError`); the report was updated through the patch workflow.

## Reproduction

Run from the repository root with the repository Python environment:

```powershell
.\.venv\Scripts\python.exe tools\measure_ticket160_shared_bars.py --manifest <path-to-verified-manifest.json>
```

The evaluator compares separate temporary SQLite databases, first with the v1 inline writer and then with the versioned shared writer. It runs no Search service, network acquisition, or economic gate.
