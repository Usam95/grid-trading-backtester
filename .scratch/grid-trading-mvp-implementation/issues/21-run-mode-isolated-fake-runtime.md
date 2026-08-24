# 21 — Run one mode-isolated adaptive runtime against a fake venue

**What to build:** Establish the online runtime boundary with one isolated store, one bounded ingress sequencer, one authoritative writer, one atomic journal/outbox, and one deterministic fake venue. Process adaptation evidence through a guarded epoch transition into durable command intents and simulated outcomes, then crash and recover into frozen readiness.

**Blocked by:** 05 — Persist and exactly replay one adaptive decision path; 10 — Operate controls and terminal disposal during adaptation; 11 — Admit only venue-valid positive grid-epoch plans; 12 — Transition safely between immutable grid epochs.

**Status:** resolved

- [x] Transport callbacks can submit observations but cannot call the domain core or mutate authoritative state directly.
- [x] Bounded admission measures items, bytes, oldest age, persistence latency, freshness, and disk headroom and exposes explicit backpressure consequences.
- [x] Input, canonical consequences, projection updates, and command outbox intent commit atomically before dispatch eligibility.
- [x] Every command has a durable managed identity and a lifecycle independent of venue order state.
- [x] Runtime lifecycle phases remain distinct from grid lifecycle, safety posture, process liveness, and decision readiness.
- [x] A crash at each processing/dispatch boundary reconstructs ambiguity, replays exactly, and reaches `FROZEN_READY` without automatic command replay or trading resume.
- [x] The fake adapter satisfies the same public contract later required of Paper, Testnet, and live adapters.

## Answer

Implemented the isolated fake online-runtime boundary in `gridlab/src/gridlab/runtime/isolated.py` plus package exports in `gridlab/src/gridlab/runtime/__init__.py`, and added focused regression/integration coverage in `gridlab/tests/test_ticket21_online_runtime.py`.

Key design points:

- one SQLite-backed mode-isolated store with a bounded ingress sequencer, authoritative single-writer processing, durable runtime projection, and runtime outbox;
- atomic processing of admitted input into persisted transition consequences, projection updates, and command intents before any dispatch eligibility;
- durable managed command identities plus command lifecycle tracking separated from venue-order state;
- a `ModeAdapter` contract and deterministic fake adapter that returns transport observations rather than mutating authoritative state directly; and
- crash/recovery handling that rebuilds from the journal plus outbox ambiguity, promotes in-flight dispatch to `OUTCOME_UNKNOWN` when needed, processes any durably admitted acknowledgements, and always ends recovery in `FROZEN_READY` with no automatic dispatch replay.

Focused verification:

- `.\.venv\Scripts\python.exe -m pytest gridlab\tests\test_ticket21_online_runtime.py -q` → **13 passed**

Later Tickets 22–37 were not started.
