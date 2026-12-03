# 103 — Enforce atomic holdout consumption and package admission

**Type:** correctness / sealed holdout / package integrity

**System topic:** Single-use locked-holdout evaluation and the durable
Prepare–Seal–Transfer–Verify/Admit boundary for one exact candidate family.

**What to build:** Make the durable store claim one candidate family before any
holdout result can be evaluated or observed, prevent concurrent runner-up
substitution, preserve immutable package evidence through each lifecycle state,
and require independently observed artifact hashes for admission.

**Blocked by:** None — can start immediately; final candidate qualification still
depends on Tickets 100–102.

**Status:** resolved

## Why this ticket exists

The current functional evaluator can return complete minute/event results for
multiple candidates before a separate exposure call consumes the family. The
durable exposure path may allow two concurrent callers to both receive an
“exposed” bundle because the losing insert is ignored without re-reading the
winner. Same-state package writes may replace immutable payload facts, and
admission may default to comparing declared artifact hashes with themselves when
no independently observed hashes are supplied.

The active route's binding of a freeze to the Ticket 16 holdout and Ticket 18
finalist must also be established rather than inferred.

## Required behaviour

- One atomic durable operation binds a family, exact finalist, exact holdout
  range, freeze identity, and bundle intent before either holdout runner starts.
- A second candidate in the same family is refused before its holdout data is
  evaluated or returned.
- Repeating the exact same candidate/freeze/bundle operation is idempotent only
  under a documented restart/recovery contract.
- Concurrent callers through independent database connections observe one winner;
  every loser receives a durable conflict naming the consumed candidate without
  receiving holdout results.
- Minute and event paths remain an indivisible sealed bundle: neither partial
  result is exposed if either path fails.
- Package payload facts are immutable within a lifecycle state. Advancing one
  state may alter only the fields declared for that transition and append exactly
  one durable action.
- Manifest hash, artifact hashes, gate matrix, replay fingerprints, candidate,
  freeze, and holdout identities cannot be replaced by a same-state write.
- Verify/Admit requires independently observed, non-empty artifact hashes or
  artifact bytes from which the verifier recomputes them; omission fails closed.
- Admission never authorizes Paper start and cannot mutate online runtime state.

## Acceptance criteria

- [x] A focused regression first demonstrates whether candidates A and B in one
      family can both be evaluated before either family consumption is recorded.
- [x] A deterministic two-connection race proves exactly one candidate/bundle is
      consumed and exactly one caller receives results.
- [x] The exposure transaction uses a write-reserving boundary and verifies the
      stored candidate and bundle after conflict handling.
- [x] A same-state write with changed hashes, manifest, gates, fingerprints,
      history, candidate, freeze, or `paper_start_authorized` is rejected.
- [x] Every legal Prepare→Seal→Transfer→Verify/Admit transition has an explicit
      allowlist of mutable fields and is restart-safe and idempotent where declared.
- [x] Admission with omitted, empty, incomplete, or mismatched observed hashes is
      rejected; correct independently observed hashes admit the unchanged package.
- [x] The freeze is derived from and checked against the exact Ticket 16 holdout
      boundary, Ticket 18 recommended candidate, configuration identity, dataset
      identities, execution semantics, costs, thresholds, and seeds.
- [x] The active backend/Studio path uses the durable atomic workflow; a mutable
      `holdout_exposed` flag alone is insufficient for package preparation.
- [x] Existing blocked-gate, tamper, restart/reopen, fidelity-parity, and
      no-paper-authority tests remain valid.

## Implementation constraints

- Move consumption before evaluation; do not try to hide already-returned results
  with a boolean flag.
- Use the existing durable store and transaction boundary; do not add a second
  registry or browser-side source of truth.
- Do not accept “first insert wins” without re-reading and validating the durable
  winner.
- Preserve historical package readability, but require the stronger contract for
  new evaluations and lifecycle writes.

## Required verification

- Run focused holdout/package tests with independent SQLite connections,
  transaction interleavings, restart/reopen, runner failure, same-state tamper,
  transition tamper, and hash-verification cases.
