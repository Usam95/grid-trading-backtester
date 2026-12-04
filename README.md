# Backtester

This is the canonical implementation repository for the grid-trading system.
The venue-independent engine and research foundation live in `gridlab`; the
product and FastAPI boundary live in `gridlab-studio`.

## Documentation

Start with the [Gridlab documentation portal](docs/index.md). Its tailored
arc42 architecture separates system building blocks from local research,
Production-Data Paper Run, Testnet Run, and live-trading profiles. See the
[documentation guide](docs/contributing/documentation.md) to preview or verify
the Material for MkDocs website locally.

Run the complete reproducible Ticket 01 baseline from the repository root:

```shell
python tools/verify_baseline.py
```

The command bootstraps the pinned `uv` version when necessary, synchronizes the
exact committed lock without editable installs, checks version and architecture
contracts, and runs the canonical engine and Studio suites.

The old `backtester_old`, `grid-backtest-core`, and `grid-backtest-saas`
repositories were removed from the workspace on 2026-12-04, including their
nested histories and local data archives. Older reports retain historical path
references; they are not current source locations, runtime dependencies, or
alternative authorities.
