# 94 — Preserve derived-interval identity and reject inactive grid ranges

**Type:** correctness / research-integrity / performance

**What to build:** Ensure every resampled market series has an identity distinct
from its source series, and reject a fixed absolute grid range before canonical
replay when it cannot be active at the declared activation price. The operator
must receive an exact, durable reason instead of a misleading artifact or a
structurally inactive replay.

**Blocked by:** None — can start immediately.

**Status:** ready-for-agent

## Why this ticket exists

The follow-up efficiency analysis found two related admission defects in local
XRPEUR research. A 5-minute series derived from the production 1-minute archive
was executed while retaining the source dataset and range identities. Separately,
342 of a 1,000-trial sweep completed with no trades because fixed absolute grid
bounds around 92–108 were submitted for an asset trading around 1–3. All 342 were
long configurations.

The first defect can make materially different inputs appear identical for
reproduction, reuse, and audit. The second consumes canonical replay capacity on
grid plans that cannot be active at their declared activation price. The fixes
must preserve fail-closed evidence and must not predict future trading activity.

See the [source-backed follow-up analysis](../../../analysis-reports/backtesting-efficiency-follow-up.md).

## Required behaviour

- A deterministic derived-series identity binds the source dataset identity,
  source range identity, source interval, target interval, resampling algorithm
  and version, aggregation boundary/timezone, requested range, and resulting
  content identity.
- A derived interval never reuses the source dataset or range identity, even when
  its timestamps cover the same wall-clock range.
- Cache lookup, durable jobs, artifacts, reproduction, comparison compatibility,
  and admissibility consume the derived identity consistently.
- Existing artifacts with a source identity attached to resampled observations
  remain immutable and are classified as exploratory or inadmissible; they are
  not silently rewritten into qualifying evidence.
- Before canonical replay, a fixed absolute grid plan is validated against the
  declared activation observation and applicable venue quantization. A plan that
  cannot place a valid initial grid obligation receives a durable rejection with
  an exact reason and does not enter the engine.
- The range preflight applies only where impossibility follows from declared
  inputs at activation. Dynamic range policies, or configurations whose future
  activity is merely uncertain, continue to canonical replay.
- Rejected trials remain visible through the existing durable search lifecycle
  and preserve search-family accounting, ordinal, identity, and rejection reason.

## Acceptance criteria

- [ ] Resampling the same source range to 1-minute and 5-minute observations
  produces different dataset/range identities, and repeating either derivation
  produces the same identity.
- [ ] Changing any identity-critical transformation input invalidates cache reuse
  and reproduction while leaving unchanged derivations reusable.
- [ ] A 5-minute artifact cannot satisfy a native 1-minute evidence requirement,
  comparison, finalist replay, or candidate gate.
- [ ] Legacy mismatched artifacts are retained but fail closed as exploratory or
  inadmissible with a visible reason.
- [ ] A fixed grid range that cannot create a venue-valid initial obligation at
  activation is rejected before engine execution, with a durable reason.
- [ ] A boundary-valid fixed range and all dynamic range policies remain admitted;
  the preflight does not inspect future candles or reject low-activity outcomes.
- [ ] A characterization of the observed XRPEUR family shows that the structurally
  inactive configurations are skipped while admitted trial metrics, ranking,
  evidence, and identities remain unchanged.
- [ ] Focused identity, cache/reproduction, durable-search, admission, and real
  canonical-engine regression tests pass.

## Non-goals

- Do not treat 5-minute discovery evidence as a substitute for native 1-minute
  finalist evidence.
- Do not infer future profitability or require a minimum historical trade count
  during the activation preflight.
- Do not rewrite or delete historical artifacts.
- Do not add general search scheduling, shared memory, multi-fidelity campaigns,
  or unrelated engine optimization.

## Verification and handoff

Use one focused red/green loop at the shared identity/admission seams. Prove the
identity failure with a real resampling path and prove preflight behavior through
the durable search path plus the canonical engine execution counter. State which
XRPEUR artifacts remain exploratory and report the measured number of avoided
engine executions without claiming the same percentage for other search families.

## Required branch, commit, merge, and next ticket

- Integration base: `codex/regime-aware-research-studio-migration`
- Feature branch: `codex/ticket-94-derived-identity-range-admission`
- Required commit message: `fix(research): preserve derived identity and reject inactive ranges`

After implementation and focused verification, append an evidence-backed
`Answer`, set the ticket to `resolved`, stage only ticket-owned files, create the
required commit, and report branch, commit SHA, verification, warnings, and
remaining risks. Ticket 95 is unblocked after this ticket is merged.
