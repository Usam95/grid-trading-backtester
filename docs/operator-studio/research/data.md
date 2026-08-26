# Data

## Purpose

Inspect the backend-owned production archive and understand what is descriptive versus replay-admissible.

![Data coverage](../images/data.png "Data coverage, quality findings, and verified ranges")

## When and prerequisites

Open before production Experiments or panel evidence. Archive synchronization may be required for a symbol.

## Inputs/configuration

Symbol filter, archive scope, selected dataset, analysis interval, and selected verified range.

## What the backend does

It reports dataset identity, checksums, admitted bytes, estimated pending/download/storage bytes, coverage, gaps, malformed rows, quality findings, and verified ranges. Descriptive analysis can use checksum-valid official candles; strict replay requires continuous verified coverage.

## Outputs

Series and metrics for inspection, quality/readiness findings, dataset/range identities, and archive job status.

## Connections and limitations

Select a verified range for Experiments or panel evidence. Archive-wide pending/blocked state must not be read as blocking a clean symbol; inspect the symbol-specific record.
