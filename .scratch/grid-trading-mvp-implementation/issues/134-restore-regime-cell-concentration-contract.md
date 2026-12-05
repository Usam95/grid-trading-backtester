# 134 — Restore regime-cell concentration contract

**What to build:** Apply the approved 70% positive-regime-cell concentration rule to correctly scoped Ticket 17 evidence and present symbol/month concentration as diagnostics unless separately authorized.
**Blocked by:** 133 — Bind Ticket 17 gates to rolling test evidence.
**Status:** ready-for-human
**Source:** audit S2; validation-and-promotion specification regime breadth and survival.

## Decision
The normative rule limits each regime cell to 70% of the sum of strictly positive cell net results. Current 35% symbol/month thresholds implement different dimensions with no established authority. Restore the documented contract, retaining diagnostic values and historical artifacts without relabelling them.

## Acceptance criteria
- [x] Numerator, denominator, units, scope, threshold, provenance, and gate identity are explicit; no negative-cell netting or rounding into positivity.
- [x] 80/10/10 positive-cell results fail and 40/30/30 pass independent of symbol/month shares; test exact 70% boundary.
- [x] No positive denominator yields explicit insufficient/nonpassing evidence, never automatic success.
- [x] Negative-cell survival and all independent correctness/risk gates remain mandatory.
- [x] Remove undocumented 35% symbol/month admission conditions, retaining their descriptive values and explaining the policy correction in an ADR.
- [x] Producer, decision binding, durable cache identity, API and affected UI labels agree; stale 35%-policy evidence is rejected.
- [x] Focused behavioral and decision-binding regressions pass; no market-data campaign required.

## Answer

Implemented on `codex/ticket-134-regime-cell-concentration`, based on
`7c5cfd5`. Ticket 17 evidence now uses schema v3 and gate identity
`ticket17-positive-regime-cell-net-result-share/v1`. The producer calculates
the largest positive proposed-symbol regime-cell rolling-test net result over
the sum of strictly positive cell net results. It compares exact decimal
numerator/denominator values against 70%; a zero or incomplete denominator is
insufficient and nonpassing. Symbol/month shares remain diagnostics. Ticket
17 v2 evidence and unsupported gate identities cannot satisfy current candidate
decisions. The job/cache identity, API projection, generated frontend
contracts, Research V2 presentation, and [ADR 003](../../../docs/adr/003-ticket17-regime-cell-concentration.md)
carry the same semantics.

Focused verification:

- `pytest gridlab/tests/test_ticket17_panel_robustness.py -q -k "ticket134 or test_ticket17_regime_cells_trace_to_rolling_test_evidence or test_ticket17_concentration_gate_reports_real_symbol_and_interval_shares or test_ticket17_missing_production_window_for_proposed_symbol_returns_incomplete_artifact"` — 9 passed.
- Candidate evidence gate-composition subset — 9 passed, including the exact display-rounding case, stale v2 rejection, independent negative-cell survival failure, and diagnostic-only symbol/month shares.
- Ticket 46 cache identity subset — 1 passed; Ticket 60 stale-policy/identity subset — 2 passed; Ticket 17 evidence API module — 3 passed; synthetic Ticket 20 consumer subset — 3 passed.
- Research V2 `pnpm run typecheck` with the repository-pinned Node/pnpm versions passed. Ruff and `git diff --check` passed.

All behavioral inputs were synthetic fixtures; no market-data campaign or
holdout access occurred. The full producer test module had one failure in the
unchanged Ticket 51 foreign-grid-bounds test (`flow_return` was `0.922` where
that test expects `> 1000`); the changed producer lines do not touch that grid
behavior, and the failure was not baseline-compared. The UI Vitest runner could
not collect tests in this worktree because Vite failed to resolve
`@testing-library/react`; the API tests and frontend typecheck passed.

The ticket is not resolved. Its implementation and issue Answer remain on the
feature branch pending safe integration. `main` contains a user-owned change to
`.scratch/grid-trading-mvp-implementation/map.md` adding Ticket 136, along with
untracked reports and support files; integration is stopped to preserve those
changes and await guidance.
