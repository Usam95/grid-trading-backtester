# 3. Context and scope

**Status:** local research boundary implemented; online/cloud boundary is an accepted target unless stated otherwise

## Business context

```mermaid
flowchart LR
    Operator[Operator]
    Gridlab[Gridlab system]
    Archive[Official and captured market evidence]
    Binance[Binance Spot]
    Azure[Azure services]

    Operator -->|configure, review, authorize| Gridlab
    Archive -->|candles, trades, manifests| Gridlab
    Gridlab -->|bounded venue commands| Binance
    Binance -->|rules, orders, fills, balances| Gridlab
    Gridlab -->|backups, evidence, diagnostics| Azure
```

The operator prepares research, evaluates evidence, admits candidates, and makes
explicit safety and activation decisions. Binance is authoritative for venue
rules and authenticated venue outcomes. Azure supplies the accepted online
execution and protection boundary; it does not grant trading authority.

## Technical context

```mermaid
flowchart LR
    Browser[Typed Studio frontend]
    API[FastAPI Studio backend]
    Engine[gridlab engine and research]
    Gateway[Control gateway]
    Runtime[Mode-isolated online runtime]
    Venue[Paper, Testnet, or live mode adapter]

    Browser -->|typed HTTP contracts| API
    API --> Engine
    Browser -. authenticated Operations workspace .-> Gateway
    Gateway -->|authenticated idempotent commands| Runtime
    Runtime --> Venue
```

The Studio backend owns calculations, dataset identity and readiness, jobs,
evidence, and gate outcomes. The browser renders typed backend facts. The online
runtime owns durable command processing, venue interaction, reconciliation, and
online safety state. The gateway authenticates, scopes, and forwards operator
requests; it is not a financial or trading-policy authority.

The dotted browser-to-gateway edge is an **accepted target**, not a current web
transport. The implemented Control gateway foundation is an in-process API;
deployed authenticated browser or tunnel transport still requires its own
implementation and acceptance evidence.

## Bounded contexts

- [Trading engine](../domain/trading-engine/CONTEXT.md)
- [Operator Studio](../domain/operator-studio/CONTEXT.md)
- [Online runtime](../domain/online-runtime/CONTEXT.md)
- [Infrastructure](../domain/infrastructure/CONTEXT.md)

## Outside the boundary

Manual trading, account-wide portfolio allocation, general-purpose quantitative
research, automatic live promotion, and provider administration are not hidden
responsibilities of Gridlab.
