# 7. Deployment view

**Status:** local research deployment exists; Azure topology is an accepted target pending deployment acceptance evidence

## Deployment profiles

| Profile | Location | Venue behavior | Real funds |
| --- | --- | --- | --- |
| Historical research | Operator workstation | Deterministic simulation/replay | No |
| Fake venue | Workstation or isolated test process | Deterministic fake outcomes | No |
| Production-Data Paper Run | Intended online environment | Production data, simulated execution | No |
| Testnet Run | Intended online environment | Testnet API and virtual assets | No |
| Live trading | Separately authorized online environment | Production venue commands | Yes |

Testnet and production are deployment and authority profiles, not copies of the
domain core. Testnet state or credentials are never relabelled as production.

## Target topology

```mermaid
flowchart TB
    Laptop[Operator research workstation]

    subgraph Azure[Azure online execution environment]
        Gateway[Gateway]
        Paper[Production-Data Paper runtime and isolated store]
        Testnet[Testnet Run runtime and isolated store]
        Disk[Encrypted attached state]
        Blob[Verified Blob backups and evidence]
        Vault[Key Vault]
        Monitor[Monitoring and alerts]
        Gateway --> Paper
        Gateway --> Testnet
        Paper --> Disk
        Testnet --> Disk
        Disk --> Blob
        Vault --> Paper
        Vault --> Testnet
        Paper --> Monitor
        Testnet --> Monitor
    end

    Laptop -->|authenticated tunnel and sealed bundles| Gateway
```

The accepted initial design uses one low-cost Linux VM and native process
supervision, with isolated runtime stores and least-privilege identities. A live
deployment uses a fresh live runtime and production credential scope rather than
converting the Testnet runtime.

## Availability and recovery

The initial VM and its attached disk form one failure domain; this is not high
availability. Verified off-machine recoverable points, isolated restore checks,
replay, invariant checks, and venue reconciliation provide the recovery path.
Restored service remains frozen until separately authorized.

## Authority boundary

Application installation, process liveness, deployment acceptance, and package
admission are prerequisites—not trading authorization.
