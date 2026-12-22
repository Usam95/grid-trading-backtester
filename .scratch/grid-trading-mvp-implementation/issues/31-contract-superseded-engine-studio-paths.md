# 31 — Contract the superseded engine and Studio paths

**What to build:** Complete the expand–contract migration by removing only the float/duplicate canonical behavior and legacy frontend workflows whose consumers have moved and whose canonical replacements have proven parity. Retain the old repositories as read-only evidence sources rather than production dependencies.

**Blocked by:** 20 — Seal the holdout and adaptive paper-candidate package; 28 — Operate adaptive Paper and Testnet through Command Canvas.

**Status:** ready-for-agent

## Azure pilot boundary

This migration and legacy-removal work remains a prerequisite for formal 32. The bounded CLI pilot uses the existing runtime and requires no frontend removal or legacy parity decision. Ticket 183 verifies exactly what is shipped. Record any newly discovered dependency on a legacy implementation before proceeding.

- [ ] A dependency/usage inventory proves no canonical consumer still relies on the targeted old semantic or frontend path.
- [ ] Canonical shared scenarios and retained characterization cases pass before and after removal with approved differences explicitly recorded.
- [ ] No duplicate sizing, fill, accounting, lifecycle, reconciliation, risk, or candidate-selection rule remains outside its owning contract.
- [ ] The typed Studio supplies every retained Research and Operations workflow before the migrated vanilla-JavaScript path is removed.
- [ ] Historical legacy outputs remain labelled with their original precision/provenance limitations and are never silently upgraded.
- [ ] `grid-backtest-core`, `grid-backtest-saas`, and `backtester_old` are not imported by the canonical release and remain available as read-only references until separate archival approval.
- [x] Architecture fitness checks fail if a removed dependency direction or duplicate rule is reintroduced.

## Answer

Checked the architecture guard only. The canonical release tree currently has 0 imports/references to `grid-backtest-core`, `grid-backtest-saas`, or `backtester_old`, and `tools/check_architecture.py` now fails if those legacy identifiers reappear in canonical Python/TypeScript/JavaScript/HTML/JSON source. Verified with `.\.venv\Scripts\python.exe tools\check_architecture.py` and `.\.venv\Scripts\python.exe -m pytest gridlab-studio\tests\test_ticket31_architecture_contract.py -q`.

Legacy `/legacy` JS Studio removal remains BLOCKED, as do duplicate-rule removals, because typed-Studio parity is still unproven for the Dashboard and Learn workflows. Those workflows should be handled in a separate parity+removal follow-up.
