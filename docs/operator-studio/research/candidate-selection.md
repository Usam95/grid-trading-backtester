# Candidate selection

## Purpose

Run a bounded deterministic development search using the exact chronological-validation and robustness results produced in **Evidence & audit**.

## Prerequisites

- Computed chronological walk-forward validation with matching dataset/configuration identity.
- Computed panel, regime and adverse-execution robustness with no required unverified sections.
- One declared base specification and fixed search assumptions.

## Configuration

The current UI submits the base specification, a bounded search space, deterministic seed `18018`, trial budget `32`, fixed assumptions and the two upstream validation results. These values define a development search family; they are not live settings.

## Execution

The backend generates the bounded trial family, evaluates hard gates, applies the declared multiple-testing credibility check, records rejection reasons and ranks surviving trials lexicographically. Hard-gate failures cannot be compensated by a better value elsewhere.

## Result

Review:

- overall status and search-family identity;
- seed, budget and evaluated dimensions;
- upstream validation identities;
- every trial's parameters, outcome and rejection reasons;
- the selected candidate and ranking reason;
- whether the result is eligible for later sealed qualification preparation.

Candidate selection has **no promotion authority**. Eligibility does not admit a package, expose a locked holdout, start Paper or authorize live trading.
