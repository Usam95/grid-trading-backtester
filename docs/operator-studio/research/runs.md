# Runs

## Purpose

Open completed result records and inspect their metrics and causal overlays.

![Runs history](../images/runs.png "Completed Experiments run history")

## When and prerequisites

At least one completed Experiments job is required. The latest completed result may be shown immediately; stored history is loaded from the backend.

## Inputs/configuration

Select a completed job. Opening a record loads its detailed result and timeline on demand.

## What the backend does

The backend returns the immutable result associated with the selected Experiments job. The browser does not reconstruct fills or calculate metrics.

## Outputs

Run identity, symbol/range, net result, completed cycles, max drawdown, fees, gates, inventory/capital notes, and causal overlays.

## Connections and limitations

Runs currently reads completed **Experiments jobs**, not every job family (for example, it is not a universal Grid Lab/research-job history). Compare is a partial placeholder.
