# 48 — Expose turnover, paired-cycle, and terminal-disposal evidence for a single Grid Lab run

**What to build:** Add backend-computed `GridLabRunEvidence` fields for a completed single run's turnover,
completed paired rung cycles, and terminal disposal, derived from the existing engine/accounting state
(`gridlab/accounting/allocation.py`, the Ticket 08 cumulative-paired-cycle machinery, and the trade ledger
already produced by a Grid Lab run), then render them honestly in `GridLabAnalysis.tsx` alongside the
already-correct transition/gate/inventory evidence. Candidate eligibility is explicitly **out of scope** for
this ticket — see "Why candidate eligibility is excluded" below.

**Blocked by:** None identified — the underlying accounting/cycle state (Ticket 07/08) and the
`GridLabRunEvidence`/`GridLabEpochEvidence` contract (Ticket 16/39) both already exist; this is additive
evidence on top of a completed single run, not a new execution path.

**Status:** resolved

## Why this ticket exists

During the Grid Lab corrective-implementation pass (Phases 1–7, see `analysis-reports/` and the
`GridLabPanel.tsx`/`GridLabAnalysis.tsx` history), Phase 8 required rendering backend-owned facts for
"candidate eligibility and reason; turnover; base holdings/inventory behavior; completed paired rung cycles;
terminal disposal; transitions and reasons; provenance completeness." Auditing the current schema
(`gridlab-studio/frontend-typed/src/api/schema.d.ts`, `GridLabRunEvidence`/`GridLabEpochEvidence`) and backend
(`gridlab-studio/backend/gridlab_runs.py`) found that **transitions/reasons, per-epoch reconciled base/quote
inventory, gate evidence, and provenance completeness are already correctly computed and rendered** —
`GridLabAnalysis.tsx` already shows these fields honestly, with "no transition occurred" and "transition
evidence unavailable" kept as distinct states.

**Turnover, completed paired rung cycles, and terminal disposal are not yet exposed** as
`GridLabRunEvidence` fields for a single run. The underlying facts exist at the engine/accounting layer
(Ticket 08's cumulative-paired-cycle state in `gridlab/accounting/allocation.py` and
`gridlab/persistence/allocation_journal.py`) but nothing in `gridlab-studio/backend/gridlab_runs.py` currently
reads that state after a run and serializes it into the evidence contract Studio consumes.

## Why candidate eligibility is excluded from this ticket

Per `AGENTS.md` and the research-workflow audit (`analysis-reports/research-workflow-audit.md`), candidate
eligibility is a **panel-level** (Ticket 18/20) concept computed from walk-forward/panel-robustness evidence
across multiple symbols and folds — it is not a fact about one single-symbol Grid Lab replay. Ticket 17's
panel/regime/adverse-execution evidence remains unresolved (blocked on Ticket 46's production panel dataset
work), and Ticket 18 candidate selection correctly refuses eligibility until that evidence is genuinely
computed. Adding a "candidate eligibility" field to the single-run `GridLabRunEvidence` contract would risk:

- Conflating single-symbol replay evidence with panel-level promotion authority.
- Creating a second, parallel "eligibility" signal that could disagree with (or appear to substitute for)
  the real Ticket 18 candidate-selection artifact.
- Weakening the fail-closed posture the audit and Ticket 17 explicitly require.

If a future ticket wants a Grid Lab single-run page to *link to or reference* the real Ticket 18 candidate
status for a matching configuration, that should be a read-only cross-reference to the existing Ticket 18
artifact — not a new locally computed eligibility flag. That is out of scope here and should be its own
ticket if pursued.

## Acceptance criteria

- [x] Backend `gridlab_runs.py` reads the real post-run accounting/cycle state (not a fixture, not a
      recomputation from raw trades in Python duplicate of the engine) and adds fields to
      `GridLabRunEvidence` (or a new sub-model referenced by it) covering:
  - Turnover (a real backend-defined metric — e.g. cumulative traded notional relative to allocation —
    specified precisely in this ticket's implementation, not invented ad hoc in the frontend).
  - Completed paired rung cycles: count and/or per-cycle summary (acquisition, proceeds, attributable fees),
    reusing the exact Ticket 08 cumulative-cycle state rather than re-deriving it.
  - Terminal disposal: whether/how remaining base inventory was disposed of at run end (or an honest "not
    applicable"/"no terminal disposal occurred" distinction, mirroring the existing transition-evidence
    honesty pattern — absence must never be silently rendered as zero).
- [x] These fields are present in the OpenAPI contract and regenerated TypeScript types via the repository's
      existing generator (no hand-written duplicate types).
- [x] `GridLabAnalysis.tsx` renders these facts only from backend-provided values — no recalculation in
      React — using the same "Not available in this evidence version" language pattern already used
      elsewhere in the panel, and preserves the existing "no transition occurred" vs. "transition evidence
      unavailable" distinction for any analogous zero-vs-missing cases here (e.g. "no paired cycles
      completed" vs. "paired-cycle evidence unavailable").
- [x] Regression tests prove the values come from real engine execution (materially different runs produce
      materially different turnover/cycle-count facts), not shape-only assertions.
- [x] No candidate-eligibility field or language is introduced by this ticket.
- [x] Ticket 17/18/20 gating, `panel_robustness.py`, and the audit conclusion remain untouched.

## Notes

Opened by the Grid Lab corrective-implementation session (2026-08 pass, Phases 1–7 complete) instead of
silently rendering placeholder/fabricated evidence for Phase 8. See the session's Phase 8 audit for the
exact schema/backend locations checked.

## Answer

Implemented backend-owned Ticket 48 evidence across the canonical engine, Ticket 08 accounting projection,
Studio contract, generated TypeScript types, and Grid Lab analysis UI.

- Turnover is the absolute executed quote notional of real fills, fees excluded, divided by the initial quote
  allocation. Bootstrap, strategy/other, and generic flatten-or-margin-liquidation components remain explicit;
  the latter is not presented as canonical terminal disposal.
- Completed paired rung cycles come from `AllocationProjection.completed_cycles`. Actual accepted engine order
  identities are bound to the canonical paired and replacement orders; identity/fingerprint compatibility with
  historical Ticket 08 journals is covered by golden tests. Fixed runs compute real cycles. Adaptive runs whose
  strategy re-enters a rung while a prior virtual pair remains unbound fail the paired-cycle section closed with
  `unbound_paired_order_obligation` rather than reporting zero or fabricating a cycle.
- Terminal evidence reports that no canonical terminal-disposal wave was triggered and preserves final base
  holdings as an exact decimal string accumulated from executed fill quantities. Exact zero and a tiny retained
  residual such as `0.0000000000000001` are distinct.
- Missing cached evidence, computed zero cycles, and unavailable paired accounting are separate UI states using
  the established “Not available in this evidence version” language. React renders backend facts only.
- OpenAPI and `schema.d.ts` were regenerated through repository tools. Candidate eligibility and Ticket 17/18/20
  gating were not changed.

Verification evidence: focused Ticket 48/core/Studio tests passed; frontend typecheck, 88 Vitest tests, build,
and 18 Playwright workflows passed (3 expected skips); the full Python branch-coverage run passed 725 tests
(2 expected skips), and `check_quality_baseline.py --coverage` accepted the resulting artifact. The all-in-one
complete-gate rerun encountered two transient Playwright timing failures; both passed immediately in the isolated
browser rerun on the unchanged tree.
