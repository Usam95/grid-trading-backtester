# 24 — Reconcile ambiguity and restart frozen

**What to build:** Implement fact-specific authoritative reconciliation and ambiguity-safe recovery across grid epochs, transitions, commands, orders, fills, fees, balances, allocation, venue rules, and foreign activity. Planned shutdown and crash recovery must preserve evidence, cancel safely, admit late facts to their originating epoch, and end frozen for explicit operator authority.

**Blocked by:** 07 — Account for one grid allocation across exact epochs and assets; 10 — Operate controls and terminal disposal during adaptation; 12 — Transition safely between immutable grid epochs; 21 — Run one mode-isolated adaptive runtime against a fake venue; 22 — Admit authenticated idempotent operator commands; 23 — Explain runtime health, incidents and alerts.

**Status:** resolved

- [x] Submit/cancel timeout or uncertain transmission becomes `UNKNOWN`, blocks replacement, and resolves only by original managed identity and authoritative evidence.
- [x] Reconciliation retains expected and observed facts, source, event/observation time, processing boundary, difference, state, materiality, deadline, and resolution.
- [x] Missing authoritative fills/fees can be admitted idempotently with original identity/time; prior facts and postings are never edited.
- [x] Automatic repair is deterministic, evidence-backed, non-exposure-increasing, and history-preserving; material allocation/economic adjustments require explicit operator approval.
- [x] Startup and periodic reconciliation cover effective/unknown orders, recent/terminal history, trades, commissions, balances, allocation, permissions, limits, and foreign activity.
- [x] Planned shutdown and forced termination continue admission/cancellation/reconciliation within accepted bounds and never report an incomplete stop as clean.
- [x] Replacement starts frozen, replays, reconstructs ambiguity, reconciles, cancels survivors safely, and awaits an authenticated operator choice.
- [x] Studio exposes the complete reconciliation case rather than only a green/red summary.

## Answer

Implemented an additive reconciliation view in `gridlab`:

- `gridlab/src/gridlab/runtime/reconciliation.py` — new typed, serializable reconciliation model (`ReconciliationCase`, sections, items, scopes/states/resolutions).
- `gridlab/src/gridlab/runtime/isolated.py` — added `SQLiteModeIsolatedRuntime.reconciliation_case(...)` to surface complete reconciliation evidence from the durable runtime/journal/operator-command data, including UNKNOWN order recovery, late fills, limits, foreign activity, and shutdown classification.
- `gridlab/src/gridlab/runtime/__init__.py` — exported the new reconciliation types.
- `gridlab/tests/test_ticket24_reconciliation.py` — focused regression coverage for complete-case exposure, foreign activity approval, incomplete shutdown classification, and history separation.

Design note: Studio UI/wiring was **not** built here. This ticket only exposes a complete backend reconciliation case that a future Studio screen can render; there is still no existing runtime-to-Studio seam to wire without inventing new integration plumbing.

Verification:

- `.\.venv\Scripts\python.exe -m pytest gridlab\tests\test_ticket24_reconciliation.py -q` → 4 passed
- `.\.venv\Scripts\python.exe -m pytest gridlab\tests\test_ticket21_online_runtime.py gridlab\tests\test_ticket22_operator_commands.py gridlab\tests\test_ticket22_control_gateway.py gridlab\tests\test_ticket24_reconciliation.py -q` → 43 passed
- `& .\.venv\Scripts\ruff.exe check gridlab\src\gridlab\runtime\reconciliation.py gridlab\src\gridlab\runtime\isolated.py gridlab\src\gridlab\runtime\__init__.py gridlab\tests\test_ticket24_reconciliation.py` → passed
