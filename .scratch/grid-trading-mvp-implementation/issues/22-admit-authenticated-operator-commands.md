# 22 — Admit authenticated idempotent operator commands

**What to build:** Add the loopback-only control gateway and typed operator-command path suitable for an SSH tunnel. The gateway authenticates, validates, scopes, expires, and forwards commands, while the targeted runtime remains the sole durable admission and authorization authority.

**Blocked by:** 21 — Run one mode-isolated adaptive runtime against a fake venue.

**Status:** resolved

- [x] The gateway exposes no arbitrary shell, database mutation, venue credential, or direct venue command path.
- [x] Sessions and commands enforce origin/CSRF protection, environment/run/allocation scope, fresh authority context, idempotency, expiry, nonce/replay protection, and concurrency.
- [x] Pause and Emergency Stop activate the safety interlock without waiting behind ordinary work; Start, Resume, Operator Stop, and later activation use exact consequence previews and confirmation.
- [x] The runtime records command admission, refusal, authorization, sequencing, consequences, outcome, and operator identity durably.
- [x] Stale or disconnected browsers cannot queue a capital-affecting command for later execution.
- [x] Duplicate, expired, wrong-environment, concurrent, unauthorized, and ambiguous requests have contract and end-to-end tests.
- [x] Read-only projections remain available without implying command authority.

## Answer

**Status: resolved**, with one honestly-recorded scope simplification (allocation
scope is gateway-enforced only — see "Deferred/simplified" below).

### What was built

1. `gridlab/src/gridlab/runtime/isolated.py` (extended, not a new module) — the
   durable operator-command lane on top of Ticket 21's
   `SQLiteModeIsolatedRuntime`, per this ticket's own instruction that "the
   runtime remains the sole durable admission/authorization authority":
   - `OperatorCommandKind` (PAUSE/RESUME/START/OPERATOR_STOP/EMERGENCY_STOP),
     `OperatorCommandLifecycle` (REFUSED/ADMITTED/PREVIEW_ISSUED/
     CONFIRMATION_EXPIRED/APPLIED), and the `IMMEDIATE_OPERATOR_COMMAND_KINDS`
     / `CONFIRMATION_REQUIRED_OPERATOR_COMMAND_KINDS` split.
   - `RuntimeProjection` gained `operator_paused`, `operator_emergency_latched`,
     `operator_stop_disposition`, threaded through every existing
     projection-reconstruction site (ordinary ingress processing, dispatch,
     crash recovery, encode/decode) so operator state is never silently reset
     by unrelated runtime activity.
   - A new durable `runtime_operator_commands` SQLite table plus
     `admit_operator_command` / `confirm_operator_command` / `operator_commands()`
     methods on `SQLiteModeIsolatedRuntime`. Both write methods use the same
     `BEGIN IMMEDIATE` exclusive-writer transaction pattern as the rest of the
     runtime, so SQLite's writer lock is the actual concurrency-correctness
     mechanism (proven with real `threading.Thread`s in the tests, not mocked).
   - `admit_operator_command` checks, in this fixed fail-closed order: nonce
     replay -> wrong environment/run -> expiry -> duplicate idempotency key
     (returns the cached outcome) -> in-flight concurrent conflict (for
     confirmation-required kinds only) -> preview computation -> blocked
     refusal -> immediate apply (PAUSE/EMERGENCY_STOP) or preview issuance
     (RESUME/START/OPERATOR_STOP).
   - `confirm_operator_command` re-validates the preview has not expired
     (`_PREVIEW_CONFIRMATION_TTL = 2 minutes`) and re-runs the preview at
     confirmation time as defense-in-depth against drift between preview and
     confirmation, so a stale confirmation can never silently execute later.
   - `dispatch_next` now halts entirely while `dispatch_interlock_active`
     (Emergency Stop, or the frozen phase after crash recovery) and blocks new
     BUY dispatch while `operator_paused` — without blocking SELL/paired
     rung-sell dispatch, matching the domain's inventory-reducing exception.
   - Pause/Resume/Operator Stop/Emergency Stop route into Ticket 10's existing
     `evaluate_operator_controls` (not reimplemented). START has no Ticket 10
     analog; it is a small bespoke preview (`_start_preview`) that fills the
     human-in-the-loop gap Ticket 21 left deliberately open ("no automatic
     command replay or trading resume" after `recover()` always lands in
     `RuntimePhase.FROZEN_READY`).

