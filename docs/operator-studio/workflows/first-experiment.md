# Workflow: first experiment

Use this workflow to verify the Studio path and understand one deterministic result. It is suitable for synthetic or already-verified historical input.

![First experiment workflow](../images/experiments.png "Experiments form and submitted job")

## Before you start

You need a symbol, a declared grid configuration, and either a synthetic scenario or a continuous verified range. Do not interpret a synthetic result as candidate evidence.

## Steps

1. In **Data**, confirm the dataset identity and selected range.
2. In **Experiments**, declare the run kind and replay inputs. Keep the grid plan, base/quote assets, allocation, fees, and dates visible in the submission.
3. Submit and note the returned job identity. A refresh can reattach to owned Experiments jobs.
4. Stay in **Experiments** while the owned job advances, or return later and let the view reconnect by identity.
5. Open the completed record in **Runs**. Review net result, completed paired cycles, fees, drawdown, gates, and causal trade overlays.

```mermaid
sequenceDiagram
  participant O as Operator
  participant S as Studio
  participant B as Backend
  O->>S: Declare experiment
  S->>B: POST durable Experiments job
  B-->>S: Job identity and status
  S->>B: Poll job status
  B-->>S: Checkpoints and completed result
  O->>S: Open run in Runs
```

## Limitations

Runs currently reads completed **Experiments** jobs, not every job family. Compare is not a complete comparison engine. A completed replay is not a promotion decision.
