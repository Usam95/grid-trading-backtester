# Evidence & audit

## Purpose

Build two ordered validation results for one declared research configuration:

1. **Chronological walk-forward validation** checks repeated past-training and immediately-following evaluation windows.
2. **Panel, regime and adverse-execution robustness** checks whether the same procedure has cross-symbol breadth, sufficient analytical regime coverage and acceptable stressed-execution behavior.

The Studio presents backend-owned results. It does not recalculate metrics, override gates or grant trading authority.

## Prerequisites

- A calendar-backed dataset with the required continuous history.
- One intentional base grid configuration and declared cost/execution assumptions.
- The chronological validation must be computed before the dependent robustness stage can consume it.

Synthetic scenarios are not sufficient for this workflow.

## Stage 1: chronological walk-forward validation

**Inputs:** dataset/range, base grid configuration, common `250 USDT` validation allocation, eight chronological folds, rolling training policy and expanding-window sensitivity policy.

**Execution:** for each fold, the backend uses a past training window and evaluates the selected configuration on the immediately following unseen development window. Random cross-validation is disallowed.

**Outputs:** fold boundaries, rolling and expanding results, common-allocation evidence, gate outcomes, provenance and failure reasons.

## Stage 2: panel, regime and adverse-execution robustness

**Inputs:** the exact chronological-validation result, frozen production panel, selected verified range, declared analysis interval, regime-coverage policy and adverse-execution stresses.

**Execution:** the backend resolves the panel, runs the procedure across required symbols, assigns past-only analytical regime cells and evaluates declared execution stresses as a durable job.

**Outputs:** per-symbol results, panel breadth, nine analytical regime cells, adverse-execution findings, independent gates, provenance and explicit unverified sections.

The nine analytical regime cells are reporting categories; they are not Grid Lab's five adaptation states.

## Connection to Candidate selection

Candidate selection consumes the exact computed results from both stages. A populated screen is not enough: required sections must be computed, identities must match and all non-compensating prerequisites remain visible.

Evidence & audit cannot admit a package, start a runtime or authorize Paper, Testnet or live trading.

```mermaid
flowchart LR
  I[Dataset + base configuration] --> W[Chronological walk-forward validation]
  W --> R[Panel, regime and execution robustness]
  R --> C[Candidate selection]
```
