# 12. Glossary

**Status:** navigation page; bounded-context glossaries are authoritative

Gridlab keeps vocabulary with the context that owns it instead of maintaining a
second shortened glossary that could drift.

| Context | Covers | Canonical glossary |
| --- | --- | --- |
| Trading engine | Assets, inventory, rungs, fills, cycles, fees, plans, results | [Trading engine language](../domain/trading-engine/CONTEXT.md) |
| Online runtime | Modes, authority, lifecycle, safety, journal, commands, recovery, reconciliation | [Online runtime glossary](../domain/online-runtime/CONTEXT.md) |
| Operator Studio | Research, evidence, workspaces, gates, UI authority and freshness | [Operator Studio glossary](../domain/operator-studio/CONTEXT.md) |
| Infrastructure | Deployment, releases, identity, storage, recovery, observability | [Infrastructure glossary](../domain/infrastructure/CONTEXT.md) |

## Core terms to learn first

- **Base asset** and **quote asset** — the traded asset and the asset used to
  price and pay for it.
- **Grid inventory** — base holdings explicitly owned and accounted for by one
  grid.
- **Grid allocation** — base and quote assets reserved exclusively for one grid.
- **Paired rung sell** — the normal inventory-reducing sell above a filled buy;
  it is not a global take-profit.
- **Production-Data Paper Run** — production market data with locally simulated
  execution and no executable venue orders.
- **Safety posture** — the independent constraint on which trading actions may
  currently occur.
- **Reconciliation** — evidence-backed comparison between expected state and
  venue-authoritative facts.

Use the linked canonical definitions rather than substituting terms such as
“cash,” “position,” or “take profit.”