- Run the affected candidate-handoff and API contract tests to prove the active
  path cannot bypass durable consumption.
- Use only reduced deterministic runners in CI; no real holdout should be exposed
  merely to verify this implementation.

## Non-goals

- Do not evaluate or reveal the real locked holdout during implementation.
- Do not change holdout gate thresholds, candidate ranking, or evidence economics.
- Do not start Paper, Testnet, live, or any online runtime.

## Agent, branch, commit, and completion

- Integration base: `codex/regime-aware-research-studio-migration`
- Feature branch: `codex/ticket-103-atomic-holdout-consumption`
- Required commit message: `fix(research): enforce atomic holdout consumption`

Use only `usam.sersultanov@gmail.com` for author and committer identity. Append an
evidence-backed `## Answer` with the reproduced interleavings, transaction and
immutability proofs, exact tests, warnings, commit SHA, and merge status.

## Answer

Implemented on `codex/ticket-103-atomic-holdout` in commit
`142b02c13f04ee3a27674ffa2b8120187c060e15` (`fix(research): enforce atomic
holdout consumption`). The feature branch is not merged into the integration
branch.

The baseline evaluator ran the minute and event callbacks before the separate
family-exposure step. The initial test-first run was red (23 failures because the
verified-handoff and durable-evaluation interfaces were absent). In the final
controlled two-connection regression, candidate A's synthetic minute runner
waits after A's claim commits. Connection B reads A as the durable winner, rejects
candidate B before either B runner starts, and only A receives a sealed bundle.
`BEGIN IMMEDIATE` binds the family, candidate, freeze, exact half-open holdout
range, and bundle intent before evaluation. The store seals only after both paths
complete; runner failure leaves a failed claim with no partial bundle. Reopen of
a sealed intent returns its persisted result without rerunning. An incomplete
exact intent requires explicit `resume_after_restart=True` after the caller has
confirmed the prior evaluator stopped.

`HoldoutFreeze.from_candidate_handoff` verifies content identities and computed
provenance for Ticket 16/18 artifacts, matching development and locked-holdout
contracts, exact range/dataset, eligible finalist membership, configuration,
development dataset, and upstream Ticket 16/17 IDs. Candidate and handoff IDs
are derived and checked again before any runner starts. An unverified or altered
freeze cannot claim a family.

Package same-state writes compare canonical serialized payload bytes and reject
any difference. Transitions retain manifest, artifact hashes, gates, replay
fingerprints, candidate/family, freeze, holdout identities, incidents, and
warnings. Seal appends its action; Transfer may add its receipt; Verify/Admit may
add the verifier and explicitly observed hashes or hashes recomputed from
non-empty artifact bytes. `paper_start_authorized` remains false. Legacy rows
remain readable but cannot authorize new evaluations or lifecycle writes.

The current Studio API has no holdout-evaluation or package-admission route. Its
candidate-selection endpoint returns an unverified, ineligible handoff in the
API regression, which cannot create a freeze. The exported evaluation and
preparation operations require the existing `SQLiteHoldoutPackageStore`, and
preparation checks the matching durable sealed row rather than trusting
`holdout_exposed`. No second registry, new route, browser authority, or real
locked-holdout evaluation was added.

Focused verification: `gridlab/tests/test_ticket103_atomic_holdout.py`,
`gridlab/tests/test_ticket20_holdout_package.py`, and
`gridlab-studio/tests/test_ticket18_candidate_selection_api.py` — 44 passed.
Ruff lint, formatting checks on the new/rewritten domain and test modules, and
`git diff --check` passed. Existing test warnings: Starlette/httpx deprecation,
FastAPI `on_event` deprecation, and Pydantic `schema` field-shadow warnings. No
real locked holdout was loaded, evaluated, or exposed; no candidate qualification
or Paper authority was produced.

Recovery requires the caller to confirm the prior worker stopped; SQLite cannot
infer process liveness. The backend currently has no holdout route, so future
route work must invoke the same store boundary. These boundaries are recorded
explicitly; neither allows a current result or package to bypass Ticket 103.
