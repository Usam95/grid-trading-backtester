# Experiments

## Purpose

Declare and submit one provenance-identified historical evaluation: synthetic, manifested, or production-archive replay.

![Experiments setup](../images/experiments.png "Experiments inputs and submit action")

## When and prerequisites

Use after Data has established the dataset/range. Production replay requires a continuous verified range; incomplete coverage remains descriptive-only.

## Inputs/configuration

Run kind; symbol; start/end; base and quote assets; grid levels and sizing; initial base holdings and quote allocation; fees; execution assumptions; and, where applicable, the dataset identity and range identity.

## What the backend does

It resolves the declared inputs, assigns a stable identity, validates admissibility, and runs a durable Experiments job with checkpoints, cancellation, and restart-safe state. The backend owns calculations and gates.

## Outputs

Job identity/status and, on completion, a result record containing metrics, gates, inventory basis, capital boundary, causal overlays, and provenance.

## Connections and limitations

The Experiments view reconnects to its own durable job. Open completed records in [Runs](runs.md). [Research jobs](research-jobs.md) is a separate adaptive-research job family. The screen does not grant trading authority.
