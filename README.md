# Gridlab Backtester

Gridlab is a personal research and operations system for Binance Spot grid trading.
It replays historical market data so you can trace how orders, fills, and fees
change base holdings and quote asset balances over a run.

The starting scope is one active grid on one symbol. For BTC/EUR, a buy spends
EUR to acquire BTC. A paired rung sell draws from the BTC held by the grid.
When reviewing a run, check the remaining grid inventory alongside completed
cycles to understand the full result.

**Backtests cannot guarantee future returns.** Completing a research project or
selecting a candidate grants no authority to start a Paper, Testnet, or live run.

## Run locally

Run the commands below from the repository root. The workspace pins Python
`3.12.10` and uv `0.11.16`. Both Studio frontends use Node.js `24.14.0` and
pnpm `11.9.0`.

### Check the engine

Install the locked Python workspace and run the allocation accounting tests.
This check needs no market archive, exchange credentials, or frontend build.

```sh
uv sync --frozen --all-packages
uv run --no-sync python -m pytest -q gridlab/tests/test_allocation_accounting.py
```

### Start Studio

Build both React frontends before starting FastAPI. The server reads their
static files from disk, so rebuild the affected frontend after changing its source.

```sh
pnpm --dir gridlab-studio/frontend-research-v2 install --frozen-lockfile
pnpm --dir gridlab-studio/frontend-research-v2 run build
pnpm --dir gridlab-studio/frontend-typed install --frozen-lockfile
pnpm --dir gridlab-studio/frontend-typed run build
uv run --no-sync python gridlab-studio/run.py --no-open
```

| Open | What you can do |
| --- | --- |
| [Research Studio V2](http://127.0.0.1:8000/research-v2/) | Create or open a project, inspect data coverage, and review research evidence. |
| [Operations Studio](http://127.0.0.1:8000/studio/) | Inspect operational state and preview controls. Runtime commands require a configured and admitted gateway. |

Use `--port 8011` if port 8000 is busy and adjust the URLs accordingly.
Press Ctrl+C to stop the server.

## Review a research project

1. **Data** — Check the symbol and date range. Descriptive analysis can show
   gaps. Strict replay requires continuous verified coverage for the requested interval.
2. **Research** — Review the configuration and readiness checks before starting
   a job. If Search is blocked, inspect the reported reason before proceeding.
3. **Results** — Check which inputs produced the run and which gates passed or
   failed. A completed job can still fail an economic gate.
4. **Candidates** — Review eligibility against the project's specific Search
   job. Marking a project complete cannot make an ineligible candidate eligible.

## Where to look in the code

| Path | Responsibility |
| --- | --- |
| [gridlab/src/gridlab](gridlab/src/gridlab/) | Venue-independent strategy decisions, execution, accounting, replay, and research metrics |
| [gridlab-studio/backend](gridlab-studio/backend/) | FastAPI contracts, archive verification, durable jobs, and evidence checks |
| [frontend-research-v2](gridlab-studio/frontend-research-v2/) and [frontend-typed](gridlab-studio/frontend-typed/) | Research and Operations interfaces that display backend calculations and decisions |
| [gridlab/tests](gridlab/tests/) and [gridlab-studio/tests](gridlab-studio/tests/) | Engine behavior and Studio API contracts |

## Documentation and verification

- Start with the [documentation portal](docs/index.md) for architecture and
  [deployment profiles](docs/architecture/07-deployment-view.md).
- Use the [context map](CONTEXT-MAP.md) for domain vocabulary and the
  [decision records](docs/adr/) for design rationale.
- Follow the [documentation guide](docs/contributing/documentation.md) to
  preview or verify the MkDocs site.
- Run `uv run --no-sync python tools/verify.py` to select checks from the
  working-tree changes. See the [verification strategy](docs/testing/verification-strategy.md)
  for focused profiles and the complete release gate (`python tools/verify_baseline.py`).
