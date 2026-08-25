# Gridlab documentation

Gridlab is a Binance Spot grid-trading research and operations system. This site
explains its architecture, safety boundaries, domain language, and engineering
practices.

!!! warning "Evidence, not a profitability promise"

    Backtests and research results are evidence-producing workflows. They do not
    guarantee future profit and do not authorize trading with real funds.

## Choose a reading path

| Reader | Start here | Outcome |
| --- | --- | --- |
| New maintainer | [Architecture overview](architecture/index.md) | Understand the system boundary and which capabilities exist today. |
| Engine or research developer | [Building blocks](architecture/05-building-blocks.md) | Find the authoritative engine, research, data, and evidence responsibilities. |
| Runtime or infrastructure developer | [Runtime view](architecture/06-runtime-view.md) | Understand isolation, recovery, reconciliation, and trading authority. |
| Operator | [Deployment view](architecture/07-deployment-view.md) | Distinguish local research, a Production-Data Paper Run, a Testnet Run, and live trading. |
| Domain reviewer | [Glossary](architecture/12-glossary.md) | Use the canonical trading and operations vocabulary. |

## Documentation status

Pages distinguish three kinds of claims:

- **Implemented** — supported by current code and focused verification.
- **Accepted design** — a normative target that may still require implementation
  or deployment evidence.
- **Historical** — retained research or audit evidence, not a current system
  contract.

The [arc42 architecture](architecture/index.md) is the navigation spine. Detailed
specifications, tickets, reports, and source code remain their own artifacts and
are linked or cited rather than copied into the architecture pages.
