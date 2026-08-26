# Workflow: regime-aware research

Grid Lab is the dynamic regime-aware replay surface. It computes past-only regime observations and displays adaptation decisions, grid plan epochs, transitions, fills, paired cycles, fees, and safety outcomes. The browser presents backend results; it does not infer regimes or recalculate financial metrics.

![Dynamic regime-aware Grid Lab](../images/grid-lab.png "Grid Lab adaptation modes and durable job status")

## Prerequisites

Use a declared grid configuration and an input series that the backend accepts. A production replay requires a continuous verified range. A preview can show configuration evidence before submission.

## Steps

1. Open **Grid Lab** and choose the symbol, interval, date range, allocation, rung count, fees, and adaptation mode.
2. Review preview/configuration identity and any blocked gates.
3. Submit the run and follow its durable status in **Grid Lab**.
4. Inspect the completed run's regime, grid plan epoch, transition, fill, cycle, and safety overlays. Request Fixed and legacy price-drift baselines from the same Grid Lab result when that comparison becomes available.

```mermaid
flowchart TD
  I[Past market observations] --> C[Backend regime classifier]
  C --> D[Adaptation decision]
  D --> P[Grid plan epoch]
  P --> X[Transitions and managed orders]
  X --> L[Canonical ledger and safety evidence]
  L --> V[Grid Lab presentation]
```

## Limitations

Regime labels are analytical evidence, not trading signals. The view does not place orders or override safety gates. Dynamic adaptation is implemented; online runtime authority is a separate Operations concern.
