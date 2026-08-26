# Workflow: candidate selection

Candidate selection is the final step of the current Research workflow. It consumes two exact backend-owned validation results and produces a development-only candidate record.

## Prerequisites

In **Evidence & audit**:

1. Complete chronological walk-forward validation.
2. Review its fold evidence, provenance and gates.
3. Complete panel, regime and adverse-execution robustness using that exact result.
4. Review symbol breadth, regime coverage, stress findings, provenance and gates.

## Steps

1. Open **Candidate selection**.
2. Confirm the dataset/configuration identities, fixed assumptions, deterministic seed and bounded trial budget.
3. Run the bounded development search.
4. Review hard-gate failures, trial rejection reasons and the deterministic ranking.
5. If a candidate is eligible, treat the output only as preparation input for a later sealed qualification workflow.

```mermaid
flowchart LR
  W[Chronological validation] --> S[Candidate selection]
  P[Panel, regime and execution robustness] --> S
  S --> H{Eligible for later preparation?}
  H -->|yes| Q[Prepare sealed qualification input]
  H -->|no| F[Remain blocked and inspect reasons]
```

The screen cannot admit a package, start Paper, expose/edit a locked holdout or authorize live trading.
