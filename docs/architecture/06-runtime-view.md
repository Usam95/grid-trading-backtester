# 6. Runtime view

**Status:** research and fake-runtime flows exist; online Production-Data Paper Run, Testnet Run, and live-trading flows remain qualification-dependent

## Research to operation

```mermaid
flowchart LR
    Dataset[Identified dataset]
    Experiment[Immutable experiment]
    Evidence[Computed evidence]
    Candidate[Sealed candidate]
    Paper[Production-Data Paper Run]
    Testnet[Testnet Run]
    Approval[Promotion approval]
    Live[Live trading]

    Dataset --> Experiment --> Evidence --> Candidate
    Candidate -. admit .-> Paper
    Paper -. qualify .-> Testnet
    Testnet -. evidence .-> Approval
    Approval -. re-authenticated activation .-> Live
```

Solid arrows describe the implemented research path at a high level. Dotted
arrows are controlled boundaries whose end-to-end online implementation and
qualification must be verified independently. A candidate package carries
evidence, not trading authority.

## Online startup and recovery

```mermaid
stateDiagram-v2
    [*] --> STARTING
    STARTING --> RECOVERING
    RECOVERING --> RECONCILING
    RECONCILING --> FROZEN_READY
    FROZEN_READY --> OPERATING: explicit Start or Resume
    OPERATING --> FROZEN_READY: safety or operator command
    OPERATING --> SHUTTING_DOWN
    FROZEN_READY --> SHUTTING_DOWN
    SHUTTING_DOWN --> STOPPED
```

Startup restores durable state, replays the journal tail, reconciles external
facts, and becomes ready while frozen. Process readiness is not trading
permission. Restart never returns directly to `OPERATING`.

## Mode behavior

| Mode | Inputs and outcomes | Authority |
| --- | --- | --- |
| Historical simulation | Historical candles/trades and modeled fills | Research evidence only |
| Deterministic fake venue | Controlled command outcomes and recovery cases | Test evidence only |
| Production-Data Paper Run | Production public data; locally simulated orders, fills, balances, fees | No executable venue orders |
| Testnet Run | Binance Testnet rules and virtual-asset outcomes | Integration evidence only |
| Live trading | Production facts and bounded real venue commands | Requires current promotion and activation authority |

## Safety commands

Pause, Operator Stop, Emergency Stop, and reconciled Resume are durable commands.
Exposure-increasing work cannot bypass the safety-command dispatch interlock.
Resume requires current evidence, reconciliation, risk acceptance, readiness,
and explicit operator authority.
