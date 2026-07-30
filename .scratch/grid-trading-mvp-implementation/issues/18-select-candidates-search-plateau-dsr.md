# 18 — Select adaptive candidates with bounded search and Studio handoff

**What to build:** Implement the minimum deterministic, evidence-safe candidate-selection procedure after Ticket 17. Search only the approved adaptive parameters on development evidence, apply Ticket 16/17 hard gates, account for every trial, correct for multiple testing, and produce one backend-owned candidate-selection artifact that the Studio can explain and hand off to Ticket 20. Defer sophisticated Sobol exploration, local plateau neighborhoods, and broad optimization heuristics until they are separately justified.

**Blocked by:** 17 — Prove symbol, regime and adverse-execution robustness.

**Status:** resolved

## Local candidate-selection scope

- [ ] Search only the declared adaptive parameters: initial width, rung count, spacing, fixed quote principal, compatible stop, observation window, classification thresholds, confirmation, hysteresis, residence, cooldown, width, and bounded upward shift.
- [ ] Keep costs, accounting, execution semantics, transition safety, capital, risk, downtrend no-chase, and evidence rules fixed and outside the search space.
- [ ] Use a bounded deterministic trial budget with an explicit seed and stable parameter enumeration. Every attempted configuration, duplicate, failure, and rejection is retained in the trial-family record.
- [ ] Apply Ticket 16 and Ticket 17 hard gates before ranking. No candidate may rank above a failed gate.
- [ ] Use the accepted lexicographic return/drawdown/activity ordering after hard gates; do not create a composite trust score.
- [ ] Include a multiple-testing credibility result using the frozen DSR formula/frequency/serial-dependence/higher-moment/trial-family semantics already defined by the specification. If the accepted DSR probability is unavailable, the candidate remains ineligible.
- [ ] Produce exactly one recommended development candidate only when all required gates pass; otherwise produce an explicit no-eligible-candidate result.
- [ ] Preserve the finalist, every rejected contender, exact parameter values, gate outcomes, rejection reasons, trial-family identity, dataset identities, Ticket 16/17 upstream artifact identities, configuration identity, and reproducible search identity.
- [ ] Rehearse the complete procedure on development-only evidence. Do not expose or modify the locked holdout and do not start Paper, Testnet, or live execution.

## Studio candidate-selection handoff

- [ ] Add a typed backend-owned candidate-selection artifact/report seam that the Studio can consume without recalculating ranking, DSR, gates, or rejection reasons.
- [ ] Add a separate Research → Candidate selection destination or clearly separate Candidate selection view. It MUST NOT be implemented as an extension of `Evidence & audit`; Evidence & audit remains an evidence presentation seam, while Candidate selection is the controlled handoff seam to Ticket 20.
- [ ] Present search status, bounded budget, seed, trial-family identity, upstream Ticket 16/17 artifacts, candidate parameter values, DSR result, hard-gate matrix, finalist rationale, rejected candidates, and exact failure reasons.
- [ ] Clearly label development-only candidate results as non-holdout and non-promotion evidence.
- [ ] The Studio MUST NOT calculate or override results, change thresholds, edit the search space after execution, select a different candidate in the browser, or automatically seal/promote/activate the candidate.
- [ ] Provide an explicit read-only “eligible for Ticket 20 handoff” state. Any actual sealing action remains a separate controlled workflow owned by Ticket 20.
- [ ] Preserve stable serializable identities for the selection artifact, trial family, candidate, configuration, datasets, upstream evidence, and search profile.

## Verification and definition of done

- [ ] Add deterministic bounded fixtures and TDD coverage for parameter restrictions, fixed assumptions, trial accounting, duplicate handling, hard-gate ordering, DSR, no-eligible-candidate outcomes, finalist/rejection rationale, and artifact reproducibility.
- [ ] Add frontend API/type, component, browser, and report-contract tests for the Candidate selection handoff and its authority restrictions.
- [ ] Run focused Ticket 18 backend tests, full backend tests, frontend typecheck/unit/build tests, browser contract tests, deterministic replay tests, API/report artifact tests, and final Standards/Spec reviews.
- [ ] Ticket 20 and all later tickets remain unstarted.

## Answer

Implemented by the bounded candidate-selection backend, typed API/report contracts, and the separate read-only Studio `Candidate selection` destination introduced in commit `77b72c2`. Focused Ticket 18 backend/API tests and the current Studio typecheck, unit, build, and browser contracts pass. Ticket 20 remains blocked until Ticket 19 is resolved.
