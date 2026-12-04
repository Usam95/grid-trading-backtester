# 101 — Isolate development evidence from the locked holdout

## Ticket 118 calendar supersession

For the restarted campaign, development/holdout isolation uses the 34/10
calendar geometry declared by Ticket 118, with 22 initial training months and
four 3-month test folds. The 10-month reserved interval remains unread by
development consumers. Historical contracts and Answers are retained; the
versioned method identity prevents old 48/12 artifacts from being admitted as
new evidence.

**Type:** correctness / research evidence / holdout integrity

**System topic:** Calendar and dataset-identity boundaries separating Ticket 16/17
development evidence from the final twelve-month locked promotion holdout.

**What to build:** Make every development-only walk-forward, panel, regime,
adaptation, adverse-execution, invariant, and candidate-evaluation decision
independent of the locked holdout's values while preserving one explicit,
identity-bound holdout slice for Ticket 20.

**Blocked by:** 100 — Preserve causal canonical research execution.

**Status:** resolved

## Why this ticket exists

Ticket 16 requires sixty calendar months because it uses the first forty-eight
for development folds and reserves the final twelve as a sealed holdout. A source
review found that Ticket 17 resolves the same sixty-month window and may run its
proposed-symbol replay, regime classification, adaptation checks, stresses,
concentration, economics, and invariants over all sixty months. Candidate
evaluation may likewise receive caller-supplied data without enforcing the
development boundary.

If reproduced, changing only the holdout can alter development gates before the
holdout is consumed. This is a research-integrity defect, not a request to change
the gate outcome.

## Required behaviour

- One backend-owned calendar contract derives the forty-eight-month development
  slice and following twelve-month holdout slice from the accepted fold geometry.
- Ticket 16 may verify that the declared holdout exists, but holdout values cannot
  affect training, selection, test-fold economics, or development gates.
- Ticket 17 panel breadth, proposed-symbol replay, regime labels/cells, adaptation,
  stress, concentration, economics, and invariants consume development evidence
  only.
- Ticket 18 evaluation and ranking consume development evidence only, regardless
  of a broader dataset supplied by a caller.
- Development and holdout slices have distinct deterministic dataset identities
  derived from the source identity, exact boundaries, interval, and derivation
  policy.
- Missing or incomplete development data fails closed as development evidence;
  missing holdout data is reported as holdout unreadiness and is never silently
  folded into development.
- Evidence explicitly reports the development end and holdout start/end used.

## Acceptance criteria

- [x] A differential regression first changes only holdout candle values and
      proves whether any Ticket 17 development section or Ticket 18 development
      decision changes on the current code.
- [x] Changing, shocking, or reordering valid holdout values leaves all
      development artifacts byte-equivalent except for explicitly separate
      holdout availability/identity facts.
- [x] Removing a development candle fails the applicable development readiness or
      coverage gate; removing a holdout candle cannot change development
      economics or regime labels.
- [x] No engine execution used by Tickets 16–18 receives a candle at or after
      the locked holdout start.
- [x] The panel's source window, derived development series, and holdout series
      carry distinct identities and exact half-open calendar ranges.
- [x] Ticket 17 regime cells, stresses, adaptation, concentration, economics, and
      invariants are demonstrably computed from the same development slice.
- [x] Ticket 18's `development_only` and `holdout_exposed` facts are derived from
      verified input boundaries rather than asserted constants.
- [x] Existing gap preservation, past-only classification, fold reset, provenance,
      and fail-closed incomplete-artifact semantics remain intact.

## Implementation constraints

- Define the calendar split once and reuse it; do not duplicate `48`/`12` slicing
  logic across callers.
- Do not derive the boundary from observed outcomes or available profit.
- Preserve the production archive's strict-replay and analysis-tolerant identities;
  a development slice is a derived dataset and must not inherit the source identity.
- Treat prior Ticket 17 full-scale results as historically recorded evidence; do
  not rewrite old artifacts in place.

## Required verification

- Run focused Ticket 16, Ticket 17 producer/route, candidate-selection, derived
  interval, and dataset-identity tests.
- Include holdout-only mutation, development-only mutation, missing-boundary, and
  exact-boundary timestamp cases.
- Record which historical evidence must be requalified after this fix. A new
  expensive full-scale run belongs to a separately authorized qualification step
  unless required to establish correctness here.

## Non-goals

- Do not expose the holdout, tune against it, change gate constants, or make the
  current panel pass.
- Do not implement holdout consumption or package admission; Ticket 103 owns it.
- Do not change execution semantics beyond consuming Ticket 100's corrected seam.

## Agent, branch, commit, and completion

- Integration base: `codex/regime-aware-research-studio-migration` with Ticket 100 merged
- Feature branch: `codex/ticket-101-development-holdout-isolation`
- Required commit message: `fix(research): isolate development from holdout`

Use only `usam.sersultanov@gmail.com` for author and committer identity. Append an
evidence-backed `## Answer` with the red/green differential tests, identities,
historical-evidence impact, exact verification, warnings, commit SHA, and merge
status.