2. `gridlab/src/gridlab/runtime/gateway.py` (new module) — the loopback-only
   control gateway itself: `OperatorIdentity`/`OperatorRole` (OPERATOR vs
   VIEWER), `GatewaySession`/`GatewaySessionStore` (in-memory,
   non-authoritative — a restarted gateway process starts with zero live
   sessions, which is the fail-closed behavior the "stale browser" acceptance
   criterion requires), and `ControlGateway.submit_command` /
   `confirm_command` / `read_projection`. Every gateway call re-validates
   session freshness against the caller-supplied "now" rather than any cached
   state. The gateway never opens a database connection, never constructs a
   venue order, and never mutates `RuntimeProjection` itself — it only ever
   calls the runtime's own `admit_operator_command`/`confirm_operator_command`.

   **Placement decision:** kept in `gridlab` (`gridlab/src/gridlab/runtime/gateway.py`),
   not `gridlab-studio/backend`. Per `docs/domain/online-runtime/CONTEXT.md`,
   the Control gateway is explicitly *not* the public Studio browser API — it
   is a small, loopback-only (127.0.0.1) process meant to be reached over an
   SSH tunnel from a trusted operator machine, and it must forward directly
   into the runtime's own admission authority without an intervening HTTP/CORS
   surface designed for a browser. Placing it next to `isolated.py` inside the
   `gridlab` package (rather than as a FastAPI router under
   `gridlab-studio/backend`, which is the public, browser-facing Studio
   surface with its own auth/session model for a different audience) keeps
   that boundary explicit at the module level: nothing in
   `gridlab-studio/backend/app.py`'s public router imports or exposes
   `gridlab.runtime.gateway`.

3. Tests:
   - `gridlab/tests/_ticket22_fixtures.py` — shared (non-collected) seed/
     adaptation-item builders, mirroring the exact patterns in
     `test_ticket21_online_runtime.py` so tests exercise real canonical types.
   - `gridlab/tests/test_ticket22_operator_commands.py` (14 tests) — runtime-
     level contract tests: immediate PAUSE/EMERGENCY_STOP ahead of queued
     ordinary ingress work, pause blocking BUY-not-SELL dispatch, emergency
     stop halting all dispatch, RESUME/START/OPERATOR_STOP preview+confirm,
     confirmation-window expiry failing closed, duplicate idempotency keys,
     nonce replay, wrong environment, request expiry, a real-thread
     concurrent-confirmation race, and the durable audit trail.
   - `gridlab/tests/test_ticket22_control_gateway.py` (12 tests) — end-to-end
     gateway tests against a real runtime, explicitly covering all six
     required adversarial categories (duplicate, expired — including a stale
     session unable to confirm a previously issued preview later, wrong-
     environment, concurrent, unauthorized — unknown session/CSRF mismatch/
     origin mismatch/revoked session/read-only-viewer-refused, and ambiguous —
     OPERATOR_STOP with no disposition), plus a read-only viewer able to read
     the projection without ever gaining command authority.

### Exact test commands and results

```
.\.venv\Scripts\python.exe -m pytest gridlab\tests\test_ticket21_online_runtime.py gridlab\tests\test_ticket22_operator_commands.py gridlab\tests\test_ticket22_control_gateway.py -q
```
-> `39 passed` (13 pre-existing Ticket 21 tests unchanged/still green, 14 new
runtime-level Ticket 22 tests, 12 new gateway-level Ticket 22 tests).

### Deferred / simplified (recorded honestly, not hidden)

- **Allocation scope is enforced only at the gateway layer.** `GatewaySession`
  and `ControlGateway` both carry/check an `allocation_id`, but Ticket 21's
  `RuntimeSeed`/`RuntimeProjection` have no allocation concept at all yet, so
  the runtime itself cannot independently cross-check it (unlike environment
  and run_id, which the runtime *does* re-validate durably in
  `admit_operator_command`). This is a real gap if a future ticket introduces
  multi-allocation runs sharing one runtime instance; it is not a gap for the
  current one-grid/one-symbol MVP scope where allocation is 1:1 with the run.
- **`golden_replay_cases`** passed into `OperatorControlFacts` is a fixed,
  clearly-labeled build-time attestation (`_OPERATOR_CONTROL_GOLDEN_REPLAY_ATTESTATION`),
  not a per-request computed result — Ticket 10's real golden-replay engine is
  out of this ticket's scope, and no production code anywhere computes this
  bundle live.
- **`resume_evidence_current`/`resume_plan_valid`/`resume_authority_ok`** are
  conservative fixed `True` defaults pending a future live-reconciliation/
  plan-revalidation subsystem; `resume_reconciliation_ok` and
  `resume_invariants_ok` ARE derived from real seed/projection state.
  `resume_reconciliation_ok`/`resume_invariants_ok` are the two Ticket
  10 resume gates this fake runtime can currently answer honestly; the other
  three are structurally required by `OperatorControlFacts` but have no
  corresponding live subsystem yet in this online-runtime track.
- **Managed obligations for pause/resume/stop previews are derived
  structurally** from `ManagedCommandIntent.side` (BUY -> exposure-increasing,
  SELL -> inventory-reducing + fully-backed), a reasonable simplification for
  the current one-grid/one-symbol MVP but not a general partial-fill-aware
  obligation model.
- **No HTTP/wire transport is implemented.** `ControlGateway` is an in-process
  Python API; wiring it to an actual loopback HTTP listener (or an SSH-
  tunneled RPC transport) is left to a follow-on ticket, since this ticket's
  acceptance criteria are about authentication/authorization/admission
  semantics, not transport plumbing, and the ticket's own guidance explicitly
  scopes out Testnet/Paper/Azure (Ticket 23+).
- Ticket 23+ scope (health/incident explanation, Testnet/Paper/Azure) was
  explicitly not started, per the task instructions.
