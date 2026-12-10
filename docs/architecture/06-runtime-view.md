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

## Runtime clock boundary

Online adapters consume the small `ClockSource`/`PlacementClock` ports from
`gridlab/runtime/clock_ports.py`. The canonical strategy and accounting engine
continues to receive typed domain times and does not depend on a venue clock
policy. Binance Spot Testnet composes one `BinanceSpotTestnetClock` instance for
signed request timestamps, runtime timestamps, independent server-time evidence,
and the adapter's placement guard. Paper composition is unchanged; a future
Live runtime can supply another clock policy or the ordinary system clock.

The Testnet calibration supervisor belongs to the application boundary. It
keeps the existing 500 ms placement safety bound, requires a fresh independent
server-time observation, and leaves cancellation/reconciliation paths available
when new placement is blocked. Its calibration thresholds are fixed in the
component rather than exposed as user settings, so configuration cannot disable
the safety gate accidentally. See the [Testnet operations runbook](../operations/binance-spot-testnet.md)
for sampling limits, report fields, failure behavior, and replacement steps.

## Mode behavior

| Mode | Inputs and outcomes | Authority |
| --- | --- | --- |
| Historical simulation | Historical candles/trades and modeled fills | Research evidence only |
| Deterministic fake venue | Controlled command outcomes and recovery cases | Test evidence only |
| Production-Data Paper Run | Production public data; locally simulated orders, fills, balances, fees | No executable venue orders |
| Testnet Order Smoke (M2) | Authenticated Testnet account/order/trade reconciliation, current venue rules, calibrated Testnet clock, and a timestamped REST book-ticker snapshot; one diagnostic passive BUY | Integration evidence only; no strategy epoch or WebSocket-generation continuity claim |
| Testnet Strategy (M3) | Testnet rules, authenticated account/user stream, closed-Kline warmup, current same-generation public BBO, canonical strategy admission, reconciled fill accounting, bounded restart, and STOP reconciliation | Integration evidence only; no profitability or production authority |
| Live trading | Production facts and bounded real venue commands | Requires current promotion and activation authority |

## Safety commands

Pause, Operator Stop, Emergency Stop, and reconciled Resume are durable commands.
Exposure-increasing work cannot bypass the safety-command dispatch interlock.
Resume requires current evidence, reconciliation, risk acceptance, readiness,
and explicit operator authority.

Testnet STOP reconciliation distinguishes unrelated holdings from changes to
those holdings: unchanged unmanaged free/locked balances do not block
completion, while any nonzero unmanaged balance change does. Whole-account
unmanaged assets remain excluded from managed-capital accounting.

For strategy runs, confirmed START revalidates the saved preview's exact order
terms with current safety evidence before admitting the reviewed commands.
The canonical initial decision skips a later candidate when its rung is already
the paired rung of a selected initial intent, or its paired rung is already an
initial order rung. This keeps initial orders from occupying one another's
paired-order slots; the exact selected set is bound by the preview digest.
Reconciled terminal fills may authorize one paired or replacement order under a
durable proof; unresolved ingress defers that decision, and a partially filled
order that ends in cancellation latches STOP. Explicit restart reuses the saved
plan and remaining active-time budget, then rebinds only already admitted fill
consequences whose source execution and order facts reconcile. STOP cancels
only registry-bound strategy orders before final authenticated REST
reconciliation.

After a placement acknowledgement, the Testnet application admits the typed
adapter observation and reconciles open orders, trade overlap, and a full
account snapshot before it dispatches another placement. The strategy runtime
therefore sees reservations against current free/locked balances; the account
divergence gate remains fail-closed.

The persisted placement-intent budget is reserved when the reviewed initial
commands or a canonical fill consequence are durably admitted, before adapter
dispatch. This keeps undispatched intents inside the across-restart cap; the
submitted-notional counter remains tied to dispatch preparation.
