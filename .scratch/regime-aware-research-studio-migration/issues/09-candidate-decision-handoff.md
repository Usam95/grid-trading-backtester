# 09 — Record candidate decisions and prepare handoff

**What to build:** Let the operator review the backend-ranked eligible survivors,
record why one exact symbol-specific candidate is selected, and prepare an
immutable qualification handoff while preserving all rejected alternatives,
gates, evidence, and authority boundaries.

**Blocked by:** 08 — Integrate comparison, robustness, and audit evidence.

**Status:** ready-for-agent

## Current problem

Candidate selection exists as a separate development-only seam. The consolidated
workflow must connect it to the complete search family and evidence while making
clear that selection is not historical proof, package admission, qualification,
or permission to trade.

## Required behaviour

- Consume the exact search-family, candidate result, benchmark, walk-forward,
  panel/regime, adverse execution, invariant, and gate artifacts already attached
  to the project. Identity mismatches fail closed.
- Backend selection first rejects every hard-gate failure, then applies the
  declared deterministic lexicographic ranking and multiple-testing credibility
  policy. The browser renders but cannot recalculate or reorder the decision.
- Show eligible survivors, rejected candidates, exact rejection/gate reasons,
  practical-equivalence handling, plateau/stability evidence where available,
  and all fixed assumptions.
- The operator selects only among backend-eligible candidates and records a
  durable rationale. The resulting candidate selection record links the exact
  candidate, ranking policy, evidence identities, alternatives, user decision,
  and timestamps.
- Prepare an immutable handoff manifest suitable for the later qualification
  workflow. Preparation, sealing/verification/admission, and starting a runtime
  remain distinct actions and authorities.
- Development-only, unconsumed holdout, incomplete evidence, or failed gates
  visibly prevent qualification eligibility. No UI override exists.

## Acceptance criteria

- [ ] Only candidates with matching, complete, backend-passed prerequisites are
  selectable.
- [ ] The displayed order and eligibility exactly match backend ranking and hard
  gates, including multiple-testing failure behaviour.
- [ ] The selection record retains the complete search family and rejected
  alternatives; choosing one candidate cannot erase losing trials.
- [ ] Refresh restores the same immutable selection and rationale.
- [ ] Handoff preparation produces a content-identified manifest but cannot start
  Production-Data Paper, Testnet, or live operation.
- [ ] Identity mismatch, stale evidence, missing panel coverage, consumed/absent
  holdout, or failed invariant prevents handoff with exact reasons.
- [ ] Backend decision/property tests, API contracts, frontend review tests, and
  a browser selection/refresh flow cover the slice.

## Non-goals

- Do not execute the locked promotion holdout unless a separately authorized
  ticket owns that lifecycle.
- Do not admit a package or start qualification.
- Do not add manual gate overrides or a weighted composite score.

## Verification and handoff

Test hard-gate-before-ranking properties, identity mismatch, immutable rationale,
and authority separation. The Answer must state whether the produced record is
development-only, holdout-evaluated, or qualification-admissible; never imply a
higher status than the evidence proves.

