# 20 — Seal the holdout and adaptive paper-candidate package

## Ticket 118 calendar supersession

The legacy single 12-month holdout description below applies only to historical
method identities. Under Ticket 118, new evidence uses a 10-month reserved
interval after 34 development months in a 44-month source calendar. The
reserved interval is exposed historically and is not authorized as unseen
holdout evidence; Ticket 114's exposure gate remains controlling. Existing
Answers, identities, and artifacts remain unchanged.

**What to build:** Freeze one selected adaptive candidate and run the minute and event forms of the single 12-month holdout as one sealed evaluation, then create a human-reviewable, machine-verifiable paper-candidate package through the Prepare, Seal, Transfer, and Verify/Admit boundary.

**Blocked by:** 18 — Select adaptive candidates with bounded search, plateaus and DSR; 19 — Replay `1s` and individual-trade evidence.

**Status:** resolved

- [x] The candidate, adaptation policy, grid-epoch/transition semantics, selection procedure, code, schemas, datasets, costs, venue rules, execution models, thresholds, and seeds freeze before either holdout path starts.
- [x] Minute and event results remain hidden until the complete sealed bundle is ready and each independently meets return, activity, risk, accounting, and data gates.
- [x] Return and drawdown differences satisfy the accepted fidelity-parity band or block promotion with a classified discrepancy.
- [x] Viewing or exporting holdout results consumes the holdout for the declared family and prevents runner-up substitution.
- [x] The package manifest contains exact artifact hashes, gate matrix, incidents/warnings, replay fingerprints, and zero-unresolved-gate result.
- [x] Research preparation/sealing, transfer, Operations verification/admission, and starting Paper remain distinct durable actions.
- [x] Studio supports deliberate review without allowing any backtest result to start an online run automatically.

## Answer

Implemented `gridlab.research.holdout_package`: an atomic minute/event holdout
evaluator (`evaluate_holdout`) over one `HoldoutFreeze` that freezes every
candidate/policy/dataset/cost/venue/model/threshold/seed identity and enforces
an exact 12 consecutive-month holdout window. Both paths run before either
result is inspected; return, activity, risk, accounting, and data gates are
evaluated per path, plus return/max-drawdown fidelity-parity gates across
paths, all producing classified `unresolved_gates` reasons rather than silent
promotion.

`HoldoutConsumptionRegistry`/`expose_holdout` consume the holdout for a
candidate family on first exposure and reject any later runner-up
substitution for that family. `prepare_package` → `seal_package` →
`transfer_package` → `admit_package` implement the Prepare/Seal/Transfer/
Verify-Admit boundary as distinct, one-way, gate-checked state transitions:
preparation rejects any bundle with unresolved gates or that hasn't been
exposed, sealing snapshots the manifest, transfer requires a receipt id and a
`SEALED` package, and admission recomputes artifact hashes and rejects
tampered/mismatched evidence. `PaperCandidatePackage.paper_start_authorized`
is always `False` and there is no `start_paper`/online-runtime affordance
anywhere in the module — starting Paper remains a separate, later Operations
action outside this boundary.

`SQLiteHoldoutPackageStore` persists consumption-registry state and package
records so restart/reopen preserves exposure, package identities, and gate
history without re-running or re-exposing the holdout.

A read-only Studio "Ticket 20 · sealed holdout handoff" section on the
Candidate selection view surfaces the Prepare/Seal/Transfer/Verify-Admit
lifecycle and the `ticket20_handoff_eligible` gate without adding any dispatch
control.

Verification: 7 focused Ticket 20 tests (freeze/gates, exposure/runner-up
protection, full lifecycle, blocked/tampered rejection, freeze validation,
SQLite restart durability) plus the full repository baseline —
`python tools/verify_baseline.py` — accepted: frontend typecheck/tests/build/
browser contract tests, architecture ratchet (0 findings), static-quality
ratchet (no new formatting/lint/typing debt), and 452 passed/2 skipped with
the coverage ratchet accepted.
