# 5. Building-block view

**Status:** mixed; the table distinguishes implemented foundations from accepted target blocks

```mermaid
flowchart TB
    subgraph Workstation[Research workstation]
        UI[Typed React Studio]
        Backend[FastAPI backend]
        Research[Research and evidence services]
        Core[Venue-independent grid engine]
        Archive[Production archive and datasets]
        UI --> Backend --> Research --> Core
        Research --> Archive
    end

    subgraph Online[Online execution environment]
        Gateway[Control gateway]
        Runtime[Mode-isolated runtime]
        Adapter[Mode adapter]
        Store[Journal, state, and outbox]
        Gateway --> Runtime
        Runtime --> Store
        Runtime --> Adapter
    end

    Candidate[Sealed candidate package]
    Research --> Candidate -. manual admission .-> Gateway
```

## Level 1 blocks

| Block | Authority and responsibility | Current status |
| --- | --- | --- |
| Trading engine | Grid plans, decisions, execution semantics, fills, exact asset accounting, metrics | Implemented canonical foundation |
| Research and backtesting | Datasets, deterministic runs, replay, evidence, comparison, promotion gates | Substantially implemented; some research-integrity work remains gated |
| Studio backend | Typed API, durable research jobs, dataset/archive contracts, orchestration | Implemented canonical product foundation |
| Studio frontend | Typed presentation and operator workflows; no independent financial authority | Implemented and evolving |
| Online runtime | Durable single-writer processing, lifecycle, commands, outbox, safety, recovery | Deterministic fake-runtime foundation implemented; full online target incomplete |
| Venue adapters | Translate venue facts and commands without owning domain policy | Fake adapter implemented; Production-Data Paper Run, Testnet Run, and live-trading maturity varies |
| Control gateway | Authenticated projections and idempotent operator-command admission | In-process foundation exists; deployed transport is target work |
| Infrastructure | Compute, identity, secrets, storage, backup, monitoring, recovery | Accepted Azure design; production deployment evidence not established |

## Accepted ownership rules

- Backend and domain services own calculations and evidence semantics.
- The browser does not infer dataset availability, readiness, or financial results.
- Every implemented online mode must have isolated state, command identity,
  ledger, adapter, and credential scope. The fake-runtime foundation proves the
  isolation seam; Production-Data Paper Run, Testnet Run, and live-trading
  deployments require separate implementation and acceptance evidence.
- Infrastructure supervises and protects the runtime but does not own trading
  lifecycle or resume authority.

## Source orientation

- `gridlab/` — engine, domain, execution, research, runtime foundations
- `gridlab-studio/backend/` — FastAPI and Studio services
- `gridlab-studio/frontend-typed/` — typed React/Vite frontend
- `tools/` — verification and architecture checks
- `analysis/` — accepted and proposed specifications
