# Grid Lab

## Purpose

Run or preview the canonical dynamic regime-aware grid. This is the primary screen for observing adaptation state and grid plan epochs.

![Grid Lab adaptation modes and durable job status](../images/grid-lab.png "Grid Lab adaptation modes and durable job status")

!!! important "Detailed regime-aware guide"
    Read [Regime-aware configuration in detail](grid-lab-regime-aware.md) for every visible field, its units and constraints, how changing it affects classification or transitions, the action-policy semantics, and the evidence produced by a run.

## When and prerequisites

Use for a declared replay after selecting admissible data. Production runs require backend-owned verified continuity.

## Inputs/configuration

Symbol, date range and interval, base/quote assets, quote allocation, rung count, fees, execution settings, and adaptation mode (`fixed`, legacy price drift, or `regime_aware`).

The regime-aware mode adds range construction, ATR spacing, past-only EMA/RSI/ADX/ATR classification, transition gates, and allowed actions for five adaptation states. See the [complete field reference](grid-lab-regime-aware.md).

## What the backend does

The canonical engine classifies observations without future information, derives adaptation decisions and epochs, accounts for holdings, fills, fees, paired rung sells, and safety states, and emits causal evidence.

## Outputs

Configuration and replay identities; adaptation state; epoch and transition overlays; fill/cycle ledger; net result, drawdown, fees, and gate outcomes.

## Connections and limitations

Grid Lab reconnects to its own durable run jobs and displays their effective configuration, progress, evidence, and baseline comparison. [Runs](runs.md) is scoped to completed Experiments records, while [Research jobs](research-jobs.md) is a separate adaptive-research family. Grid Lab is research-only; it does not place online orders.
