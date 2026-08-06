# Regime-aware Adaptive Grid Lab

This folder contains the implementation epic and child issue specifications for a new, additive Studio workflow.

The workflow must remain separate from the existing Experiments section until the complete vertical slice is verified. Existing Experiments behavior, routes, payloads, and result interpretation are compatibility-controlled and must not be changed by these tickets except where an explicit compatibility test or shared backend contract is required.

## Execution model

- Parent epic: `00-epic.md`
- Dependency and parallelization map: `01-dependency-map.md`
- Copilot/Sonnet orchestration instructions: `02-copilot-orchestration.md`
- Child implementation issues: `10` through `19`
- One issue at a time per implementation agent.
- The orchestrator owns scope, reviews diffs, runs verification, and decides whether a ticket is complete.

## Ticket status

All tickets start as `needs-triage` until the orchestrator confirms the working tree, dependencies, and exact scope. Do not mark a ticket complete from a passing shape/schema test alone.

## Dataset requirement

Dataset selection and verified-range/download readiness are part of the new Grid Lab workflow. The new configuration must use the same backend-owned production archive contracts as Experiments, not a browser-invented dataset list or a second download store.