## Answer

Implemented on `codex/ticket-101-development-holdout-isolation` in commit
`c2615129cb6e9923aed0a7c80d35fe1f2dd79436` (`fix(research): isolate development
from holdout`). Ticket 100 was confirmed resolved and its implementation commit
`ea4925e` is an ancestor of required integration base
`9a20ab3da8075577182727731b056c7ea666ccd1` before edits began.

### Fold-derived contract and identities

The shared contract derives 24 training months plus eight 3-month test folds as
48 development months, then adds the 12-month holdout. It reports these exact
half-open ranges:

- Source: `[2021-07-01, 2026-07-01)`
- Development: `[2021-07-01, 2025-07-01)`
- Locked holdout: `[2025-07-01, 2026-07-01)`

The boundary comes from fold geometry, without calendar-date constants in the
production contract. Development candles at or after `2025-07-01T00:00:00Z` are
rejected from engine input. Source, development, and holdout have separate
deterministic identities. For the synthetic `BTCEUR` / `1mo` regression fixture,
the identities are:

- Source: `sha256:d671545d91cfbfcfc88a57a81e848e93bf5e0d6d480e7efbf195639ee43ab776`
- Development: `sha256:98cdfae304d2037f8ff2c005968067be73fec06bb7e366575cc78b5f29265c9f`
- Locked holdout: `sha256:b5224ecc96a6df278b32fd4ca82a8a48449390da884ec9afc43b01bdfd0c6c3d`

These are test-fixture identities, not production archive IDs. Each actual
contract binds the source lineage, its exact range, interval, derivation policy,
and slice candles. Holdout values are not returned to development consumers.

### Differential evidence

The pre-fix red run was:

```powershell
python -m pytest gridlab/tests/test_ticket101_development_holdout.py -q -k ticket101_holdout_only_mutation
```

It failed both differential cases: a holdout-only shock changed Ticket 17
development evidence (including adaptation intent counts, 49 versus 43), and
changed Ticket 18's evaluated backtest metrics.

After the fix, the same holdout-only mutation preserves Ticket 17's development
sections and Ticket 18's metrics byte-for-byte. The development identity remains
the same while source and holdout identities change. A development-only mutation
still changes Ticket 18 metrics. A removed development month fails closed and
does not invoke candidate evaluation; a missing holdout month leaves development
metrics/readiness intact and sets holdout status to `NOT_READY`. The tests verify
the boundary candle belongs to holdout and every observed Ticket 16–18 engine
input ends before it.

### Focused verification

All commands used the workspace virtual environment's Python interpreter and
completed successfully:

| Command | Result |
| --- | --- |
| `pytest gridlab/tests/test_ticket101_development_holdout.py -q` | 10 passed |
| `pytest gridlab/tests/test_ticket16_walk_forward.py gridlab/tests/test_ticket17_panel_robustness.py -q` | 51 passed after calendar-helper consolidation |
| `pytest gridlab/tests/test_ticket18_candidate_selection.py -q` | 11 passed |
| `pytest gridlab-studio/tests/test_ticket18_candidate_selection_api.py -q` | 1 passed |
| `pytest gridlab-studio/tests/test_ticket46_panel_robustness_jobs.py -q -k "ticket101_partial_holdout_coverage or ticket46_production_job_with_insufficient_coverage or ticket101_panel_route"` | 3 passed after calendar-helper consolidation |
| `pytest gridlab-studio/tests/test_ticket94_derived_interval_identity.py -q` | 6 passed |
| `pytest gridlab/tests/test_binance_panel.py -q` | 14 passed |

`tools/export_studio_openapi.py` and `openapi-typescript 7.13.0` regenerated the
typed Studio OpenAPI contracts. Frontend typecheck was not run because this
worktree has no `node_modules` installation.

Warnings observed in focused runs were existing Starlette `httpx` and FastAPI
`on_event` deprecations, Pydantic `schema` field-shadowing warnings, and a
NumPy timezone warning in a route-test fixture. The PowerShell profile also
printed a missing Anaconda executable warning; it did not affect commands.

### Historical evidence and merge status

Prior Ticket 16/17/18 artifacts that used the full 60-month series, and Ticket
20 candidate or handoff decisions that cite those artifacts, require
requalification. Ticket 17 historical artifacts already need requalification for
Ticket 100's causal execution correction as well. Historical files were not
overwritten. No gates or thresholds were changed and no full-scale panel
qualification was attempted; the existing Ticket 17 panel result remains
non-passing.

The implementation commit and resolution record were fast-forwarded into
`codex/regime-aware-research-studio-migration` on 2026-11-30. The integration
branch now contains implementation commit
`c2615129cb6e9923aed0a7c80d35fe1f2dd79436` and resolution commit
`9a94d896804eb910da9e247df6997bfdcf261aad`. No remote push was performed.
Ticket 102 is unblocked and may proceed from the updated integration base.
