# 132 — Reconcile research calendar and gate catalogue

**What to build:** Make the normative research catalogue accurately distinguish current calendar-v2 implementation, approved requirements, historical policy, and unresolved gate-policy differences.
**Blocked by:** None — can start immediately.
**Status:** resolved
**Source:** analysis-reports/copilot-findings/2026-12-05-candidate-selection-gate-audit-f97920b.md (S3).

## Decision and scope
Ticket 118 governs new calendar geometry: 44 source months, 34 development months, 22 initial training months, four non-overlapping three-month tests, and ten reserved months. Reserved does not mean unseen. Preserve historical Answers.
The current owner decision preserves 24 total cycles across 12 test months and adds no per-fold minimum. The former 6-of-8 breadth remains historical policy for the old calendar and is not mechanically rescaled. The catalogue records Ticket 134's implemented 70% positive-regime-cell net-result gate and symbol/month diagnostic shares, plus Ticket 135's approved distinction between default symbol-specific qualification and optional cross-symbol generalization. Do not change runtime thresholds.

## Acceptance criteria
- [x] Normative catalogue references calendar v2 and distinguishes superseded historical values.
- [x] Gate table records current implementation and authoritative requirement separately wherever they disagree, including per-fold cycle breadth, concentration, and regime coverage.
- [x] No claim that current evidence is unseen holdout evidence or that historical Ticket 17 5/9 is current.
- [x] Link Tickets 133–135 and Ticket 134's ADR; preserve threshold origins and approved decisions.
- [x] Static diff review verifies every changed value against Ticket 118 and current constants; no broad tests or simulations.

## Answer

Refreshed `docs/current-normative-values.md` after Ticket 134 integration to
record the implemented 70% positive-regime-cell net-result concentration gate
and retain symbol/month shares as diagnostics. Added the Ticket 134 ADR link and
Ticket 135's approved claim distinction: symbol-specific qualification is the
default; cross-symbol generalization is optional and requires panel breadth and
inspection accounting. The cycle policy now states the owner decision to
preserve 24 total cycles across 12 test months with no per-fold minimum; the
former 6-of-8 requirement is identified as historical and not rescaled.

Calendar v2 remains 44 source months (34 development months, four rolling
three-month tests, and ten historically exposed reserved months), with the
approved 3-of-4 positive-quarter re-expression. Reserved dates are not called
unseen, and Ticket 17's historical 5/9 result is not described as the current
verdict. Historical Answers were preserved.

Static review checked the catalogue against Ticket 118, the integrated Ticket
134 ADR, Ticket 135's approved policy, and the current gate descriptions. The
prior static validation recorded `git diff --check -- docs/current-normative-values.md`
as passing. No tests, simulations, or threshold calibration were run for this
documentation refresh.
